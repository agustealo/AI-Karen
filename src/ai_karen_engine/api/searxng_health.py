"""
SearXNG Health Check Endpoint

This module provides a health check endpoint that can be used by the Karen
backend to monitor SearXNG service health and readiness.
"""

import asyncio
import logging
from typing import Dict, Any

from fastapi import APIRouter, HTTPException
from prometheus_client import generate_latest

from .searxng_readiness import (
    SearXNGReadinessChecker,
    HealthLevel,
    ServiceStatus,
    ReadinessAssessment
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/searxng", tags=["searxng"])

# Global readiness checker instance
_readiness_checker: SearXNGReadinessChecker = None


@router.on_event("startup")
async def startup_event():
    """Initialize readiness checker on startup"""
    global _readiness_checker
    _readiness_checker = SearXNGReadinessChecker()
    logger.info("SearXNG health check endpoint initialized")


@router.get("/health")
async def health_check():
    """
    Basic health check endpoint.
    
    Returns:
        Dict with basic health status
    """
    try:
        async with _readiness_checker as checker:
            # Only check basic levels for quick health check
            assessment = await checker.check_readiness([
                HealthLevel.CONTAINER,
                HealthLevel.HTTP,
                HealthLevel.JSON_API
            ])
            
            # Determine if service is healthy
            is_healthy = assessment.overall_status == ServiceStatus.HEALTHY
            
            return {
                "status": "healthy" if is_healthy else "unhealthy",
                "service": "searxng",
                "timestamp": assessment.last_check,
                "details": {
                    "container": assessment.results.get(HealthLevel.CONTAINER, {}).get("status", ServiceStatus.UNKNOWN).value,
                    "http": assessment.results.get(HealthLevel.HTTP, {}).get("status", ServiceStatus.UNKNOWN).value,
                    "json_api": assessment.results.get(HealthLevel.JSON_API, {}).get("status", ServiceStatus.UNKNOWN).value,
                }
            }
    
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        raise HTTPException(status_code=503, detail=f"Health check failed: {str(e)}")


@router.get("/readiness")
async def readiness_check():
    """
    Comprehensive readiness check endpoint.
    
    Returns:
        Dict with detailed readiness assessment
    """
    try:
        async with _readiness_checker as checker:
            assessment = await checker.check_readiness()
            
            # Format response
            response = {
                "status": assessment.overall_status.value,
                "service": "searxng",
                "timestamp": assessment.last_check,
                "message": assessment.overall_message,
                "readiness_score": checker._calculate_readiness_score(assessment),
                "levels": {},
                "engines": {
                    "healthy": assessment.healthy_engines,
                    "unresponsive": assessment.unresponsive_engines
                }
            }
            
            # Add detailed level information
            for level, result in assessment.results.items():
                response["levels"][level.value] = {
                    "status": result.status.value,
                    "message": result.message,
                    "latency_ms": result.latency_ms,
                    "details": result.details
                }
            
            return response
    
    except Exception as e:
        logger.error(f"Readiness check failed: {e}")
        raise HTTPException(status_code=503, detail=f"Readiness check failed: {str(e)}")


@router.get("/metrics")
async def metrics():
    """
    Prometheus metrics endpoint.
    
    Returns:
        Prometheus metrics in text format
    """
    try:
        return generate_latest()
    
    except Exception as e:
        logger.error(f"Metrics generation failed: {e}")
        raise HTTPException(status_code=500, detail=f"Metrics generation failed: {str(e)}")


@router.get("/engines")
async def engine_status():
    """
    Engine status endpoint.
    
    Returns:
        Dict with engine status information
    """
    try:
        async with _readiness_checker as checker:
            # Focus on engine registration and retrieval
            assessment = await checker.check_readiness([
                HealthLevel.ENGINE_REGISTRATION,
                HealthLevel.RETRIEVAL
            ])
            
            response = {
                "timestamp": assessment.last_check,
                "overall_status": assessment.overall_status.value,
                "engines": {
                    "healthy": assessment.healthy_engines,
                    "unresponsive": assessment.unresponsive_engines
                }
            }
            
            # Add detailed engine information if available
            if HealthLevel.ENGINE_REGISTRATION in assessment.results:
                details = assessment.results[HealthLevel.ENGINE_REGISTRATION].details
                response["engine_registration"] = details
            
            if HealthLevel.RETRIEVAL in assessment.results:
                details = assessment.results[HealthLevel.RETRIEVAL].details
                response["retrieval"] = details
            
            return response
    
    except Exception as e:
        logger.error(f"Engine status check failed: {e}")
        raise HTTPException(status_code=503, detail=f"Engine status check failed: {str(e)}")


@router.get("/test")
async def test_endpoint():
    """
    Test endpoint for manual verification.
    
    Returns:
        Dict with test results
    """
    try:
        async with _readiness_checker as checker:
            assessment = await checker.check_readiness()
            
            # Generate test report
            report = checker.generate_status_report(assessment)
            
            return {
                "status": "completed",
                "timestamp": assessment.last_check,
                "overall_status": assessment.overall_status.value,
                "report": report,
                "summary": {
                    "total_levels": len(assessment.results),
                    "healthy_levels": sum(1 for r in assessment.results.values() if r.status == ServiceStatus.HEALTHY),
                    "degraded_levels": sum(1 for r in assessment.results.values() if r.status == ServiceStatus.DEGRADED),
                    "unhealthy_levels": sum(1 for r in assessment.results.values() if r.status == ServiceStatus.UNHEALTHY),
                }
            }
    
    except Exception as e:
        logger.error(f"Test endpoint failed: {e}")
        raise HTTPException(status_code=503, detail=f"Test endpoint failed: {str(e)}")


@router.get("/config")
async def configuration_info():
    """
    Configuration information endpoint.
    
    Returns:
        Dict with configuration information
    """
    try:
        # This would normally read actual configuration
        # For now, return template information
        return {
            "service": "searxng",
            "version": "2026.11.23-a7163d091",
            "configuration": {
                "contact_url": "mailto:admin@ai-karen.local",
                "base_url": "http://localhost:8088/",
                "timeout": 5.0,
                "max_retries": 3,
                "engines": {
                    "wikipedia": {"enabled": True, "requires_contact": True},
                    "wikidata": {"enabled": True, "requires_contact": True},
                    "openstreetmap": {"enabled": True, "requires_contact": True},
                    "bing news": {"enabled": True, "requires_contact": False},
                    "reuters": {"enabled": True, "requires_contact": False},
                }
            },
            "endpoints": {
                "health": "/searxng/health",
                "readiness": "/searxng/readiness",
                "metrics": "/searxng/metrics",
                "engines": "/searxng/engines",
                "test": "/searxng/test",
                "config": "/searxng/config"
            }
        }
    
    except Exception as e:
        logger.error(f"Configuration info failed: {e}")
        raise HTTPException(status_code=500, detail=f"Configuration info failed: {str(e)}")