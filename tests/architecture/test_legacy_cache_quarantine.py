"""Legacy cache quarantine does not deserialize or invent successful results."""
from __future__ import annotations

import ast
from pathlib import Path
from datetime import datetime
import pytest

from ai_karen_engine.services.database.cache.smart_cache_manager import (
    SmartCacheManager, CacheEntry, UsagePattern,
)

@pytest.mark.asyncio
async def test_legacy_persistence_is_disabled_without_touching_files(tmp_path):
    directory = tmp_path / "cache"
    directory.mkdir()
    legacy = directory / "smart_cache.pkl"
    patterns = directory / "usage_patterns.json"
    legacy.write_bytes(b"untrusted legacy payload")
    patterns.write_text("untrusted legacy patterns")
    manager = SmartCacheManager(cache_dir=str(directory))
    assert await manager.load_cache_from_disk() is False
    assert await manager.save_cache_to_disk() is False
    assert not manager.cache
    assert not manager.usage_patterns
    assert legacy.read_bytes() == b"untrusted legacy payload"
    assert patterns.read_text() == "untrusted legacy patterns"

@pytest.mark.asyncio
async def test_legacy_persistence_does_not_create_directory(tmp_path):
    directory = tmp_path / "absent"
    manager = SmartCacheManager(cache_dir=str(directory))
    assert await manager.load_cache_from_disk() is False
    assert await manager.save_cache_to_disk() is False
    assert not directory.exists()

@pytest.mark.asyncio
async def test_predicted_warming_never_fabricates_response(tmp_path):
    manager = SmartCacheManager(cache_dir=str(tmp_path))
    pattern = UsagePattern(
        query_pattern="private test", frequency=20,
        time_patterns=[datetime.now().strftime("%H:%M")],
        context_patterns=[], user_patterns=[], prediction_confidence=0.99,
    )
    assert await manager.warm_cache_based_on_patterns([pattern]) == 0
    assert not manager.cache
    assert manager.metrics.warming_success_rate == 0

@pytest.mark.asyncio
async def test_compression_does_not_replace_response_type(tmp_path):
    manager = SmartCacheManager(cache_dir=str(tmp_path))
    value = {"result": "x" * 20000}
    now = datetime.now()
    manager.cache["fixture"] = CacheEntry(
        key="fixture", content=value, timestamp=now, access_count=1,
        last_accessed=now, context_hash="context", query_hash="query",
        relevance_score=1.0, size_bytes=20000,
    )
    assert await manager._compress_large_entries() == 0
    assert manager.cache["fixture"].content is value

def test_legacy_smart_cache_has_no_pickle_import():
    path = Path(__file__).resolve().parents[2] / "src/ai_karen_engine/services/database/cache/smart_cache_manager.py"
    tree = ast.parse(path.read_text())
    assert not any(
        isinstance(node, ast.Import) and any(alias.name == "pickle" for alias in node.names)
        or isinstance(node, ast.ImportFrom) and node.module == "pickle"
        for node in ast.walk(tree)
    )
