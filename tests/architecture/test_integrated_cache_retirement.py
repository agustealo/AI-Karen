"""Legacy integrated caching cannot intercept or warm canonical execution."""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import Mock

import pytest

from ai_karen_engine.services.database.cache import integrated_cache_system as legacy


@pytest.mark.parametrize("flag", [
    "enable_flow_manager_caching",
    "enable_decision_engine_caching",
    "enable_small_language_model_caching",
    "enable_response_caching",
    "enable_distributed_cache",
    "cache_warming_enabled",
])
def test_retired_configuration_cannot_reactivate_even_after_factory_resolution(flag):
    inactive = legacy.get_integrated_cache_system()
    assert inactive.get_integration_metrics()["status"] == "retired"
    config = legacy.CacheIntegrationConfig(**{flag: True})
    with pytest.raises(legacy.LegacyCacheIntegrationDisabled, match="legacy_execution_cache_retired"):
        legacy.IntegratedCacheSystem(config)
    with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
        legacy.get_integrated_cache_system(config)
    assert legacy.get_integrated_cache_system() is inactive


@pytest.mark.asyncio
async def test_retired_execution_methods_never_touch_supplied_component():
    system = legacy.IntegratedCacheSystem()
    component = Mock()
    # Mutating historical settings cannot restore an execution path.
    system.config.enable_flow_manager_caching = True
    system.config.enable_decision_engine_caching = True
    system.config.enable_small_language_model_caching = True
    system.config.cache_warming_enabled = True
    for method in (
        system.integrate_with_flow_manager,
        system.integrate_with_decision_engine,
        system.integrate_with_small_language_model_service,
    ):
        with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
            await method(component)
    for method in (system.warm_cache_for_common_operations, system.optimize_cache_performance):
        with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
            await method()
    with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
        await system.invalidate_related_cache({"tenant_id": "fixture"})
    with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
        system.register_legacy_cache("fixture", component)
    with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
        system.add_cache_hook("fixture", component)
    assert component.mock_calls == []
    metrics = system.get_integration_metrics()
    assert metrics["enabled"] is False
    assert metrics["status"] == "retired"
    assert metrics["total_requests"] == metrics["cache_hits"] == metrics["cache_warmings"] == 0
    assert metrics["integrated_components"] == []
    assert metrics["legacy_caches"] == []
    assert metrics["cache_hooks"] == {}
    assert not any(metrics["config"].values())


@pytest.mark.asyncio
async def test_retired_initialization_never_claims_success(monkeypatch):
    resolve = Mock(side_effect=AssertionError("Legacy initialization must not resolve a cache"))
    monkeypatch.setattr(legacy, "get_integrated_cache_system", resolve)
    for config in (None, legacy.CacheIntegrationConfig()):
        with pytest.raises(legacy.LegacyCacheIntegrationDisabled):
            await legacy.initialize_integrated_cache_system(config)
    resolve.assert_not_called()


def test_compatibility_module_no_longer_imports_smart_cache_or_runtime():
    tree = ast.parse(Path(legacy.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "dataclasses", "threading", "typing"}
