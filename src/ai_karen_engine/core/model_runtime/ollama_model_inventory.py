"""Pure canonical selection of the configured Ollama runtime endpoint.

Ollama's native /api/tags adapter lives in integrations, and the Core never
imports that concrete adapter. API projections reuse this selection policy.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService


# Structural ceilings for revision evidence, independent of HTTP byte limits.
MAX_REVISION_INVENTORY_RECORDS = 4096
MAX_REVISION_MODEL_ID_LENGTH = 512


@dataclass(frozen=True)
class OllamaModelRevisionObservation:
    """Provider-reported manifest digest, not execution or qualification proof."""

    model_id: str
    manifest_sha256: str | None


def is_ollama_cloud_model_id(model_id: object) -> bool:
    """Return True when an Ollama model tag designates a remote-proxied :cloud model."""
    return isinstance(model_id, str) and model_id.strip().lower().endswith(":cloud")


def is_ollama_remote_proxied_model(item: Mapping[str, Any]) -> bool:
    """Return True when an Ollama /api/tags record delegates inference to a remote host."""
    remote_host = item.get("remote_host")
    if isinstance(remote_host, str) and bool(remote_host.strip()):
        return True
    return is_ollama_cloud_model_id(item.get("name")) or is_ollama_cloud_model_id(
        item.get("model")
    )


def parse_ollama_revision_inventory(
    payload: object,
    *,
    exclude_remote_proxied: bool | None = None,
) -> tuple[OllamaModelRevisionObservation, ...]:
    """Fail closed on ambiguous native inventory; never infer a missing digest.

    This projection is deliberately stricter than legacy name discovery.
    Endpoint identity and executed model identity must be established separately.
    """
    from ai_karen_engine.config.runtime import local_only_mode_enabled

    if exclude_remote_proxied is None:
        exclude_remote_proxied = local_only_mode_enabled()
    if not isinstance(payload, Mapping) or payload.get("error") is not None:
        raise ValueError("invalid Ollama revision inventory")
    models = payload.get("models")
    if not isinstance(models, list) or len(models) > MAX_REVISION_INVENTORY_RECORDS:
        raise ValueError("invalid Ollama revision inventory")
    observed: dict[str, str | None] = {}
    for item in models:
        if not isinstance(item, Mapping):
            raise ValueError("invalid Ollama revision record")
        name = item.get("name")
        model = item.get("model")
        if name is None:
            name = model
        if (
            not isinstance(name, str)
            or not name
            or len(name) > MAX_REVISION_MODEL_ID_LENGTH
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in name)
            or (model is not None and model != name)
        ):
            raise ValueError("invalid Ollama revision model identity")
        if exclude_remote_proxied and is_ollama_remote_proxied_model(item):
            continue
        raw = item.get("digest")
        digest = None
        if isinstance(raw, str) and re.fullmatch(
            r"(?:sha256:)?[0-9a-fA-F]{64}", raw
        ):
            digest = raw.removeprefix("sha256:").lower()
        if name in observed and observed[name] != digest:
            raise ValueError("conflicting Ollama revision records")
        observed[name] = digest
    return tuple(
        OllamaModelRevisionObservation(name, digest)
        for name, digest in observed.items()
    )



def normalize_ollama_native_base_url(base_url: str) -> str:
    """Resolve the configured root or compatibility API to the native API."""
    normalized = base_url.strip().rstrip("/")
    if not normalized:
        return ""
    if normalized.endswith("/v1"):
        normalized = normalized[:-3]
    if not normalized.endswith("/api"):
        normalized = f"{normalized}/api"
    return normalized


def _get_field(option: Any, key: str) -> Any:
    if isinstance(option, Mapping):
        return option.get(key)
    return getattr(option, key, None)


def resolve_ollama_inventory_endpoint(
    *,
    saved_base_url: str | None,
    configured_base_url: str | None,
    runtime_source: str | None,
    runtime_options: Sequence[Any] = (),
) -> str | None:
    """Resolve the current configured endpoint, never a UI-constructed host.

    A saved endpoint takes precedence; otherwise use the selected, available
    runtime option before falling back to the provider registry endpoint.
    """
    if saved_base_url and saved_base_url.strip():
        return saved_base_url.strip()
    source = runtime_source or "host"
    option = next(
        (item for item in runtime_options if _get_field(item, "source") == source),
        None,
    )
    if option is not None:
        url = _get_field(option, "base_url")
        return (
            url.strip()
            if _get_field(option, "available") is True
            and isinstance(url, str) and url.strip()
            else None
        )
    # Do not silently switch from an unavailable selected runtime to
    # another Ollama installation with a different model inventory.
    if runtime_options:
        return None
    return configured_base_url


@dataclass(frozen=True)
class OllamaRevisionInventoryFence:
    """Process-local registration snapshot, not authorization or durable proof."""

    endpoint: ProviderEndpoint = field(repr=False)
    wire_base_url: str = field(repr=False)
    inventory_url: str = field(repr=False)
    registration: object = field(repr=False)
    source: Literal["installed", "running"] = "installed"


def capture_ollama_revision_inventory_fence(
    registry: ProviderRegistryService,
    endpoint: ProviderEndpoint,
    *,
    source: Literal["installed", "running"] = "installed",
) -> OllamaRevisionInventoryFence | None:
    """Capture identity only; the authorized caller owns network admission."""
    from ai_karen_engine.core.model_runtime.provider_execution import (
        ProviderExecutionError,
        _require_safe_provider_destination,
        _resolve_base_url,
        _resolved_destination_requires_external_permission,
    )
    from ai_karen_engine.core.model_runtime.runtime_engine import (
        EndpointProtocol,
        RuntimeEngine,
    )

    if (
        source not in ("installed", "running")
        or endpoint.runtime_engine is not RuntimeEngine.OLLAMA
        or endpoint.protocol is not EndpointProtocol.OPENAI_COMPATIBLE
        or endpoint.tenant_scoped is not False
        or endpoint.api_key_env
    ):
        return None
    wire_url = _resolve_base_url(endpoint)
    if (
        not wire_url or not wire_url.endswith("/v1")
        or _resolved_destination_requires_external_permission(endpoint, wire_url)
    ):
        return None
    inventory_url = normalize_ollama_native_base_url(wire_url) + (
        "/tags" if source == "installed" else "/ps"
    )
    try:
        _require_safe_provider_destination(wire_url)
        _require_safe_provider_destination(inventory_url)
    except ProviderExecutionError:
        return None
    registration = registry.capture_endpoint_health_registration(
        endpoint, wire_base_url=wire_url,
    )
    if registration is None:
        return None
    return OllamaRevisionInventoryFence(
        endpoint, wire_url, inventory_url, registration, source,
    )


def ollama_revision_inventory_fence_is_current(
    registry: ProviderRegistryService,
    fence: OllamaRevisionInventoryFence,
) -> bool:
    """Recheck at completion and every later use; never publish health."""
    current = capture_ollama_revision_inventory_fence(
        registry, fence.endpoint, source=fence.source,
    )
    return (
        current is not None
        and current.registration is fence.registration
        and current.wire_base_url == fence.wire_base_url
        and current.inventory_url == fence.inventory_url
    )


@dataclass(frozen=True)
class BoundOllamaRevisionInventory:
    """Request-local observations with their original registration provenance.

    Never serialize this as durable evidence or use it to grant execution.
    """

    fence: OllamaRevisionInventoryFence = field(repr=False)
    observations: tuple[OllamaModelRevisionObservation, ...]

    # Monotonic process-local age; never persist or compare across restarts.
    observed_monotonic: float = field(default_factory=time.monotonic, repr=False)

    def is_current(
        self, registry: ProviderRegistryService, *, max_age_seconds: float = 30.0,
    ) -> bool:
        """Check bounded freshness and original registration, not model execution."""
        if type(max_age_seconds) not in (int, float) or not 0 < max_age_seconds <= 30.0:
            return False
        observed = self.observed_monotonic
        if type(observed) not in (int, float):
            return False
        started = time.monotonic()
        if not started - max_age_seconds <= observed <= started:
            return False
        if not ollama_revision_inventory_fence_is_current(registry, self.fence):
            return False
        # Registration checks can take time. Reject expiry or a regressing
        # clock before returning an affirmative freshness observation.
        completed = time.monotonic()
        return started <= completed and completed - max_age_seconds <= observed <= completed
