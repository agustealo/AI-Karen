"""Retired legacy execution-cache integration.

Keep the historical import surface for explicit migration errors and truthful
diagnostics. This module must not construct another cache, wrap execution,
warm models, or intercept policy decisions. Actual execution belongs to the
canonical runtime; domain caches remain with their respective owners.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable, Optional


class LegacyCacheIntegrationDisabled(RuntimeError):
    """An attempt to activate a retired execution-cache interface."""

    def __init__(self) -> None:
        super().__init__(
            "legacy_execution_cache_retired: use the canonical runtime and domain cache owners"
        )


@dataclass
class CacheIntegrationConfig:
    """Historical settings shape; enabling any retired capability is rejected."""

    enable_flow_manager_caching: bool = False
    enable_decision_engine_caching: bool = False
    enable_small_language_model_caching: bool = False
    enable_response_caching: bool = False
    cache_ttl_seconds: float = 3600.0
    max_cache_size_mb: int = 100
    enable_distributed_cache: bool = False
    cache_warming_enabled: bool = False


@dataclass
class CacheIntegrationMetrics:
    """Historical metrics shape; this retired component records no executions."""

    total_requests: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_invalidations: int = 0
    cache_warmings: int = 0
    average_response_time_ms: float = 0.0
    cache_size_mb: float = 0.0
    hit_rate: float = 0.0


def _reject_enabled_config(config: Optional[CacheIntegrationConfig]) -> None:
    if config is not None and any((
        config.enable_flow_manager_caching,
        config.enable_decision_engine_caching,
        config.enable_small_language_model_caching,
        config.enable_response_caching,
        config.enable_distributed_cache,
        config.cache_warming_enabled,
    )):
        raise LegacyCacheIntegrationDisabled()


class IntegratedCacheSystem:
    """Inactive compatibility interface, not an execution or cache authority."""

    def __init__(self, config: Optional[CacheIntegrationConfig] = None) -> None:
        _reject_enabled_config(config)
        # Do not retain caller configuration or any execution/cache object.
        # In particular, never resolve SmartCacheManager here.
        self.config = CacheIntegrationConfig()

    def register_legacy_cache(self, name: str, cache_instance: Any) -> None:
        raise LegacyCacheIntegrationDisabled()

    def add_cache_hook(self, component: str, hook: Callable) -> None:
        raise LegacyCacheIntegrationDisabled()

    async def integrate_with_flow_manager(self, flow_manager: Any) -> Any:
        raise LegacyCacheIntegrationDisabled()

    async def integrate_with_decision_engine(self, decision_engine: Any) -> Any:
        raise LegacyCacheIntegrationDisabled()

    async def integrate_with_small_language_model_service(
        self, small_language_model_service: Any
    ) -> Any:
        raise LegacyCacheIntegrationDisabled()

    async def warm_cache_for_common_operations(self) -> None:
        raise LegacyCacheIntegrationDisabled()

    async def invalidate_related_cache(self, context: dict[str, Any]) -> None:
        raise LegacyCacheIntegrationDisabled()

    async def optimize_cache_performance(self) -> None:
        raise LegacyCacheIntegrationDisabled()

    def get_integration_metrics(self) -> dict[str, Any]:
        """Report effective disabled state, not requested settings or health proof."""
        return {
            "status": "retired",
            "enabled": False,
            "total_requests": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "hit_rate": 0.0,
            "cache_invalidations": 0,
            "cache_warmings": 0,
            "average_response_time_ms": 0.0,
            "integrated_components": [],
            "legacy_caches": [],
            "cache_hooks": {},
            "config": {
                "flow_manager_caching": False,
                "decision_engine_caching": False,
                "small_language_model_caching": False,
                "response_caching": False,
                "distributed_cache": False,
                "cache_warming_enabled": False,
                "cache_ttl_seconds": 0.0,
            },
        }


_integrated_cache_system: Optional[IntegratedCacheSystem] = None
_cache_lock = RLock()


def get_integrated_cache_system(
    config: Optional[CacheIntegrationConfig] = None,
) -> IntegratedCacheSystem:
    """Resolve the retired interface for diagnostics only."""
    _reject_enabled_config(config)
    global _integrated_cache_system
    with _cache_lock:
        if _integrated_cache_system is None:
            _integrated_cache_system = IntegratedCacheSystem()
        return _integrated_cache_system


async def initialize_integrated_cache_system(
    config: Optional[CacheIntegrationConfig] = None,
) -> IntegratedCacheSystem:
    """Reject legacy initialization even with all requested flags disabled."""
    raise LegacyCacheIntegrationDisabled()
