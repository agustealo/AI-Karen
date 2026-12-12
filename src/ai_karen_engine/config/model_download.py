"""Configuration for the durable model-download worker."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)


# Separate persistence domains; the installed-model ledger keeps its historical
# pathname so existing publication and recovery records remain reachable.
DEFAULT_DOWNLOAD_REGISTRY_NAME = "llm_registry.json"
LEGACY_PROVIDER_REGISTRY_PATH = Path("models/.runtime_registry/legacy_llm_registry.json")


def load_model_download_settings() -> dict[str, Any]:
    """Load canonical persisted model-download runtime settings.

    The current config manager owns mutable installation-wide settings. The
    legacy config_assets/settings.json path remains read-only compatibility
    input for older installations.
    """
    from ai_karen_engine.config.config_manager import read_config_snapshot

    configured = read_config_snapshot().get("model_download", {})
    if isinstance(configured, dict) and configured:
        return dict(configured)

    settings_path = Path("config_assets/settings.json")
    if not settings_path.exists():
        return {}
    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception as exc:  # pragma: no cover - best effort config recovery
        logger.warning("Failed to load model settings config: %s", exc)
        return {}
    plugins = raw.get("plugins") or {}
    return dict(plugins.get("model_orchestrator") or {})


def resolve_download_registry_path(
    settings: Mapping[str, Any], overrides: Mapping[str, Any] | None = None,
) -> Path:
    """Resolve the installation ledger using the control-plane precedence."""
    overrides = overrides or {}
    root = Path(str(
        overrides.get("models_root") or settings.get("models_root")
        or os.getenv("KAREN_MODELS_ROOT") or "models"
    ))
    return Path(str(
        overrides.get("registry_path") or settings.get("registry_path")
        or root / DEFAULT_DOWNLOAD_REGISTRY_NAME
    )).absolute()


def registry_paths_alias(first: Path, second: Path) -> bool:
    """Check lexical, symlink and existing hard-link aliases; propagate I/O errors."""
    if first.resolve() == second.resolve():
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        return False


def legacy_registry_write_paths(path: Path) -> tuple[Path, ...]:
    """Legacy persistence also touches its temporary and rollback paths."""
    return path, path.with_suffix(".tmp"), path.with_suffix(".backup")


def installation_registry_reserved_paths(settings: Mapping[str, Any]) -> tuple[Path, ...]:
    return (
        Path("models") / DEFAULT_DOWNLOAD_REGISTRY_NAME,
        Path("models/orchestrator_registry.json"),
        resolve_download_registry_path(settings),
    )


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return default if raw is None else int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return default if raw is None else float(raw)


@dataclass(frozen=True)
class ModelDownloadWorkerSettings:
    """Validated runtime settings for the durable worker.

    The control-plane policy remains the user-facing source for the global
    concurrency ceiling. ``global_concurrency_default`` is the safe fallback
    when no policy override is present.
    """

    enabled: bool = True
    global_concurrency_default: int = 2
    lease_seconds: int = 120
    heartbeat_seconds: int = 30
    poll_interval_seconds: float = 1.0
    max_attempts: int = 3
    retry_base_seconds: int = 5
    shutdown_grace_seconds: int = 30

    def validate(self) -> "ModelDownloadWorkerSettings":
        if self.global_concurrency_default < 1:
            raise ValueError("model download global concurrency must be at least 1")
        if self.lease_seconds < 2:
            raise ValueError("model download lease_seconds must be at least 2")
        if self.heartbeat_seconds < 1 or self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError("model download heartbeat must be positive and shorter than the lease")
        if self.poll_interval_seconds <= 0:
            raise ValueError("model download poll interval must be positive")
        if self.max_attempts < 1:
            raise ValueError("model download max_attempts must be at least 1")
        if self.retry_base_seconds < 0:
            raise ValueError("model download retry_base_seconds cannot be negative")
        if self.shutdown_grace_seconds < 0:
            raise ValueError("model download shutdown_grace_seconds cannot be negative")
        return self


def load_model_download_worker_settings() -> ModelDownloadWorkerSettings:
    return ModelDownloadWorkerSettings(
        enabled=_env_bool("KAREN_MODEL_DOWNLOAD_WORKER_ENABLED", True),
        global_concurrency_default=_env_int("KAREN_MODEL_DOWNLOAD_GLOBAL_CONCURRENCY", 2),
        lease_seconds=_env_int("KAREN_MODEL_DOWNLOAD_LEASE_SECONDS", 120),
        heartbeat_seconds=_env_int("KAREN_MODEL_DOWNLOAD_HEARTBEAT_SECONDS", 30),
        poll_interval_seconds=_env_float("KAREN_MODEL_DOWNLOAD_POLL_INTERVAL_SECONDS", 1.0),
        max_attempts=_env_int("KAREN_MODEL_DOWNLOAD_MAX_ATTEMPTS", 3),
        retry_base_seconds=_env_int("KAREN_MODEL_DOWNLOAD_RETRY_BASE_SECONDS", 5),
        shutdown_grace_seconds=_env_int("KAREN_MODEL_DOWNLOAD_SHUTDOWN_GRACE_SECONDS", 30),
    ).validate()


__all__ = [
    "ModelDownloadWorkerSettings", "load_model_download_worker_settings",
    "DEFAULT_DOWNLOAD_REGISTRY_NAME", "LEGACY_PROVIDER_REGISTRY_PATH",
    "load_model_download_settings", "resolve_download_registry_path",
    "registry_paths_alias", "legacy_registry_write_paths",
    "installation_registry_reserved_paths",
]
