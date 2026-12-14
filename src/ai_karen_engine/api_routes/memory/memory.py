"""
Unified Memory API Routes - Phase 4.1.a
Production-ready memory management with CRUD operations, tenant isolation, and RBAC.
"""

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from ai_karen_engine.api_routes.shared.schemas import (
    ErrorHandler,
    ErrorType,
    FieldError,
    ValidationUtils,
)
from ai_karen_engine.integrations.memory.unified_memory_service import (
    MemoryCommitRequest,
    MemoryQueryRequest,
)
from ai_karen_engine.core.logging import get_logger, PIIRedactor
from ai_karen_engine.core.memory.runtime_gateway import resolve_memory_runtime
from ai_karen_engine.monitoring.metrics_service import MetricsService
from ai_karen_engine.monitoring.structured_logging_service import (
    StructuredLoggingService,
)
from ai_karen_engine.monitoring.correlation_service import (
    CorrelationService,
    create_correlation_logger,
)
from ai_karen_engine.utils.pydantic_base import ISO8601Model

logger = get_logger(__name__)
_metrics_service: Optional[MetricsService] = None

try:
    from ai_karen_engine.core.memory.memory_runtime_manager import (
        get_memory_manager as get_memory_runtime_manager,
    )

    MEMORY_RUNTIME_MANAGER_AVAILABLE = True
except ImportError:
    MEMORY_RUNTIME_MANAGER_AVAILABLE = False
    get_memory_runtime_manager = None  # type: ignore

try:
    from ai_karen_engine.auth.rbac_middleware import get_current_user  # type: ignore

    RBAC_AVAILABLE = True
except ImportError:  # pragma: no cover - defensive
    logger.warning(
        "RBAC middleware unavailable; memory routes will operate without role enforcement"
    )
    RBAC_AVAILABLE = False

METRICS_AVAILABLE = True


# Unified request/response models according to design spec
class ContextHit(ISO8601Model):
    """Unified memory hit representation"""

    id: str
    text: str
    preview: Optional[str] = None
    score: float
    tags: List[str] = Field(default_factory=list)
    recency: Optional[str] = None
    meta: Dict[str, Any] = Field(default_factory=dict)
    importance: int = Field(5, ge=1, le=10)
    decay_tier: str = Field("short")
    created_at: datetime
    updated_at: Optional[datetime] = None
    user_id: str
    org_id: Optional[str] = None


class MemQuery(ISO8601Model):
    """Unified memory query request schema"""

    user_id: str = Field(..., min_length=1)
    org_id: Optional[str] = None
    query: str = Field(..., min_length=1, max_length=4096)
    top_k: int = Field(12, ge=1, le=50)


class MemSearchResponse(ISO8601Model):
    """Unified memory search response schema"""

    hits: List[ContextHit]
    total_found: int
    query_time_ms: float
    correlation_id: str


class MemCommit(ISO8601Model):
    """Unified memory commit request schema"""

    user_id: str = Field(..., min_length=1)
    org_id: Optional[str] = None
    text: str = Field(..., min_length=1, max_length=16000)
    tags: List[str] = Field(default_factory=list)
    importance: int = Field(5, ge=1, le=10)
    decay: str = Field("short", pattern="^(short|medium|long|pinned)$")


class MemCommitResponse(ISO8601Model):
    """Unified memory commit response schema"""

    id: str
    success: bool
    message: str
    correlation_id: str


class MemUpdateRequest(ISO8601Model):
    """Memory update request schema"""

    text: Optional[str] = Field(None, min_length=1, max_length=16000)
    tags: Optional[List[str]] = None
    importance: Optional[int] = Field(None, ge=1, le=10)
    decay: Optional[str] = Field(None, pattern="^(short|medium|long|pinned)$")


class MemUpdateResponse(ISO8601Model):
    """Memory update response schema"""

    success: bool
    message: str
    correlation_id: str


class MemDeleteResponse(ISO8601Model):
    """Memory delete response schema"""

    success: bool
    message: str
    correlation_id: str


# Import unified schemas
# Unified router with memory prefix for API gateway
router = APIRouter(prefix="/memory", tags=["memory"])

CORRELATION_AVAILABLE = True
logger = create_correlation_logger(__name__)

STRUCTURED_LOGGING_AVAILABLE = True


def _get_metrics_service() -> MetricsService:
    """Return a process-local metrics service instance."""
    global _metrics_service
    if _metrics_service is None:
        _metrics_service = MetricsService({})
    return _metrics_service


def get_correlation_id(request: Request) -> str:
    """Extract or generate correlation ID for request tracking"""
    if CORRELATION_AVAILABLE:
        headers = {key: value for key, value in request.headers.items()}
        return CorrelationService.get_or_create_correlation_id(headers)
    else:
        return request.headers.get("X-Correlation-Id", str(uuid.uuid4()))


async def check_rbac_scope(request: Request, scope: str) -> bool:
    """Check RBAC scope fail-closed using configured middleware and principal state.

    Requires an authenticated principal in all environments. Never fails open
    when middleware validation raises an error or when unauthenticated.
    """
    rbac = getattr(getattr(request, "app", None), "state", None)
    rbac = getattr(rbac, "rbac", None)
    if rbac is not None:
        try:
            return bool(await rbac.validate_scopes(request, {scope}))
        except Exception as e:
            logger.warning(f"RBAC middleware validation error for scope '{scope}': {e}")
            return False

    principal = getattr(request.state, "user", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authenticated user context required")

    import os

    env = (os.getenv("ENVIRONMENT") or os.getenv("KARI_ENV") or "development").lower()
    if env in ("development", "dev", "local", "test", "testing"):
        # Authenticated principals are permitted for their own scoped memory
        # operations in dev/test when no standalone app.state.rbac hook is wired.
        if scope.startswith("admin"):
            roles = (
                principal.get("roles", [])
                if isinstance(principal, dict)
                else getattr(principal, "roles", [])
            ) or []
            role_names = {
                str(getattr(r, "value", r)).strip().lower() for r in roles
            }
            return bool(role_names & {"admin", "super_admin", "security_officer"})
        return True

    # In production with no RBAC available, deny by default
    raise HTTPException(status_code=403, detail="RBAC unavailable")


def _service_unavailable_error(correlation_id: str, path: str, reason: str) -> HTTPException:
    error_response = ErrorHandler.create_error_response(
        error_type=ErrorType.INTERNAL_ERROR,
        message="Memory backend unavailable",
        correlation_id=correlation_id,
        path=path,
        status_code=503,
        details={"degraded": True, "backend": "neuro_vault", "reason": reason},
    )
    return HTTPException(status_code=503, detail=error_response.model_dump(mode="json"))


def _resolve_principal_scope(
    http_request: Request,
    requested_user_id: str,
    requested_org_id: Optional[str],
) -> tuple[str, str]:
    """Fail-closed tenant/user boundary returning authoritative (user_id, tenant_id).

    Requires an authenticated principal on request.state.user; never accepts
    caller-supplied request body/query user_id or org_id as identity.
    """
    principal = getattr(http_request.state, "user", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authenticated user context required")

    principal_user_id = (
        getattr(principal, "user_id", None)
        or getattr(principal, "id", None)
        or (principal.get("user_id") or principal.get("id") if isinstance(principal, dict) else None)
    )
    principal_tenant_id = (
        getattr(principal, "tenant_id", None)
        or getattr(principal, "org_id", None)
        or (
            (principal.get("tenant_id") or principal.get("org_id"))
            if isinstance(principal, dict)
            else None
        )
    )
    resolved_user_id = str(principal_user_id or "").strip()
    resolved_tenant_id = str(principal_tenant_id or "").strip()
    if not resolved_user_id:
        raise HTTPException(status_code=401, detail="Authenticated user context required")
    if not resolved_tenant_id or resolved_tenant_id == "default":
        raise HTTPException(status_code=403, detail="Explicit tenant scope required")

    if requested_user_id and str(requested_user_id).strip() != resolved_user_id:
        raise HTTPException(status_code=403, detail="Cross-tenant user access denied")
    if requested_org_id and str(requested_org_id).strip() != resolved_tenant_id:
        raise HTTPException(status_code=403, detail="Cross-tenant organization access denied")
    return resolved_user_id, resolved_tenant_id


def _assert_tenant_boundary(http_request: Request, requested_user_id: str, requested_org_id: Optional[str]) -> None:
    _resolve_principal_scope(http_request, requested_user_id, requested_org_id)


def record_metrics(
    operation: str,
    status: str,
    duration: float,
    user_id: str = "",
    org_id: str = "",
    decay_tier: str = "",
    correlation_id: Optional[str] = None,
):
    """Record metrics with graceful fallback"""
    if not METRICS_AVAILABLE:
        return

    try:
        metrics_service = _get_metrics_service()
        metric_name = (
            "memory.commit.duration_seconds"
            if operation == "commit"
            else "memory.query.duration_seconds"
        )
        metrics_service.record(
            metric_name,
            duration,
            tags={
                "operation": operation,
                "status": status,
                "decay_tier": decay_tier or "",
            },
            metadata={
                "user_id": user_id,
                "org_id": org_id,
                "correlation_id": correlation_id or "",
            },
        )

    except Exception as e:
        logger.warning(f"Metrics recording failed: {e}")


def apply_tenant_filtering(user_id: str, org_id: Optional[str]) -> Dict[str, Any]:
    """Apply tenant filtering constraints"""
    filters = {"user_id": user_id}
    if org_id:
        filters["org_id"] = org_id
    return filters


def _memory_write_is_shadowed(user_id: str, org_id: Optional[str]) -> bool:
    """Return True when durable memory writes should be skipped."""
    if not MEMORY_RUNTIME_MANAGER_AVAILABLE:
        return False

    try:
        manager = get_memory_runtime_manager()
        tenant_id = org_id or user_id
        return not manager.flags.is_enabled("memory_learning_enabled", tenant_id, user_id) or manager.flags.is_enabled(
            "memory_shadow_mode_enabled", tenant_id, user_id
        )
    except Exception as exc:
        logger.warning(f"Failed to resolve memory learning gate: {exc}")
        return False


@router.post("/search", response_model=MemSearchResponse)
async def memory_search(request: MemQuery, http_request: Request):
    """
    Unified memory search endpoint - READ operation for all interfaces.

    Provides semantic search across all memory types with tenant isolation
    and scope-based permissions.
    """
    start_time = datetime.utcnow()
    correlation_id = get_correlation_id(http_request)
    # Metrics service currently unused here; retained for future enhancements
    query_duration = 0.0

    # Set correlation ID in context for propagation
    if CORRELATION_AVAILABLE:
        CorrelationService.set_correlation_id(correlation_id)

        # Start trace tracking
        tracker = CorrelationService.get_correlation_tracker()
        tracker.start_trace(
            correlation_id,
            "memory_search",
            {
                "user_id": request.user_id,
                "org_id": request.org_id,
                "query_length": len(request.query),
                "top_k": request.top_k,
            },
        )

    # Check RBAC permissions
    if not await check_rbac_scope(http_request, "memory:read"):
        record_metrics(
            "search",
            "forbidden",
            0,
            request.user_id,
            request.org_id or "",
            "",
            correlation_id,
        )
        error_response = ErrorHandler.create_authorization_error_response(
            correlation_id=correlation_id,
            path=str(http_request.url.path),
            message="Insufficient permissions for memory search",
        )
        raise HTTPException(
            status_code=403, detail=error_response.model_dump(mode="json")
        )
    resolved_user_id, resolved_tenant_id = _resolve_principal_scope(
        http_request, request.user_id, request.org_id
    )

    try:
        # Get canonical memory runtime
        runtime = await resolve_memory_runtime()
        if not runtime.available or runtime.service is None:
            raise _service_unavailable_error(correlation_id, str(http_request.url.path), runtime.reason)

        recall_response = await runtime.service.recall_context(
            user_id=resolved_user_id,
            tenant_id=resolved_tenant_id,
            query=request.query,
            top_k=request.top_k,
            correlation_id=correlation_id,
        )
        raw_results = recall_response.get("results") or []
        hits = []
        for mem in raw_results:
            raw_text = str(mem.get("content") or mem.get("result") or "")
            redacted_text = PIIRedactor.redact_pii(raw_text)
            mem_meta = mem.get("metadata") if isinstance(mem.get("metadata"), dict) else {}
            ts_raw = mem.get("timestamp")
            created_at = (
                datetime.utcfromtimestamp(float(ts_raw))
                if isinstance(ts_raw, (int, float))
                else datetime.utcnow()
            )
            custom_meta = mem_meta.get("custom") if isinstance(mem_meta.get("custom"), dict) else {}
            importance_raw = mem_meta.get("importance", 5)
            try:
                importance_val = max(1, min(10, int(round(float(importance_raw)))))
            except (TypeError, ValueError):
                importance_val = 5
            hits.append(
                ContextHit(
                    id=str(mem.get("id") or ""),
                    text=redacted_text,
                    preview=redacted_text[:100],
                    score=float(mem.get("similarity_score") or 0.0),
                    tags=list(mem_meta.get("tags") or []),
                    importance=importance_val,
                    decay_tier=str(custom_meta.get("decay_tier") or "long"),
                    created_at=created_at,
                    user_id=resolved_user_id,
                    org_id=resolved_tenant_id,
                    meta={
                        "source": recall_response.get("source", "neuro_recall"),
                        "memory_type": mem.get("memory_type"),
                        "tenant_filtered": True,
                        "degraded": bool(recall_response.get("degraded", False)),
                        "degradation_reason": recall_response.get("degradation_reason"),
                    },
                )
            )

        # Calculate timing
        query_duration = (datetime.utcnow() - start_time).total_seconds()
        query_time_ms = query_duration * 1000

        # Record metrics
        record_metrics(
            "search",
            "success",
            query_duration,
            request.user_id,
            request.org_id or "",
            "",
            correlation_id,
        )

        logger.info(
            "memory.search.completed",
            extra={
                "correlation_id": correlation_id,
                "user_id": resolved_user_id,
                "tenant_id": resolved_tenant_id,
                "hits_count": len(hits),
                "query_length": len(request.query),
                "top_k": request.top_k,
                "duration_ms": round(query_time_ms, 2),
            },
        )

        # End trace tracking
        if CORRELATION_AVAILABLE:
            tracker.end_trace(
                correlation_id,
                "success",
                {
                    "total_duration": query_duration,
                    "hits_count": len(hits),
                    "user_id": request.user_id,
                    "org_id": request.org_id,
                },
            )

        return MemSearchResponse(
            hits=hits,
            total_found=len(hits),
            query_time_ms=query_time_ms,
            correlation_id=correlation_id,
        )

    except HTTPException:
        # End trace for HTTP exceptions
        if CORRELATION_AVAILABLE:
            query_duration = (datetime.utcnow() - start_time).total_seconds()
            tracker.end_trace(
                correlation_id,
                "http_error",
                {
                    "total_duration": query_duration,
                    "user_id": request.user_id,
                    "org_id": request.org_id,
                },
            )
        raise
    except Exception as e:
        query_duration = (datetime.utcnow() - start_time).total_seconds()
        record_metrics(
            "search",
            "error",
            query_duration,
            request.user_id,
            request.org_id or "",
            "",
            correlation_id,
        )

        # End trace for general exceptions
        if CORRELATION_AVAILABLE:
            tracker.end_trace(
                correlation_id,
                "error",
                {
                    "total_duration": query_duration,
                    "error": str(e),
                    "user_id": request.user_id,
                    "org_id": request.org_id,
                },
            )

        logger.error(
            f"Memory search failed: {e}", extra={"correlation_id": correlation_id}
        )

        error_response = ErrorHandler.create_internal_error_response(
            correlation_id=correlation_id, path=str(http_request.url.path), error=e
        )
        raise HTTPException(
            status_code=500, detail=error_response.model_dump(mode="json")
        )


@router.post("/commit", response_model=MemCommitResponse)
async def memory_commit(request: MemCommit, http_request: Request):
    """
    Unified memory commit endpoint - CREATE operation for all interfaces.

    Stores new memories with decay policy assignment and tenant isolation.
    """
    start_time = datetime.utcnow()
    correlation_id = get_correlation_id(http_request)

    # Check RBAC permissions
    if not await check_rbac_scope(http_request, "memory:write"):
        record_metrics(
            "commit",
            "forbidden",
            0,
            request.user_id,
            request.org_id or "",
            request.decay,
            correlation_id,
        )
        error_response = ErrorHandler.create_authorization_error_response(
            correlation_id=correlation_id,
            path=str(http_request.url.path),
            message="Insufficient permissions for memory commit",
        )
        raise HTTPException(
            status_code=403, detail=error_response.model_dump(mode="json")
        )
    resolved_user_id, resolved_tenant_id = _resolve_principal_scope(
        http_request, request.user_id, request.org_id
    )

    try:
        # Field validations
        try:
            request.text = ValidationUtils.validate_text_content(request.text)
        except ValueError as e:
            commit_duration = (datetime.utcnow() - start_time).total_seconds()
            record_metrics(
                "commit",
                "validation_error",
                commit_duration,
                request.user_id,
                request.org_id or "",
                request.decay,
                correlation_id,
            )
            error_response = ErrorHandler.create_error_response(
                error_type=ErrorType.VALIDATION_ERROR,
                message=str(e),
                correlation_id=correlation_id,
                path=str(http_request.url.path),
                status_code=422,
                field_errors=[
                    FieldError(
                        field="text",
                        message=str(e),
                        code="invalid_text",
                        invalid_value=request.text,
                    )
                ],
            )
            raise HTTPException(
                status_code=422, detail=error_response.model_dump(mode="json")
            )

        try:
            request.tags = ValidationUtils.validate_tags(request.tags)
        except ValueError as e:
            commit_duration = (datetime.utcnow() - start_time).total_seconds()
            record_metrics(
                "commit",
                "validation_error",
                commit_duration,
                request.user_id,
                request.org_id or "",
                request.decay,
                correlation_id,
            )
            error_response = ErrorHandler.create_error_response(
                error_type=ErrorType.VALIDATION_ERROR,
                message=str(e),
                correlation_id=correlation_id,
                path=str(http_request.url.path),
                status_code=422,
                field_errors=[
                    FieldError(
                        field="tags",
                        message=str(e),
                        code="invalid_tags",
                        invalid_value=request.tags,
                    )
                ],
            )
            raise HTTPException(
                status_code=422, detail=error_response.model_dump(mode="json")
            )

        try:
            request.importance = ValidationUtils.validate_importance(request.importance)
        except ValueError as e:
            commit_duration = (datetime.utcnow() - start_time).total_seconds()
            record_metrics(
                "commit",
                "validation_error",
                commit_duration,
                request.user_id,
                request.org_id or "",
                request.decay,
                correlation_id,
            )
            error_response = ErrorHandler.create_error_response(
                error_type=ErrorType.VALIDATION_ERROR,
                message=str(e),
                correlation_id=correlation_id,
                path=str(http_request.url.path),
                status_code=422,
                field_errors=[
                    FieldError(
                        field="importance",
                        message=str(e),
                        code="invalid_importance",
                        invalid_value=request.importance,
                    )
                ],
            )
            raise HTTPException(
                status_code=422, detail=error_response.model_dump(mode="json")
            )

        if _memory_write_is_shadowed(resolved_user_id, resolved_tenant_id):
            commit_duration = (datetime.utcnow() - start_time).total_seconds()
            record_metrics(
                "commit",
                "shadow",
                commit_duration,
                resolved_user_id,
                resolved_tenant_id,
                request.decay,
                correlation_id,
            )
            return MemCommitResponse(
                id="",
                success=False,
                message="Memory learning is in shadow mode; no durable write was performed",
                correlation_id=correlation_id,
            )

        runtime = await resolve_memory_runtime()
        if not runtime.available or runtime.service is None:
            raise _service_unavailable_error(correlation_id, str(http_request.url.path), runtime.reason)
        commit_result = await runtime.service.commit_explicit_memory(
            tenant_id=resolved_tenant_id,
            user_id=resolved_user_id,
            text=request.text,
            tags=request.tags,
            importance=request.importance,
            decay=request.decay,
            source_type="chat_user",
            metadata={"source": "memory_commit_route", "api_operation": "memory_commit"},
            correlation_id=correlation_id,
            actor_id=resolved_user_id,
            policy_context={"memory_write_authorized": True},
        )
        success = bool(commit_result.get("success"))
        memory_id = str(commit_result.get("id") or "") if success else ""
        message = str(commit_result.get("message") or ("Memory committed successfully" if success else "Memory commit failed"))

        # Calculate timing
        commit_duration = (datetime.utcnow() - start_time).total_seconds()

        # Record metrics
        record_metrics(
            "commit",
            "success" if success else "error",
            commit_duration,
            request.user_id,
            request.org_id or "",
            request.decay,
            correlation_id,
        )

        return MemCommitResponse(
            id=memory_id if success else "",
            success=success,
            message=message,
            correlation_id=correlation_id,
        )

    except HTTPException:
        raise
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        commit_duration = (datetime.utcnow() - start_time).total_seconds()
        record_metrics(
            "commit",
            "error",
            commit_duration,
            request.user_id,
            request.org_id or "",
            request.decay,
            correlation_id,
        )

        logger.error(
            f"Memory commit failed: {e}", extra={"correlation_id": correlation_id}
        )

        error_response = ErrorHandler.create_internal_error_response(
            correlation_id=correlation_id, path=str(http_request.url.path), error=e
        )
        raise HTTPException(
            status_code=500, detail=error_response.model_dump(mode="json")
        )


@router.put("/{memory_id}", response_model=MemUpdateResponse)
async def memory_update(
    memory_id: str,
    request: MemUpdateRequest,
    http_request: Request,
    user_id: str = "",
    org_id: Optional[str] = None,
):
    """
    Unified memory update endpoint - UPDATE operation with version tracking.

    Updates existing memories with version history and importance recalculation.
    """
    start_time = datetime.utcnow()
    correlation_id = get_correlation_id(http_request)

    # Check RBAC permissions
    if not await check_rbac_scope(http_request, "memory:write"):
        record_metrics(
            "update", "forbidden", 0, user_id, org_id or "", "", correlation_id
        )
        error_response = ErrorHandler.create_authorization_error_response(
            correlation_id=correlation_id,
            path=str(http_request.url.path),
            message="Insufficient permissions for memory update",
        )
        raise HTTPException(
            status_code=403, detail=error_response.model_dump(mode="json")
        )

    try:
        # Field validations
        if request.text is not None:
            try:
                request.text = ValidationUtils.validate_text_content(request.text)
            except ValueError as e:
                update_duration = (datetime.utcnow() - start_time).total_seconds()
                record_metrics(
                    "update",
                    "validation_error",
                    update_duration,
                    user_id,
                    org_id or "",
                    "",
                    correlation_id,
                )
                error_response = ErrorHandler.create_error_response(
                    error_type=ErrorType.VALIDATION_ERROR,
                    message=str(e),
                    correlation_id=correlation_id,
                    path=str(http_request.url.path),
                    status_code=422,
                    field_errors=[
                        FieldError(
                            field="text",
                            message=str(e),
                            code="invalid_text",
                            invalid_value=request.text,
                        )
                    ],
                )
                raise HTTPException(
                    status_code=422, detail=error_response.model_dump(mode="json")
                )

        if request.tags is not None:
            try:
                request.tags = ValidationUtils.validate_tags(request.tags)
            except ValueError as e:
                update_duration = (datetime.utcnow() - start_time).total_seconds()
                record_metrics(
                    "update",
                    "validation_error",
                    update_duration,
                    user_id,
                    org_id or "",
                    "",
                    correlation_id,
                )
                error_response = ErrorHandler.create_error_response(
                    error_type=ErrorType.VALIDATION_ERROR,
                    message=str(e),
                    correlation_id=correlation_id,
                    path=str(http_request.url.path),
                    status_code=422,
                    field_errors=[
                        FieldError(
                            field="tags",
                            message=str(e),
                            code="invalid_tags",
                            invalid_value=request.tags,
                        )
                    ],
                )
                raise HTTPException(
                    status_code=422, detail=error_response.model_dump(mode="json")
                )

        if request.importance is not None:
            try:
                request.importance = ValidationUtils.validate_importance(
                    request.importance
                )
            except ValueError as e:
                update_duration = (datetime.utcnow() - start_time).total_seconds()
                record_metrics(
                    "update",
                    "validation_error",
                    update_duration,
                    user_id,
                    org_id or "",
                    "",
                    correlation_id,
                )
                error_response = ErrorHandler.create_error_response(
                    error_type=ErrorType.VALIDATION_ERROR,
                    message=str(e),
                    correlation_id=correlation_id,
                    path=str(http_request.url.path),
                    status_code=422,
                    field_errors=[
                        FieldError(
                            field="importance",
                            message=str(e),
                            code="invalid_importance",
                            invalid_value=request.importance,
                        )
                    ],
                )
                raise HTTPException(
                    status_code=422, detail=error_response.model_dump(mode="json")
                )

        resolved_user_id, resolved_tenant_id = _resolve_principal_scope(
            http_request, user_id, org_id
        )
        if _memory_write_is_shadowed(resolved_user_id, resolved_tenant_id):
            update_duration = (datetime.utcnow() - start_time).total_seconds()
            record_metrics(
                "update",
                "shadow",
                update_duration,
                resolved_user_id,
                resolved_tenant_id,
                "",
                correlation_id,
            )
            return MemUpdateResponse(
                success=False,
                message=(
                    f"Memory {memory_id} update skipped because memory learning is in shadow mode"
                ),
                correlation_id=correlation_id,
            )

        runtime = await resolve_memory_runtime()
        if not runtime.available or runtime.service is None:
            raise _service_unavailable_error(correlation_id, str(http_request.url.path), runtime.reason)

        update_result = await runtime.service.update_memory(
            memory_id,
            tenant_id=resolved_tenant_id,
            user_id=resolved_user_id,
            text=request.text,
            tags=request.tags,
            importance=request.importance,
            decay=request.decay,
            correlation_id=correlation_id,
            actor_id=resolved_user_id,
            policy_context={
                "memory_write_authorized": True,
                "memory_delete_authorized": True,
            },
        )
        if not update_result.get("found"):
            raise HTTPException(status_code=404, detail="Memory not found in authorized scope")
        success = bool(update_result.get("success"))
        message = str(update_result.get("message") or (f"Memory {memory_id} updated successfully" if success else "Memory update failed"))

        # Calculate timing
        update_duration = (datetime.utcnow() - start_time).total_seconds()

        # Record metrics
        record_metrics(
            "update",
            "success" if success else "error",
            update_duration,
            user_id,
            org_id or "",
            "",
            correlation_id,
        )

        return MemUpdateResponse(
            success=success, message=message, correlation_id=correlation_id
        )

    except HTTPException:
        raise
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        update_duration = (datetime.utcnow() - start_time).total_seconds()
        record_metrics(
            "update",
            "error",
            update_duration,
            user_id,
            org_id or "",
            "",
            correlation_id,
        )

        logger.error(
            f"Memory update failed: {e}", extra={"correlation_id": correlation_id}
        )

        error_response = ErrorHandler.create_internal_error_response(
            correlation_id=correlation_id, path=str(http_request.url.path), error=e
        )
        raise HTTPException(
            status_code=500, detail=error_response.model_dump(mode="json")
        )


@router.delete("/{memory_id}", response_model=MemDeleteResponse)
async def memory_delete(
    memory_id: str,
    http_request: Request,
    hard_delete: bool = False,
    user_id: str = "",
    org_id: Optional[str] = None,
):
    """
    Unified memory delete endpoint - DELETE operation with audit trails.

    Supports both soft deletion with audit trails and hard deletion for privacy compliance.
    """
    start_time = datetime.utcnow()
    correlation_id = get_correlation_id(http_request)

    # Check RBAC permissions
    if not await check_rbac_scope(http_request, "memory:write"):
        record_metrics(
            "delete", "forbidden", 0, user_id, org_id or "", "", correlation_id
        )
        error_response = ErrorHandler.create_authorization_error_response(
            correlation_id=correlation_id,
            path=str(http_request.url.path),
            message="Insufficient permissions for memory deletion",
        )
        raise HTTPException(
            status_code=403, detail=error_response.model_dump(mode="json")
        )
    resolved_user_id, resolved_tenant_id = _resolve_principal_scope(
        http_request, user_id, org_id
    )

    try:
        runtime = await resolve_memory_runtime()
        if not runtime.available or runtime.service is None:
            raise _service_unavailable_error(correlation_id, str(http_request.url.path), runtime.reason)
        delete_result = await runtime.service.delete_memory(
            memory_id,
            tenant_id=resolved_tenant_id,
            user_id=resolved_user_id,
            hard_delete=hard_delete,
            reason="api_user_delete",
            correlation_id=correlation_id,
            actor_id=resolved_user_id,
            policy_context={"memory_delete_authorized": True},
        )
        if not delete_result.get("found"):
            raise HTTPException(status_code=404, detail="Memory not found in authorized scope")
        success = bool(delete_result.get("success"))
        delete_type = "hard" if hard_delete else "soft"
        message = f"Memory {memory_id} {delete_type} deleted successfully" if success else "Memory deletion failed"

        # Calculate timing
        delete_duration = (datetime.utcnow() - start_time).total_seconds()

        # Record metrics
        record_metrics(
            "delete",
            "success" if success else "error",
            delete_duration,
            user_id,
            org_id or "",
            "",
            correlation_id,
        )

        return MemDeleteResponse(
            success=success, message=message, correlation_id=correlation_id
        )

    except HTTPException:
        raise
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        delete_duration = (datetime.utcnow() - start_time).total_seconds()
        record_metrics(
            "delete",
            "error",
            delete_duration,
            user_id,
            org_id or "",
            "",
            correlation_id,
        )

        logger.error(
            f"Memory deletion failed: {e}", extra={"correlation_id": correlation_id}
        )

        error_response = ErrorHandler.create_internal_error_response(
            correlation_id=correlation_id, path=str(http_request.url.path), error=e
        )
        raise HTTPException(
            status_code=500, detail=error_response.model_dump(mode="json")
        )


@router.get("/health")
async def health_check():
    """Health check for canonical memory runtime with live infrastructure readiness."""
    runtime = await resolve_memory_runtime()
    ready = False
    readiness: Dict[str, Any] = {"ready": False, "reason": runtime.reason}
    if runtime.available and runtime.service is not None:
        probe = getattr(runtime.service, "operational_readiness", None)
        if callable(probe):
            readiness = await probe()
            ready = bool(readiness.get("ready"))
        else:
            ready = True
            readiness = {"ready": True, "scope": "service_available"}
    return {
        "status": "healthy" if ready else "degraded",
        "service": "memory",
        "dependencies": {
            "memory_service": ready,
            "rbac": RBAC_AVAILABLE,
            "metrics": METRICS_AVAILABLE,
        },
        "readiness": readiness,
        "timestamp": datetime.utcnow().isoformat(),
    }


# Export router for inclusion in main FastAPI app
__all__ = ["router"]

@router.get('/observability/events')
async def get_memory_observability_events(
    http_request: Request,
    conversation_id: Optional[str] = None,
    request_id: Optional[str] = None,
):
    """Authenticated memory observability event stream status."""
    correlation_id = get_correlation_id(http_request)
    if not await check_rbac_scope(http_request, "memory:read"):
        raise HTTPException(status_code=403, detail="Insufficient permissions for memory observability")
    resolved_user_id, resolved_tenant_id = _resolve_principal_scope(http_request, "", None)
    return {
        'correlation_id': correlation_id,
        'request_id': request_id,
        'conversation_id': conversation_id,
        'tenant_id': resolved_tenant_id,
        'user_id': resolved_user_id,
        'observability_status': 'metrics_only_no_event_stream_wired',
        'events': [],
    }


@router.get('/observability/summary')
async def get_memory_observability_summary(
    http_request: Request,
    conversation_id: Optional[str] = None,
    request_id: Optional[str] = None,
):
    """Authenticated memory observability summary backed by runtime metrics."""
    from ai_karen_engine.core.memory.telemetry import memory_metrics

    correlation_id = get_correlation_id(http_request)
    if not await check_rbac_scope(http_request, "memory:read"):
        raise HTTPException(status_code=403, detail="Insufficient permissions for memory observability")
    resolved_user_id, resolved_tenant_id = _resolve_principal_scope(http_request, "", None)
    metrics_snapshot = memory_metrics.snapshot()
    return {
        'correlation_id': correlation_id,
        'request_id': request_id,
        'conversation_id': conversation_id,
        'tenant_id': resolved_tenant_id,
        'user_id': resolved_user_id,
        'observability_status': 'process_metrics_snapshot',
        'metrics': metrics_snapshot,
        'summary': {
            'memory_used': bool(metrics_snapshot.get('recall_hits', 0) > 0),
            'activation_mode': 'neuro_recall',
            'memory_classes': [],
            'stores_queried': ['postgres', 'redis_stm'],
            'store_latencies_ms': {},
            'result_count': int(metrics_snapshot.get('recall_hits', 0)),
            'selected_count': int(metrics_snapshot.get('recall_hits', 0)),
            'token_budget': 0,
            'degraded': False,
            'degradation_reason': None,
            'circuit_breaker_state': 'closed',
            'writeback_status': (
                'persisted' if metrics_snapshot.get('ledger_writes', 0) > 0 else 'none'
            ),
        },
    }


@router.get('/admin/observability')
async def get_admin_memory_observability(
    http_request: Request,
    conversation_id: Optional[str] = None,
    request_id: Optional[str] = None,
):
    if not await check_rbac_scope(http_request, "admin:read"):
        raise HTTPException(status_code=403, detail="Admin permissions required for memory observability")
    summary = await get_memory_observability_summary(
        http_request, conversation_id=conversation_id, request_id=request_id
    )
    events = await get_memory_observability_events(
        http_request, conversation_id=conversation_id, request_id=request_id
    )
    return {
        'correlation_id': summary.get('correlation_id'),
        'request_id': request_id,
        'conversation_id': conversation_id,
        'observability_status': summary.get('observability_status'),
        'metrics': summary.get('metrics', {}),
        'events': events.get('events', []),
        'summary': summary.get('summary', {}),
    }
