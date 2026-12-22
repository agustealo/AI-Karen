"""Pure canonical selection of the configured Ollama runtime endpoint.

Ollama's native /api/tags adapter lives in integrations, and the Core never
imports that concrete adapter. API projections reuse this selection policy.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from ai_karen_engine.core.expression.contracts import ExpressionResult
    from ai_karen_engine.core.model_runtime.provider_execution import StructuredTransportCompletion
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


def parse_ollama_revision_inventory(
    payload: object,
) -> tuple[OllamaModelRevisionObservation, ...]:
    """Fail closed on ambiguous native inventory; never infer a missing digest.

    This projection is deliberately stricter than legacy name discovery.
    Endpoint identity and executed model identity must be established separately.
    """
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



# Wire integers are bounded independently of Python's unbounded int type.
_MAX_REPORTED_BYTES = (1 << 63) - 1
_MAX_REPORTED_CONTEXT = (1 << 31) - 1


def _reported_int(value: object, *, minimum: int, maximum: int) -> int | None:
    return value if type(value) is int and minimum <= value <= maximum else None


@dataclass(frozen=True)
class OllamaRunningModelObservation:
    """Native inventory observation, not device execution or capacity proof."""

    model_id: str
    manifest_sha256: str | None
    reported_size_bytes: int | None
    reported_vram_bytes: int | None
    reported_context_length: int | None

    @property
    def reported_memory_placement(self) -> str:
        size, vram = self.reported_size_bytes, self.reported_vram_bytes
        if size is None or vram is None or vram > size:
            return "unknown"
        if vram == 0:
            return "no_reported_vram"
        if vram == size:
            return "all_reported_bytes_in_vram"
        return "partial_reported_bytes_in_vram"


def parse_ollama_running_inventory(
    payload: object,
) -> tuple[OllamaRunningModelObservation, ...]:
    """Reuse strict revision identity; optional hardware fields never imply facts.

    Missing, invalid or conflicting optional observations are unknown. A
    duplicate model identity with contradictory revision data still fails
    the existing revision parser rather than concealing ambiguity.
    """
    revisions = parse_ollama_revision_inventory(payload)
    # Narrow the wire envelope for typed consumers. The shared revision
    # parser has already validated every model identity and record shape.
    if not isinstance(payload, Mapping) or not isinstance(payload.get("models"), list):
        raise ValueError("invalid Ollama revision inventory")
    by_name = {row.model_id: row for row in revisions}
    observed: dict[str, OllamaRunningModelObservation] = {}
    for item in payload["models"]:
        name = item.get("name")
        if name is None:
            name = item["model"]
        size = _reported_int(item.get("size"), minimum=1, maximum=_MAX_REPORTED_BYTES)
        vram = _reported_int(item.get("size_vram"), minimum=0, maximum=_MAX_REPORTED_BYTES)
        if size is not None and vram is not None and vram > size:
            # Contradictory allocation must not be interpreted as GPU placement.
            vram = None
        row = OllamaRunningModelObservation(
            model_id=name, manifest_sha256=by_name[name].manifest_sha256,
            reported_size_bytes=size, reported_vram_bytes=vram,
            reported_context_length=_reported_int(
                item.get("context_length"), minimum=1, maximum=_MAX_REPORTED_CONTEXT,
            ),
        )
        prior = observed.get(name)
        if prior is not None:
            # Identical duplicates are harmless; disagreement remains unknown
            # even if a later duplicate repeats one of the original values.
            row = OllamaRunningModelObservation(
                name, row.manifest_sha256,
                size if size == prior.reported_size_bytes else None,
                vram if vram == prior.reported_vram_bytes else None,
                row.reported_context_length
                if row.reported_context_length == prior.reported_context_length else None,
            )
        observed[name] = row
    return tuple(observed.values())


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
    running_models: tuple[OllamaRunningModelObservation, ...] | None = None
    # An observation started before dispatch but completed during it does not
    # bracket the request. Only the registry records the read completion.
    read_completed_monotonic: float | None = field(default=None, repr=False)

    def running_model_diagnostics(
        self, registry: ProviderRegistryService, *, model_id: str,
    ) -> dict[str, Any]:
        """Bound scalar inventory evidence; never certify execution placement."""
        scope = "native_inventory_boundary_not_effective_request_context"
        if (
            self.fence.source != "running" or self.running_models is None
            or not isinstance(model_id, str) or not model_id
            or not self.is_current(registry)
        ):
            return {"status": "unavailable", "scope": scope}
        model = next((row for row in self.running_models if row.model_id == model_id), None)
        return {
            "status": "observed", "scope": scope,
            "model_listed": model is not None,
            "reported_size_bytes": model.reported_size_bytes if model else None,
            "reported_vram_bytes": model.reported_vram_bytes if model else None,
            "reported_context_length": model.reported_context_length if model else None,
            "reported_memory_placement": model.reported_memory_placement if model else "unknown",
            "execution_device_proven": False,
            "effective_request_context_proven": False,
        }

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


class OllamaRevisionEvidenceError(ValueError):
    """A bounded diagnostic observation could not be corroborated."""


@dataclass(frozen=True, slots=True)
class OllamaRevisionCorroboration:
    """Matching inventory observations, NOT an executed-revision attestation.

    Never substitute observed_manifest_sha256 for a qualified model digest.
    Even matching before/after/loaded reports cannot rule out a tag swap
    between reads, or show which weights served this exact request.
    """

    provider_id: str
    model_id: str
    observed_manifest_sha256: str
    executed_model_revision_proven: Literal[False] = field(default=False, init=False)


def _require_inventory_manifest(inventory: BoundOllamaRevisionInventory, model: str) -> str:
    matches = [row.manifest_sha256 for row in inventory.observations if row.model_id == model]
    if len(matches) != 1 or not (
        type(matches[0]) is str and re.fullmatch(r"[0-9a-f]{64}", matches[0])
    ):
        raise OllamaRevisionEvidenceError("revision_inventory_unverified")
    return matches[0]


def _ordered_times(*values: float | None) -> bool:
    return all(type(value) in (int, float) and math.isfinite(value) for value in values) and all(
        left <= right for left, right in zip(values, values[1:])
    )


def require_matching_installed_revision(
    registry: ProviderRegistryService,
    before: BoundOllamaRevisionInventory,
    after: BoundOllamaRevisionInventory,
    *, endpoint: ProviderEndpoint, model: str,
) -> str:
    """Compare authentic fresh inventory reads, not execution identity."""
    if not (
        type(before) is BoundOllamaRevisionInventory
        and type(after) is BoundOllamaRevisionInventory
        and before is not after
        and before.fence.source == after.fence.source == "installed"
        and before.fence.endpoint == after.fence.endpoint == endpoint
        and before.fence.registration is after.fence.registration
        and before.fence.wire_base_url == after.fence.wire_base_url
        and before.fence.inventory_url == after.fence.inventory_url
        and _ordered_times(
            before.observed_monotonic, before.read_completed_monotonic,
            after.observed_monotonic, after.read_completed_monotonic,
        )
        and registry.verifies_revision_inventory_observation(before)
        and registry.verifies_revision_inventory_observation(after)
    ):
        raise OllamaRevisionEvidenceError("revision_inventory_unverified")
    digest = _require_inventory_manifest(before, model)
    if digest != _require_inventory_manifest(after, model):
        raise OllamaRevisionEvidenceError("revision_inventory_unverified")
    return digest


def corroborate_consumed_ollama_revision(
    registry: ProviderRegistryService,
    before: BoundOllamaRevisionInventory,
    after: BoundOllamaRevisionInventory,
    running: BoundOllamaRevisionInventory,
    *, endpoint: ProviderEndpoint, model: str,
    completion: StructuredTransportCompletion, result: ExpressionResult,
) -> OllamaRevisionCorroboration:
    """Bind three real inventory reads to the original consumed wire receipt.

    No transport, quota reservation, model selection, or positive qualification
    is performed here. This is process-local, bounded diagnostic evidence.
    """
    from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
    from ai_karen_engine.core.model_runtime.provider_execution import StructuredTransportCompletion

    manifest = require_matching_installed_revision(
        registry, before, after, endpoint=endpoint, model=model,
    )
    if not (
        type(completion) is StructuredTransportCompletion
        and type(completion.admission) is GovernedToolModelAdmission
        and completion.admission.verifies_consumed_structured_completion(completion, result)
        and completion.endpoint == endpoint
        and completion.result.provider_id == endpoint.provider_id
        and completion.result.model == model
        and completion.result.finish_reason == "stop"
        and type(running) is BoundOllamaRevisionInventory
        and running.fence.source == "running"
        and running.fence.endpoint == endpoint
        and before.fence.registration is completion.wire_registration is running.fence.registration
        and before.fence.wire_base_url == completion.wire_base_url == running.fence.wire_base_url
        and _ordered_times(
            before.read_completed_monotonic, completion.wire_started_monotonic,
            completion.wire_completed_monotonic, after.observed_monotonic,
            after.read_completed_monotonic, running.observed_monotonic,
            running.read_completed_monotonic,
        )
        and registry.verifies_revision_inventory_observation(running)
        and _require_inventory_manifest(running, model) == manifest
        # A registration replacement or expiration during the checks must not
        # publish an apparently corroborated diagnostic.
        and registry.verifies_revision_inventory_observation(before)
        and registry.verifies_revision_inventory_observation(after)
    ):
        raise OllamaRevisionEvidenceError("revision_inventory_unverified")
    return OllamaRevisionCorroboration(endpoint.provider_id, model, manifest)
