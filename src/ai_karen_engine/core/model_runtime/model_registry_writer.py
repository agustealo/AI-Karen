from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ai_karen_engine.config.config_asset_loaders import load_model_runtime_discovery_config

DEFAULT_DISCOVERY_CACHE_PATH = Path("models/.runtime_registry/local_models.generated.json")


def _cache_path(config: Mapping[str, Any]) -> Path:
    return Path((config.get("cache", {}) or {}).get("path", DEFAULT_DISCOVERY_CACHE_PATH))


def _write_json_atomically(path: Path, payload: Any) -> None:
    """Publish a complete cache snapshot, never a partially written JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as output:
            temporary = Path(output.name)
            json.dump(payload, output, indent=2, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _compatibility_path(registry_path: Optional[Path]) -> Path:
    if registry_path is not None:
        return Path(registry_path)
    override = os.getenv("KARI_MODEL_REGISTRY")
    if override:
        return Path(override)
    config = load_model_runtime_discovery_config()
    cache = config.get("cache", {}) or {}
    configured = cache.get("compatibility_path")
    return Path(configured) if configured else _cache_path(config).with_name("model_registry.json")


def write_model_registry_cache(
    models: Iterable[Mapping[str, Any]],
    discovery_config: Mapping[str, Any] | None = None,
) -> Path:
    config = discovery_config or {}
    cache_config = config.get("cache", {}) or {}
    cache_path = _cache_path(config)

    payload = {
        "schema_version": int(cache_config.get("schema_version", config.get("schema_version", 1))),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_roots": list(config.get("model_roots", []) or []),
        "models": list(models),
    }
    _write_json_atomically(cache_path, payload)
    return cache_path


def sync_model_registry_cache(
    registry_path: Optional[Path] = None,
    *,
    force_refresh: bool = True,
    emit_events: bool = True,
) -> Path:
    """Publish a legacy flat discovery projection; never an execution grant.

    Explicit path and KARI_MODEL_REGISTRY overrides retain precedence. Otherwise
    the discovery asset owns the generated compatibility-cache location.
    Preserve the flat-list schema for external compatibility consumers.
    Eager imports avoid a cycle with ModelDiscoveryService.
    """
    from ai_karen_engine.core.model_runtime.model_discovery_service import (
        get_model_discovery_service,
    )
    from ai_karen_engine.core.model_runtime.model_lifecycle_events import (
        ModelLifecycleEvent,
        emit_model_lifecycle_event,
    )

    path = _compatibility_path(registry_path)

    service = get_model_discovery_service()
    models = service.get_all_models(force_refresh=force_refresh)

    # Compatibility projection only; preserve the original flat schema.
    payload = [
        {
            "name": summary.name,
            "path": summary.path,
            "type": summary.model_format,
            "source": "local",
            "model_id": summary.model_id,
        }
        for summary in models
    ]
    _write_json_atomically(path, payload)

    if emit_events:
        for summary in models:
            try:
                emit_model_lifecycle_event(
                    ModelLifecycleEvent.MODEL_DISCOVERED,
                    model_id=summary.model_id,
                    provider=summary.model_format,
                    runtime_engine=summary.preferred_runtime,
                )
                emit_model_lifecycle_event(
                    ModelLifecycleEvent.MODEL_AVAILABLE,
                    model_id=summary.model_id,
                    provider=summary.model_format,
                    runtime_engine=summary.preferred_runtime,
                )
            except Exception:  # pragma: no cover - lifecycle emit must never break sync
                pass

    return path

