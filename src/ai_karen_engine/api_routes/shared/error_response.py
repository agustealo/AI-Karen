"""
Intelligent Error Response API Routes

This module provides API endpoints for generating intelligent error responses
using Karen's core LLM capabilities and provider health monitoring.
"""

import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from pydantic import BaseModel, Field, ConfigDict
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from ai_karen_engine.core.services.dependencies import bypass_user_context_func
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.services.error_response_service import (
    ErrorResponseService,
    IntelligentErrorResponse,
    ErrorContext,
    ErrorCategory,
    ErrorSeverity,
)
from ai_karen_engine.core.model_runtime.provider_health_monitor import get_health_monitor

logger = get_logger(__name__)
router = APIRouter(tags=["error-response"], prefix="/error-response")

# Rate limiting setup
limiter = Limiter(key_func=get_remote_address)

# Global service instance
_error_response_service: Optional[ErrorResponseService] = None


def get_error_response_service() -> ErrorResponseService:
    """Get or create the error response service instance"""
    global _error_response_service
    if _error_response_service is None:
        _error_response_service = ErrorResponseService()
    return _error_response_service


class ErrorAnalysisRequest(BaseModel):
    """Request model for error analysis"""

    error_message: str = Field(..., description="The error message to analyze")
    error_type: Optional[str] = Field(
        None, description="Optional error type or class name"
    )
    status_code: Optional[int] = Field(None, description="Optional HTTP status code")
    provider_name: Optional[str] = Field(
        None, description="Optional provider name that caused the error"
    )
    request_path: Optional[str] = Field(
        None, description="Optional request path where error occurred"
    )
    user_context: Optional[Dict[str, Any]] = Field(
        None, description="Deprecated client context; ignored for analysis and authorization"
    )
    use_ai_analysis: bool = Field(
        True, description="Deprecated compatibility field; analysis is deterministic"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "error_message": "OpenAI API key not found",
                "error_type": "AuthenticationError",
                "status_code": 401,
                "provider_name": "openai",
                "request_path": "/api/chat",
                "use_ai_analysis": True,
            }
        }
    )


class ErrorAnalysisResponse(BaseModel):
    """Response model for error analysis"""

    title: str = Field(..., description="Brief, user-friendly error title")
    summary: str = Field(..., description="Clear explanation of what went wrong")
    category: ErrorCategory = Field(
        ..., description="Error category for classification"
    )
    severity: ErrorSeverity = Field(..., description="Error severity level")
    next_steps: List[str] = Field(
        ..., description="Actionable steps to resolve the issue"
    )
    provider_health: Optional[Dict[str, Any]] = Field(
        None, description="Current provider health status"
    )
    contact_admin: bool = Field(False, description="Whether user should contact admin")
    retry_after: Optional[int] = Field(
        None, description="Seconds to wait before retrying"
    )
    help_url: Optional[str] = Field(None, description="URL to relevant documentation")
    technical_details: Optional[str] = Field(
        None, description="Technical details for debugging"
    )
    cached: bool = Field(False, description="Whether response was served from cache")
    response_time_ms: float = Field(
        ..., description="Response generation time in milliseconds"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "title": "OpenAI API Key Missing",
                "summary": "The OpenAI API key is not configured in your environment.",
                "category": "api_key_missing",
                "severity": "high",
                "next_steps": [
                    "Add OPENAI_API_KEY to your .env file",
                    "Get your API key from https://platform.openai.com/api-keys",
                    "Restart the application after adding the key",
                ],
                "provider_health": {
                    "name": "openai",
                    "status": "unknown",
                    "success_rate": 0.95,
                    "response_time": 1200,
                    "last_check": "2024-01-15T10:30:00Z",
                },
                "contact_admin": False,
                "retry_after": None,
                "help_url": "https://platform.openai.com/docs/quickstart",
                "technical_details": "OPENAI_API_KEY environment variable not set",
                "cached": False,
                "response_time_ms": 150.5,
            }
        }
    )


class ProviderHealthResponse(BaseModel):
    """Response model for provider health status"""

    providers: Dict[str, Dict[str, Any]] = Field(
        ..., description="Health status for all providers"
    )
    healthy_count: int = Field(..., description="Number of healthy providers")
    total_count: int = Field(..., description="Total number of monitored providers")
    last_updated: str = Field(..., description="Last update timestamp")


def _require_platform_cache_access(user: Optional[Dict[str, Any]], permission: Permission) -> None:
    """Global cache maintenance is installation-wide, not tenant-local."""
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Authentication required")
    rbac = get_rbac_manager()
    if not rbac.has_super_admin_role(user) or not rbac.has_permission(user, permission):
        raise HTTPException(status_code=403, detail="Platform administrator required")


@router.post("/analyze", response_model=ErrorAnalysisResponse)
@limiter.limit("30/minute")  # Rate limit: 30 requests per minute per IP
async def analyze_error(
    error_request: ErrorAnalysisRequest,
    request: Request,
    user_context: Optional[Dict[str, Any]] = Depends(bypass_user_context_func),
) -> ErrorAnalysisResponse:
    """Classify a reported error using only server-derived identity.

    Client context is accepted for legacy request compatibility but never
    forwarded. Error classification is deterministic and not cached.
    """
    start_time = time.monotonic()
    actor = str(user_context.get("user_id") or "").strip() if user_context else ""
    tenant = str(user_context.get("tenant_id") or "").strip() if user_context else ""
    if not actor or actor == "anonymous" or not tenant or tenant == "default":
        raise HTTPException(status_code=401, detail="Authenticated identity required")

    try:
        service = get_error_response_service()
        intelligent_response = service.analyze_error(
            error_message=error_request.error_message,
            error_type=error_request.error_type,
            status_code=error_request.status_code,
            provider_name=error_request.provider_name,
            additional_context={"user_id": actor, "tenant_id": tenant},
            use_ai_analysis=False,
            include_provider_health=False,
        )
        response_data = intelligent_response.model_dump()
        # No raw exception detail or installation-wide provider telemetry.
        response_data["technical_details"] = None
        response_data["provider_health"] = None
        response_data["cached"] = False
        response_data["response_time_ms"] = (time.monotonic() - start_time) * 1000
        return ErrorAnalysisResponse(**response_data)
    except Exception as exc:
        logger.error("error.analysis_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Error analysis unavailable") from None


@router.get("/provider-health", response_model=ProviderHealthResponse)
@limiter.limit("60/minute")  # Rate limit: 60 requests per minute per IP
async def get_provider_health(
    request: Request,
    user_context: Optional[Dict[str, Any]] = Depends(bypass_user_context_func),
) -> ProviderHealthResponse:
    """
    Get current health status for all monitored providers

    This endpoint returns the current health status of all AI providers
    being monitored by the system, including success rates, response times,
    and availability status.

    **Rate Limiting**: 60 requests per minute per IP address

    Args:
        request: FastAPI request object for rate limiting
        user_context: Current user context from authentication

    Returns:
        ProviderHealthResponse with health status for all providers
    """
    try:
        health_monitor = get_health_monitor()
        all_health = health_monitor.get_all_provider_health()

        # Convert health info to response format
        providers = {}
        healthy_count = 0

        for provider_name, health_info in all_health.items():
            providers[provider_name] = {
                "name": health_info.name,
                "status": health_info.status.value,
                "success_rate": health_info.success_rate,
                "response_time": health_info.response_time,
                "consecutive_failures": health_info.consecutive_failures,
                "last_check": health_info.last_check.isoformat()
                if health_info.last_check
                else None,
                "last_success": health_info.last_success.isoformat()
                if health_info.last_success
                else None,
                "last_failure": health_info.last_failure.isoformat()
                if health_info.last_failure
                else None,
                "error_message": health_info.error_message,
            }

            if health_info.status.value == "healthy":
                healthy_count += 1

        return ProviderHealthResponse(
            providers=providers,
            healthy_count=healthy_count,
            total_count=len(providers),
            last_updated=datetime.utcnow().isoformat(),
        )

    except Exception as e:
        logger.error("error.provider_health_unavailable", extra={"error_type": type(e).__name__})
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve provider health status",
        )


@router.post("/cache/clear")
@limiter.limit("10/minute")  # Rate limit: 10 requests per minute per IP
async def clear_response_cache(
    request: Request,
    user_context: Optional[Dict[str, Any]] = Depends(bypass_user_context_func),
) -> Dict[str, Any]:
    """Compatibility maintenance endpoint for the existing provider health cache."""
    _require_platform_cache_access(user_context, Permission.ADMIN_RUNTIME_MANAGE)
    try:
        get_health_monitor().clear_cache()
        return {
            "success": True,
            "message": "Provider health cache cleared; error response caching is disabled",
            "statistics": {
                "entries_cleared": 0,
                "cache_size_bytes": 0,
                "cleared_at": datetime.utcnow().isoformat(),
                "error_response_cache_enabled": False,
            },
        }
    except Exception as exc:
        logger.error("error.cache_clear_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Cache maintenance unavailable") from None


@router.get("/cache/stats")
@limiter.limit("60/minute")  # Rate limit: 60 requests per minute per IP
async def get_cache_stats(
    request: Request,
    user_context: Optional[Dict[str, Any]] = Depends(bypass_user_context_func),
) -> Dict[str, Any]:
    """Report the retired analysis cache and actual provider health cache."""
    _require_platform_cache_access(user_context, Permission.ADMIN_RUNTIME_READ)
    try:
        return {
            "response_cache": {
                "total_entries": 0,
                "valid_entries": 0,
                "expired_entries": 0,
                "cache_size_bytes": 0,
                "cache_ttl_seconds": 0,
                "enabled": False,
            },
            "provider_health_cache": get_health_monitor().get_cache_stats(),
            "last_updated": datetime.utcnow().isoformat(),
        }
    except Exception as exc:
        logger.error("error.cache_stats_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Cache statistics unavailable") from None


"""
Custom exception handler for rate limiting errors.

The original implementation attempted to register the handler using
``@router.exception_handler`` which is not supported by ``APIRouter`` in
FastAPI.  This caused an ``AttributeError`` during module import.  We instead
define the handler normally and register it with
``router.add_exception_handler`` after its definition.
"""


# Rate limit error handler
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    """Handle rate limit exceeded errors with intelligent response."""
    service = get_error_response_service()

    # Generate intelligent response for rate limiting
    intelligent_response = service.analyze_error(
        error_message="Rate limit exceeded for error analysis API",
        error_type="RateLimitExceeded",
        status_code=429,
        additional_context={
            "endpoint": str(request.url),
            "client_ip": get_remote_address(request),
            "retry_after": 60,
        },
        use_ai_analysis=False,  # Don't use AI for rate limit errors to avoid recursion
    )

    return JSONResponse(
        status_code=429,
        content={
            "error": "Rate limit exceeded",
            "intelligent_response": {
                "title": intelligent_response.title,
                "summary": intelligent_response.summary,
                "next_steps": intelligent_response.next_steps,
                "retry_after": 60,
            },
            "detail": f"Rate limit exceeded: {exc.detail}",
        },
        headers={"Retry-After": "60"},
    )


# Register the custom rate limit handler with the router.
#
# Older versions of FastAPI's ``APIRouter`` exposed an ``add_exception_handler``
# method while newer versions provide an ``exception_handler`` decorator.  We
# support both to maintain compatibility across environments.
if hasattr(router, "add_exception_handler"):
    router.add_exception_handler(RateLimitExceeded, rate_limit_handler)  # type: ignore[attr-defined]
elif hasattr(router, "exception_handler"):
    router.exception_handler(RateLimitExceeded)(rate_limit_handler)  # type: ignore[attr-defined]
