"""
SearXNG Readiness Contracts

This module extends the canonical search-provider health and readiness contracts
to distinguish multiple levels of service health:

1. Container liveness - Docker container is running
2. HTTP accessibility - Service responds to HTTP requests
3. JSON API availability - Service returns valid JSON responses
4. Engine registration - Individual search engines are registered
5. Successful retrieval - Service returns actual search results
6. Partial engine failures - Some engines work, others don't
7. Empty or unusable results - Service works but returns no useful results
8. Provider degradation - Service is degraded but functional

The module provides bounded functional probes rather than repeatedly querying
external engines during every container health check.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import aiohttp
from prometheus_client import Counter, Gauge, Histogram

logger = logging.getLogger(__name__)

# Metrics
SEARXNG_HEALTH_CHECKS = Counter(
    "karen_searxng_health_checks_total",
    "Total SearXNG health checks",
    ["level", "status"]
)

SEARXNG_HEALTH_LATENCY = Histogram(
    "karen_searxng_health_check_latency_seconds",
    "SearXNG health check latency in seconds",
    ["level"]
)

SEARXNG_ENGINE_STATUS = Gauge(
    "karen_searxng_engine_status",
    "SearXNG engine status (1=healthy, 0=unhealthy, 0.5=degraded)",
    ["engine"]
)

SEARXNG_READINESS_LEVEL = Gauge(
    "karen_searxng_readiness_level",
    "SearXNG readiness level (0-1)",
    ["level"]
)


class HealthLevel(Enum):
    """Different levels of health checking"""
    CONTAINER = "container"
    HTTP = "http"
    JSON_API = "json_api"
    ENGINE_REGISTRATION = "engine_registration"
    RETRIEVAL = "retrieval"
    OVERALL = "overall"


class ServiceStatus(Enum):
    """Service status enumeration"""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass
class HealthResult:
    """Result of a health check at a specific level"""
    level: HealthLevel
    status: ServiceStatus
    message: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class ReadinessAssessment:
    """Complete readiness assessment across all levels"""
    results: Dict[HealthLevel, HealthResult] = field(default_factory=dict)
    overall_status: ServiceStatus = ServiceStatus.UNKNOWN
    overall_message: str = ""
    degraded_engines: List[str] = field(default_factory=list)
    healthy_engines: List[str] = field(default_factory=list)
    unresponsive_engines: List[str] = field(default_factory=list)
    last_check: float = field(default_factory=time.time)


class SearXNGReadinessChecker:
    """Multi-level SearXNG readiness checker"""
    
    def __init__(self, base_url: str = "http://localhost:8088", timeout: float = 5.0):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.session: Optional[aiohttp.ClientSession] = None
        
        # Test queries for different levels
        self.test_queries = {
            HealthLevel.CONTAINER: None,  # Just check container
            HealthLevel.HTTP: "/healthz",
            HealthLevel.JSON_API: "/search",
            HealthLevel.ENGINE_REGISTRATION: "/search",
            HealthLevel.RETRIEVAL: "/search"
        }
        
        # Test parameters
        self.test_params = {
            HealthLevel.JSON_API: {
                "q": "test",
                "format": "json"
            },
            HealthLevel.ENGINE_REGISTRATION: {
                "q": "test",
                "format": "json"
            },
            HealthLevel.RETRIEVAL: {
                "q": "technology news 2026",
                "format": "json",
                "categories": "news",
                "time_range": "day"
            }
        }
    
    async def __aenter__(self):
        """Async context manager entry"""
        if self.session is None:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            self.session = aiohttp.ClientSession(timeout=timeout)
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit"""
        if self.session:
            await self.session.close()
            self.session = None
    
    async def check_container_health(self) -> HealthResult:
        """Check container liveness using Docker"""
        start_time = time.time()
        
        try:
            # Use docker compose to check container status
            import subprocess
            result = subprocess.run(
                ["docker", "compose", "ps", "--filter", "name=searxng", "--format", "{{.Status}}"],
                capture_output=True,
                text=True,
                timeout=self.timeout
            )
            
            if result.returncode == 0:
                status = result.stdout.strip()
                if "running" in status.lower() or "healthy" in status.lower():
                    return HealthResult(
                        level=HealthLevel.CONTAINER,
                        status=ServiceStatus.HEALTHY,
                        message=f"Container is running: {status}",
                        latency_ms=(time.time() - start_time) * 1000
                    )
                else:
                    return HealthResult(
                        level=HealthLevel.CONTAINER,
                        status=ServiceStatus.UNHEALTHY,
                        message=f"Container is not running: {status}",
                        latency_ms=(time.time() - start_time) * 1000
                    )
            else:
                return HealthResult(
                    level=HealthLevel.CONTAINER,
                    status=ServiceStatus.UNHEALTHY,
                    message=f"Docker check failed: {result.stderr}",
                    latency_ms=(time.time() - start_time) * 1000
                )
        
        except asyncio.TimeoutError:
            return HealthResult(
                level=HealthLevel.CONTAINER,
                status=ServiceStatus.UNHEALTHY,
                message="Container health check timed out",
                latency_ms=self.timeout * 1000
            )
        except Exception as e:
            return HealthResult(
                level=HealthLevel.CONTAINER,
                status=ServiceStatus.UNHEALTHY,
                message=f"Container health check failed: {str(e)}",
                latency_ms=(time.time() - start_time) * 1000
            )
    
    async def check_http_accessibility(self) -> HealthResult:
        """Check HTTP accessibility"""
        start_time = time.time()
        url = urljoin(self.base_url, self.test_queries[HealthLevel.HTTP])
        
        try:
            async with self.session.get(url) as response:
                if response.status == 200:
                    return HealthResult(
                        level=HealthLevel.HTTP,
                        status=ServiceStatus.HEALTHY,
                        message=f"HTTP accessible: {response.status}",
                        latency_ms=(time.time() - start_time) * 1000,
                        details={"status_code": response.status}
                    )
                else:
                    return HealthResult(
                        level=HealthLevel.HTTP,
                        status=ServiceStatus.UNHEALTHY,
                        message=f"HTTP not accessible: {response.status}",
                        latency_ms=(time.time() - start_time) * 1000,
                        details={"status_code": response.status}
                    )
        
        except asyncio.TimeoutError:
            return HealthResult(
                level=HealthLevel.HTTP,
                status=ServiceStatus.UNHEALTHY,
                message="HTTP accessibility check timed out",
                latency_ms=self.timeout * 1000
            )
        except Exception as e:
            return HealthResult(
                level=HealthLevel.HTTP,
                status=ServiceStatus.UNHEALTHY,
                message=f"HTTP accessibility check failed: {str(e)}",
                latency_ms=(time.time() - start_time) * 1000
            )
    
    async def check_json_api_availability(self) -> HealthResult:
        """Check JSON API availability"""
        start_time = time.time()
        url = urljoin(self.base_url, self.test_queries[HealthLevel.JSON_API])
        params = self.test_params[HealthLevel.JSON_API]
        
        try:
            async with self.session.get(url, params=params) as response:
                if response.status == 200:
                    try:
                        data = await response.json()
                        
                        # Basic JSON structure validation
                        if isinstance(data, dict) and "results" in data:
                            return HealthResult(
                                level=HealthLevel.JSON_API,
                                status=ServiceStatus.HEALTHY,
                                message="JSON API available and valid",
                                latency_ms=(time.time() - start_time) * 1000,
                                details={
                                    "status_code": response.status,
                                    "results_count": len(data.get("results", [])),
                                    "has_unresponsive": "unresponsive_engines" in data
                                }
                            )
                        else:
                            return HealthResult(
                                level=HealthLevel.JSON_API,
                                status=ServiceStatus.DEGRADED,
                                message="JSON API available but invalid structure",
                                latency_ms=(time.time() - start_time) * 1000,
                                details={"status_code": response.status}
                            )
                    
                    except json.JSONDecodeError:
                        return HealthResult(
                            level=HealthLevel.JSON_API,
                            status=ServiceStatus.UNHEALTHY,
                            message="JSON API returned non-JSON response",
                            latency_ms=(time.time() - start_time) * 1000,
                            details={"status_code": response.status}
                        )
                else:
                    return HealthResult(
                        level=HealthLevel.JSON_API,
                        status=ServiceStatus.UNHEALTHY,
                        message=f"JSON API not accessible: {response.status}",
                        latency_ms=(time.time() - start_time) * 1000,
                        details={"status_code": response.status}
                    )
        
        except asyncio.TimeoutError:
            return HealthResult(
                level=HealthLevel.JSON_API,
                status=ServiceStatus.UNHEALTHY,
                message="JSON API check timed out",
                latency_ms=self.timeout * 1000
            )
        except Exception as e:
            return HealthResult(
                level=HealthLevel.JSON_API,
                status=ServiceStatus.UNHEALTHY,
                message=f"JSON API check failed: {str(e)}",
                latency_ms=(time.time() - start_time) * 1000
            )
    
    async def check_engine_registration(self) -> HealthResult:
        """Check engine registration status"""
        start_time = time.time()
        url = urljoin(self.base_url, self.test_queries[HealthLevel.ENGINE_REGISTRATION])
        params = self.test_params[HealthLevel.ENGINE_REGISTRATION]
        
        try:
            async with self.session.get(url, params=params) as response:
                if response.status == 200:
                    try:
                        data = await response.json()
                        
                        # Analyze engine registration
                        unresponsive_engines = data.get("unresponsive_engines", [])
                        results = data.get("results", [])
                        
                        # Update engine status metrics
                        for engine, reason in unresponsive_engines:
                            SEARXNG_ENGINE_STATUS.labels(engine=engine).set(0)
                        
                        if results:
                            # Some engines are working
                            if len(unresponsive_engines) == 0:
                                status = ServiceStatus.HEALTHY
                                message = "All engines registered successfully"
                            else:
                                status = ServiceStatus.DEGRADED
                                message = f"Some engines registered: {len(results)} results, {len(unresponsive_engines)} unresponsive"
                            
                            return HealthResult(
                                level=HealthLevel.ENGINE_REGISTRATION,
                                status=status,
                                message=message,
                                latency_ms=(time.time() - start_time) * 1000,
                                details={
                                    "results_count": len(results),
                                    "unresponsive_count": len(unresponsive_engines),
                                    "unresponsive_engines": unresponsive_engines
                                }
                            )
                        else:
                            return HealthResult(
                                level=HealthLevel.ENGINE_REGISTRATION,
                                status=ServiceStatus.UNHEALTHY,
                                message="No engines registered",
                                latency_ms=(time.time() - start_time) * 1000,
                                details={"unresponsive_engines": unresponsive_engines}
                            )
                    
                    except json.JSONDecodeError:
                        return HealthResult(
                            level=HealthLevel.ENGINE_REGISTRATION,
                            status=ServiceStatus.UNHEALTHY,
                            message="Engine registration check returned invalid JSON",
                            latency_ms=(time.time() - start_time) * 1000
                        )
                else:
                    return HealthResult(
                        level=HealthLevel.ENGINE_REGISTRATION,
                        status=ServiceStatus.UNHEALTHY,
                        message=f"Engine registration check failed: {response.status}",
                        latency_ms=(time.time() - start_time) * 1000,
                        details={"status_code": response.status}
                    )
        
        except asyncio.TimeoutError:
            return HealthResult(
                level=HealthLevel.ENGINE_REGISTRATION,
                status=ServiceStatus.UNHEALTHY,
                message="Engine registration check timed out",
                latency_ms=self.timeout * 1000
            )
        except Exception as e:
            return HealthResult(
                level=HealthLevel.ENGINE_REGISTRATION,
                status=ServiceStatus.UNHEALTHY,
                message=f"Engine registration check failed: {str(e)}",
                latency_ms=(time.time() - start_time) * 1000
            )
    
    async def check_successful_retrieval(self) -> HealthResult:
        """Check successful search retrieval"""
        start_time = time.time()
        url = urljoin(self.base_url, self.test_queries[HealthLevel.RETRIEVAL])
        params = self.test_params[HealthLevel.RETRIEVAL]
        
        try:
            async with self.session.get(url, params=params) as response:
                if response.status == 200:
                    try:
                        data = await response.json()
                        
                        results = data.get("results", [])
                        unresponsive_engines = data.get("unresponsive_engines", [])
                        
                        # Check if results are meaningful
                        meaningful_results = 0
                        for result in results:
                            if (result.get("title") and 
                                result.get("url") and 
                                result.get("content")):
                                meaningful_results += 1
                        
                        if meaningful_results >= 3:  # At least 3 meaningful results
                            status = ServiceStatus.HEALTHY
                            message = f"Successful retrieval: {meaningful_results} meaningful results"
                        elif meaningful_results > 0:
                            status = ServiceStatus.DEGRADED
                            message = f"Partial retrieval: {meaningful_results} meaningful results"
                        else:
                            status = ServiceStatus.UNHEALTHY
                            message = "No meaningful results found"
                        
                        return HealthResult(
                            level=HealthLevel.RETRIEVAL,
                            status=status,
                            message=message,
                            latency_ms=(time.time() - start_time) * 1000,
                            details={
                                "total_results": len(results),
                                "meaningful_results": meaningful_results,
                                "unresponsive_engines": unresponsive_engines
                            }
                        )
                    
                    except json.JSONDecodeError:
                        return HealthResult(
                            level=HealthLevel.RETRIEVAL,
                            status=ServiceStatus.UNHEALTHY,
                            message="Retrieval check returned invalid JSON",
                            latency_ms=(time.time() - start_time) * 1000
                        )
                else:
                    return HealthResult(
                        level=HealthLevel.RETRIEVAL,
                        status=ServiceStatus.UNHEALTHY,
                        message=f"Retrieval check failed: {response.status}",
                        latency_ms=(time.time() - start_time) * 1000,
                        details={"status_code": response.status}
                    )
        
        except asyncio.TimeoutError:
            return HealthResult(
                level=HealthLevel.RETRIEVAL,
                status=ServiceStatus.UNHEALTHY,
                message="Retrieval check timed out",
                latency_ms=self.timeout * 1000
            )
        except Exception as e:
            return HealthResult(
                level=HealthLevel.RETRIEVAL,
                status=ServiceStatus.UNHEALTHY,
                message=f"Retrieval check failed: {str(e)}",
                latency_ms=(time.time() - start_time) * 1000
            )
    
    async def check_readiness(self, levels: List[HealthLevel] = None) -> ReadinessAssessment:
        """Perform complete readiness assessment"""
        if levels is None:
            levels = list(HealthLevel)
        
        assessment = ReadinessAssessment()
        
        # Check each level
        for level in levels:
            try:
                if level == HealthLevel.CONTAINER:
                    result = await self.check_container_health()
                elif level == HealthLevel.HTTP:
                    result = await self.check_http_accessibility()
                elif level == HealthLevel.JSON_API:
                    result = await self.check_json_api_availability()
                elif level == HealthLevel.ENGINE_REGISTRATION:
                    result = await self.check_engine_registration()
                elif level == HealthLevel.RETRIEVAL:
                    result = await self.check_successful_retrieval()
                else:
                    continue
                
                assessment.results[level] = result
                
                # Update metrics
                SEARXNG_HEALTH_CHECKS.labels(
                    level=level.value,
                    status=result.status.value
                ).inc()
                
                SEARXNG_HEALTH_LATENCY.labels(level=level.value).observe(result.latency_ms / 1000)
                
                # Collect engine status
                if level == HealthLevel.ENGINE_REGISTRATION:
                    details = result.details
                    if "unresponsive_engines" in details:
                        for engine, reason in details["unresponsive_engines"]:
                            assessment.unresponsive_engines.append(f"{engine}:{reason}")
                    if details.get("results_count", 0) > 0:
                        assessment.healthy_engines.append("working")
                
            except Exception as e:
                logger.error(f"Error checking {level.value}: {e}")
                assessment.results[level] = HealthResult(
                    level=level,
                    status=ServiceStatus.UNHEALTHY,
                    message=f"Check failed: {str(e)}",
                    latency_ms=self.timeout * 1000
                )
        
        # Determine overall status
        assessment.overall_status, assessment.overall_message = self._determine_overall_status(assessment)
        
        # Update overall readiness gauge
        readiness_score = self._calculate_readiness_score(assessment)
        SEARXNG_READINESS_LEVEL.labels(level="overall").set(readiness_score)
        
        assessment.last_check = time.time()
        
        return assessment
    
    def _determine_overall_status(self, assessment: ReadinessAssessment) -> Tuple[ServiceStatus, str]:
        """Determine overall service status"""
        results = assessment.results
        
        # If no results, return unknown
        if not results:
            return ServiceStatus.UNKNOWN, "No health checks performed"
        
        # Check critical levels first
        if HealthLevel.CONTAINER in results:
            container_status = results[HealthLevel.CONTAINER].status
            if container_status == ServiceStatus.UNHEALTHY:
                return ServiceStatus.UNHEALTHY, "Container is not running"
        
        if HealthLevel.HTTP in results:
            http_status = results[HealthLevel.HTTP].status
            if http_status == ServiceStatus.UNHEALTHY:
                return ServiceStatus.UNHEALTHY, "Service is not accessible via HTTP"
        
        if HealthLevel.JSON_API in results:
            json_status = results[HealthLevel.JSON_API].status
            if json_status == ServiceStatus.UNHEALTHY:
                return ServiceStatus.UNHEALTHY, "JSON API is not available"
        
        # Check retrieval capability
        if HealthLevel.RETRIEVAL in results:
            retrieval_status = results[HealthLevel.RETRIEVAL].status
            if retrieval_status == ServiceStatus.HEALTHY:
                return ServiceStatus.HEALTHY, "Service is fully operational"
            elif retrieval_status == ServiceStatus.DEGRADED:
                return ServiceStatus.DEGRADED, "Service is degraded but functional"
            else:
                return ServiceStatus.UNHEALTHY, "Service is not returning results"
        
        # If we get here, check engine registration
        if HealthLevel.ENGINE_REGISTRATION in results:
            engine_status = results[HealthLevel.ENGINE_REGISTRATION].status
            if engine_status == ServiceStatus.HEALTHY:
                return ServiceStatus.HEALTHY, "Engines are registered"
            elif engine_status == ServiceStatus.DEGRADED:
                return ServiceStatus.DEGRADED, "Some engines are registered"
            else:
                return ServiceStatus.UNHEALTHY, "No engines are registered"
        
        # Default to unknown
        return ServiceStatus.UNKNOWN, "Unable to determine service status"
    
    def _calculate_readiness_score(self, assessment: ReadinessAssessment) -> float:
        """Calculate overall readiness score (0-1)"""
        if not assessment.results:
            return 0.0
        
        # Weight different levels
        weights = {
            HealthLevel.CONTAINER: 0.2,
            HealthLevel.HTTP: 0.2,
            HealthLevel.JSON_API: 0.2,
            HealthLevel.ENGINE_REGISTRATION: 0.2,
            HealthLevel.RETRIEVAL: 0.2
        }
        
        total_score = 0.0
        total_weight = 0.0
        
        for level, weight in weights.items():
            if level in assessment.results:
                result = assessment.results[level]
                if result.status == ServiceStatus.HEALTHY:
                    score = 1.0
                elif result.status == ServiceStatus.DEGRADED:
                    score = 0.5
                else:
                    score = 0.0
                
                total_score += score * weight
                total_weight += weight
        
        return total_score / total_weight if total_weight > 0 else 0.0
    
    def generate_status_report(self, assessment: ReadinessAssessment) -> str:
        """Generate human-readable status report"""
        report = []
        report.append("SearXNG Readiness Assessment Report")
        report.append("=" * 40)
        report.append("")
        
        # Overall status
        status_color = {
            ServiceStatus.HEALTHY: "\033[92m",  # Green
            ServiceStatus.DEGRADED: "\033[93m",  # Yellow
            ServiceStatus.UNHEALTHY: "\033[91m",  # Red
            ServiceStatus.UNKNOWN: "\033[94m"   # Blue
        }
        
        status_text = status_color[assessment.overall_status]
        report.append(f"Overall Status: {status_text}{assessment.overall_status.value.upper()}\033[0m")
        report.append(f"Message: {assessment.overall_message}")
        report.append("")
        
        # Detailed results by level
        for level, result in assessment.results.items():
            level_color = status_color[result.status]
            report.append(f"{level.value.replace('_', ' ').title()}:")
            report.append(f"  Status: {level_color}{result.status.value.upper()}\033[0m")
            report.append(f"  Message: {result.message}")
            if result.details:
                report.append(f"  Details: {result.details}")
            report.append("")
        
        # Engine status
        if assessment.healthy_engines:
            report.append(f"Healthy engines: {len(assessment.healthy_engines)}")
        if assessment.unresponsive_engines:
            report.append(f"Unresponsive engines: {len(assessment.unresponsive_engines)}")
            for engine in assessment.unresponsive_engines[:5]:  # Show first 5
                report.append(f"  - {engine}")
            if len(assessment.unresponsive_engines) > 5:
                report.append(f"  ... and {len(assessment.unresponsive_engines) - 5} more")
        
        return "\n".join(report)


async def main():
    """Example usage"""
    async with SearXNGReadinessChecker() as checker:
        assessment = await checker.check_readiness()
        
        print(checker.generate_status_report(assessment))
        
        # Return appropriate exit code
        if assessment.overall_status == ServiceStatus.HEALTHY:
            print("\n✓ Service is ready for production use")
            return 0
        elif assessment.overall_status == ServiceStatus.DEGRADED:
            print("\n⚠ Service is degraded but functional")
            return 1
        else:
            print("\n✗ Service is not ready")
            return 2


if __name__ == "__main__":
    import sys
    sys.exit(asyncio.run(main()))