"""
SearXNG Readiness Checker

This module provides comprehensive multi-level health checking for SearXNG
service integration. It checks container status, HTTP accessibility,
JSON API functionality, engine registration, and search retrieval.
"""

import asyncio
import aiohttp
import time
import logging
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime

logger = logging.getLogger(__name__)


class ServiceStatus(Enum):
    """Service status enumeration"""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class HealthLevel(Enum):
    """Health check levels"""
    CONTAINER = "container"
    HTTP = "http"
    JSON_API = "json_api"
    ENGINE_REGISTRATION = "engine_registration"
    RETRIEVAL = "retrieval"


@dataclass
class ReadinessResult:
    """Individual readiness check result"""
    status: ServiceStatus
    message: str
    latency_ms: float
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ReadinessAssessment:
    """Complete readiness assessment"""
    last_check: datetime
    overall_status: ServiceStatus
    overall_message: str
    results: Dict[HealthLevel, ReadinessResult]
    healthy_engines: List[str]
    unresponsive_engines: List[str]


class SearXNGReadinessChecker:
    """Multi-level SearXNG readiness checker"""
    
    def __init__(self, searxng_url: str = "http://localhost:8080", timeout: float = 5.0):
        self.searxng_url = searxng_url.rstrip('/')
        self.timeout = timeout
        self.session: Optional[aiohttp.ClientSession] = None
    
    async def __aenter__(self):
        """Async context manager entry"""
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout),
            headers={"User-Agent": "SearXNG-Readiness-Checker/1.0"}
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit"""
        if self.session:
            await self.session.close()
    
    async def check_readiness(self, levels: Optional[List[HealthLevel]] = None) -> ReadinessAssessment:
        """Perform comprehensive readiness assessment"""
        if levels is None:
            levels = list(HealthLevel)
        
        start_time = time.time()
        results = {}
        healthy_engines = []
        unresponsive_engines = []
        
        # Check each level
        for level in levels:
            try:
                result = await self._check_level(level)
                results[level] = result
                
                # Collect engine information
                if level == HealthLevel.ENGINE_REGISTRATION:
                    healthy_engines.extend(result.details.get('healthy_engines', []))
                    unresponsive_engines.extend(result.details.get('unresponsive_engines', []))
                
            except Exception as e:
                logger.error(f"Error checking {level.value}: {e}")
                results[level] = ReadinessResult(
                    status=ServiceStatus.UNHEALTHY,
                    message=f"Check failed: {str(e)}",
                    latency_ms=0,
                    details={"error": str(e)}
                )
        
        # Calculate overall status
        overall_status, overall_message = self._calculate_overall_status(results)
        
        assessment = ReadinessAssessment(
            last_check=datetime.now(),
            overall_status=overall_status,
            overall_message=overall_message,
            results=results,
            healthy_engines=healthy_engines,
            unresponsive_engines=unresponsive_engines
        )
        
        return assessment
    
    async def _check_level(self, level: HealthLevel) -> ReadinessResult:
        """Check specific health level"""
        start_time = time.time()
        
        try:
            if level == HealthLevel.CONTAINER:
                return await self._check_container_health(start_time)
            elif level == HealthLevel.HTTP:
                return await self._check_http_health(start_time)
            elif level == HealthLevel.JSON_API:
                return await self._check_json_api_health(start_time)
            elif level == HealthLevel.ENGINE_REGISTRATION:
                return await self._check_engine_registration(start_time)
            elif level == HealthLevel.RETRIEVAL:
                return await self._check_retrieval_health(start_time)
            else:
                raise ValueError(f"Unknown health level: {level}")
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"Check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    async def _check_container_health(self, start_time: float) -> ReadinessResult:
        """Check container health via HTTP endpoint"""
        try:
            async with self.session.get(f"{self.searxng_url}/healthz") as response:
                latency_ms = (time.time() - start_time) * 1000
                
                if response.status == 200:
                    return ReadinessResult(
                        status=ServiceStatus.HEALTHY,
                        message="Container is healthy",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
                else:
                    return ReadinessResult(
                        status=ServiceStatus.UNHEALTHY,
                        message=f"Container returned status {response.status}",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
        
        except asyncio.TimeoutError:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message="Container health check timed out",
                latency_ms=latency_ms,
                details={"error": "timeout"}
            )
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"Container health check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    async def _check_http_health(self, start_time: float) -> ReadinessResult:
        """Check HTTP accessibility"""
        try:
            async with self.session.get(f"{self.searxng_url}/search", params={
                'q': 'health check',
                'format': 'html'
            }) as response:
                latency_ms = (time.time() - start_time) * 1000
                
                if response.status == 200:
                    return ReadinessResult(
                        status=ServiceStatus.HEALTHY,
                        message="HTTP endpoint is accessible",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
                else:
                    return ReadinessResult(
                        status=ServiceStatus.DEGRADED,
                        message=f"HTTP endpoint returned status {response.status}",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"HTTP accessibility check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    async def _check_json_api_health(self, start_time: float) -> ReadinessResult:
        """Check JSON API functionality"""
        try:
            async with self.session.get(f"{self.searxng_url}/search", params={
                'q': 'api test',
                'format': 'json'
            }) as response:
                latency_ms = (time.time() - start_time) * 1000
                
                if response.status == 200:
                    data = await response.json()
                    
                    if 'results' in data and len(data['results']) > 0:
                        return ReadinessResult(
                            status=ServiceStatus.HEALTHY,
                            message="JSON API is working",
                            latency_ms=latency_ms,
                            details={
                                "status_code": response.status,
                                "result_count": len(data['results']),
                                "engines": data.get('engines', [])
                            }
                        )
                    else:
                        return ReadinessResult(
                            status=ServiceStatus.DEGRADED,
                            message="JSON API accessible but no results",
                            latency_ms=latency_ms,
                            details={
                                "status_code": response.status,
                                "result_count": len(data.get('results', []))
                            }
                        )
                else:
                    return ReadinessResult(
                        status=ServiceStatus.UNHEALTHY,
                        message=f"JSON API returned status {response.status}",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"JSON API check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    async def _check_engine_registration(self, start_time: float) -> ReadinessResult:
        """Check engine registration status"""
        try:
            async with self.session.get(f"{self.searxng_url}/search", params={
                'q': 'test',
                'format': 'json'
            }) as response:
                latency_ms = (time.time() - start_time) * 1000
                
                if response.status == 200:
                    data = await response.json()
                    
                    engines = data.get('engines', [])
                    unresponsive = data.get('unresponsive_engines', [])
                    
                    if len(engines) > 0:
                        return ReadinessResult(
                            status=ServiceStatus.HEALTHY,
                            message=f"Engine registration working ({len(engines)} engines)",
                            latency_ms=latency_ms,
                            details={
                                "registered_engines": engines,
                                "unresponsive_engines": unresponsive,
                                "total_engines": len(engines) + len(unresponsive)
                            }
                        )
                    else:
                        return ReadinessResult(
                            status=ServiceStatus.UNHEALTHY,
                            message="No engines registered",
                            latency_ms=latency_ms,
                            details={
                                "registered_engines": engines,
                                "unresponsive_engines": unresponsive
                            }
                        )
                else:
                    return ReadinessResult(
                        status=ServiceStatus.UNHEALTHY,
                        message=f"Engine registration check failed with status {response.status}",
                        latency_ms=latency_ms,
                        details={"status_code": response.status}
                    )
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"Engine registration check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    async def _check_retrieval_health(self, start_time: float) -> ReadinessResult:
        """Check search retrieval functionality"""
        try:
            # Test with multiple queries to ensure reliable results
            test_queries = ["technology", "news", "science"]
            successful_queries = 0
            
            for query in test_queries:
                async with self.session.get(f"{self.searxng_url}/search", params={
                    'q': query,
                    'format': 'json'
                }) as response:
                    if response.status == 200:
                        data = await response.json()
                        if len(data.get('results', [])) > 0:
                            successful_queries += 1
            
            latency_ms = (time.time() - start_time) * 1000
            
            if successful_queries >= 2:  # At least 2 out of 3 queries successful
                return ReadinessResult(
                    status=ServiceStatus.HEALTHY,
                    message=f"Search retrieval working ({successful_queries}/{len(test_queries)} queries successful)",
                    latency_ms=latency_ms,
                    details={"successful_queries": successful_queries, "total_queries": len(test_queries)}
                )
            elif successful_queries > 0:
                return ReadinessResult(
                    status=ServiceStatus.DEGRADED,
                    message=f"Search retrieval partially working ({successful_queries}/{len(test_queries)} queries successful)",
                    latency_ms=latency_ms,
                    details={"successful_queries": successful_queries, "total_queries": len(test_queries)}
                )
            else:
                return ReadinessResult(
                    status=ServiceStatus.UNHEALTHY,
                    message="Search retrieval not working",
                    latency_ms=latency_ms,
                    details={"successful_queries": successful_queries, "total_queries": len(test_queries)}
                )
        
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return ReadinessResult(
                status=ServiceStatus.UNHEALTHY,
                message=f"Search retrieval check failed: {str(e)}",
                latency_ms=latency_ms,
                details={"error": str(e)}
            )
    
    def _calculate_overall_status(self, results: Dict[HealthLevel, ReadinessResult]) -> tuple:
        """Calculate overall status from individual results"""
        if not results:
            return ServiceStatus.UNKNOWN, "No health checks performed"
        
        # Count status types
        healthy_count = sum(1 for r in results.values() if r.status == ServiceStatus.HEALTHY)
        degraded_count = sum(1 for r in results.values() if r.status == ServiceStatus.DEGRADED)
        unhealthy_count = sum(1 for r in results.values() if r.status == ServiceStatus.UNHEALTHY)
        
        total_checks = len(results)
        
        # Determine overall status
        if unhealthy_count == 0:
            if healthy_count == total_checks:
                return ServiceStatus.HEALTHY, "All health checks passed"
            else:
                return ServiceStatus.DEGRADED, f"Degraded service ({healthy_count}/{total_checks} checks passed)"
        else:
            return ServiceStatus.UNHEALTHY, f"Unhealthy service ({unhealthy_count} failed checks)"
    
    def _calculate_readiness_score(self, assessment: ReadinessAssessment) -> float:
        """Calculate readiness score (0-100)"""
        if not assessment.results:
            return 0.0
        
        total_checks = len(assessment.results)
        healthy_checks = sum(1 for r in assessment.results.values() if r.status == ServiceStatus.HEALTHY)
        degraded_checks = sum(1 for r in assessment.results.values() if r.status == ServiceStatus.DEGRADED)
        
        # Calculate weighted score
        score = (healthy_checks * 100 + degraded_checks * 50) / total_checks
        return round(score, 2)
    
    def generate_status_report(self, assessment: ReadinessAssessment) -> str:
        """Generate human-readable status report"""
        report = []
        
        report.append(f"SearXNG Readiness Report")
        report.append(f"Generated: {assessment.last_check}")
        report.append(f"Overall Status: {assessment.overall_status.value}")
        report.append(f"Message: {assessment.overall_message}")
        report.append("")
        
        # Level details
        for level, result in assessment.results.items():
            report.append(f"{level.value.upper()}:")
            report.append(f"  Status: {result.status.value}")
            report.append(f"  Message: {result.message}")
            report.append(f"  Latency: {result.latency_ms:.2f}ms")
            
            if result.details:
                for key, value in result.details.items():
                    if isinstance(value, list):
                        report.append(f"  {key}: {len(value)} items")
                    else:
                        report.append(f"  {key}: {value}")
            
            report.append("")
        
        # Engine summary
        report.append("Engine Summary:")
        report.append(f"  Healthy Engines: {len(assessment.healthy_engines)}")
        report.append(f"  Unresponsive Engines: {len(assessment.unresponsive_engines)}")
        
        if assessment.healthy_engines:
            report.append("  Healthy: " + ", ".join(assessment.healthy_engines[:5]))
            if len(assessment.healthy_engines) > 5:
                report.append(f"    ... and {len(assessment.healthy_engines) - 5} more")
        
        if assessment.unresponsive_engines:
            report.append("  Unresponsive: " + ", ".join(assessment.unresponsive_engines[:5]))
            if len(assessment.unresponsive_engines) > 5:
                report.append(f"    ... and {len(assessment.unresponsive_engines) - 5} more")
        
        return "\n".join(report)