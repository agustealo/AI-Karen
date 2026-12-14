"""Regression proofs for the existing process-local performance config owner."""
from __future__ import annotations

import asyncio

import pytest

from ai_karen_engine.config.performance_config import (
    PerformanceConfig,
    PerformanceConfigManager,
)


@pytest.fixture
def manager(tmp_path):
    instance = PerformanceConfigManager(str(tmp_path / "performance.yml"))
    instance.config = PerformanceConfig()
    instance._config_cache = instance.config.to_dict()
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    [
        {"cpu_threshold": 0},
        {"cpu_threshold": 101},
        {"memory_threshold": "85"},
        {"response_time_threshold": float("nan")},
        {"response_time_threshold": float("inf")},
        {"max_startup_time": float("-inf")},
        {"max_startup_time": 10**400},
        {"max_worker_threads": True},
        {"task_queue_size": 1.5},
        {"enable_gpu_offloading": 1},
        {"enable_performance_alerts": "false"},
        {"gpu_memory_limit_mb": False},
        {"gpu_memory_limit_mb": 0},
        {"gpu_memory_limit_mb": "2048"},
        {"cache_size_mb": -1},
        {"max_restart_attempts": -1},
        {"deployment_mode": "unknown"},
        {"performance_log_file": []},
        {"nonexistent_setting": True},
        {"validate": False},
        {"__dict__": {}},
        {"__class__": PerformanceConfig},
    ],
)
async def test_invalid_mixed_update_leaves_current_snapshot_and_projection_unchanged(
    manager, invalid
):
    original = manager.config
    original_values = original.to_dict()
    original_cache = manager._config_cache
    updates = {"enable_lazy_loading": False, **invalid}

    assert await manager.update_config(updates) is False
    assert manager.get_config() is original
    assert original.to_dict() == original_values
    assert manager._config_cache is original_cache
    assert original_cache == original_values


@pytest.mark.asyncio
@pytest.mark.parametrize("updates", [{}, None, [], "enable_lazy_loading"])
async def test_invalid_update_container_is_rejected(manager, updates):
    original = manager.config
    assert await manager.update_config(updates) is False
    assert manager.config is original
    assert manager._config_cache == original.to_dict()


@pytest.mark.asyncio
async def test_valid_candidate_replaces_snapshot_without_mutating_previous_reader(manager):
    original = manager.config
    previous_values = original.to_dict()

    assert await manager.update_config({
        "cpu_threshold": 65,
        "gpu_memory_limit_mb": 2048,
        "enable_gpu_offloading": False,
        "max_restart_attempts": 0,
    }) is True
    current = manager.get_config()
    assert current is not original
    assert original.to_dict() == previous_values
    assert current.cpu_threshold == 65
    assert current.gpu_memory_limit_mb == 2048
    assert current.enable_gpu_offloading is False
    assert current.max_restart_attempts == 0
    assert manager._config_cache == current.to_dict()

    assert await manager.update_config({"gpu_memory_limit_mb": None}) is True
    assert manager.get_config().gpu_memory_limit_mb is None
    assert current.gpu_memory_limit_mb == 2048


@pytest.mark.asyncio
async def test_unloaded_manager_rejects_update_without_implicitly_loading(tmp_path):
    manager = PerformanceConfigManager(str(tmp_path / "performance.yml"))
    assert await manager.update_config({"cpu_threshold": 65}) is False
    assert manager.get_config() is None
    assert manager._config_cache == {}
    assert not (tmp_path / "performance.yml").exists()


@pytest.mark.asyncio
async def test_same_event_loop_updates_do_not_lose_other_valid_fields(manager):
    results = await asyncio.gather(
        manager.update_config({"cpu_threshold": 65}),
        manager.update_config({"max_worker_threads": 6}),
        manager.update_config({"memory_threshold": 101}),
    )
    assert results == [True, True, False]
    current = manager.get_config()
    assert current.cpu_threshold == 65
    assert current.max_worker_threads == 6
    assert current.memory_threshold == 85.0
    assert manager._config_cache == current.to_dict()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enable_lazy_loading": "false"},
        {"cpu_threshold": None},
        {"gpu_memory_limit_mb": True},
        {"deployment_mode": "invalid"},
    ],
)
def test_direct_configuration_validation_returns_false_for_invalid_data(kwargs):
    assert PerformanceConfig(**kwargs).validate() is False
