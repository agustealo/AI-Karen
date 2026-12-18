from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal

if TYPE_CHECKING:
    from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission

from .errors import ExecutionDeadlineExceeded, PrivateEvidenceAuthorizationError

@dataclass(slots=True)
class ExpressionTask:
    task_id: str
    kind: str
    messages: list[dict[str, Any]]
    response_mode: str
    required_capabilities: list[str]
    forbidden_capabilities: list[str]
    preferred_provider: str | None = None
    preferred_model: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    timeout_ms: int = 30000
    correlation_id: str | None = None
    request_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # In-process model text delivery only. Never store a callable in metadata,
    # serialize it, or accept it from an HTTP/client-supplied request.
    token_sink: Callable[[str], Awaitable[None]] | None = field(
        default=None, repr=False, compare=False,
    )
    # Trusted in-process budget guard for every additional actual engine
    # invocation after the Runtime has already charged the initial model call.
    # Never persist, serialize, or populate this from an HTTP client request.
    reserve_additional_model_call: Callable[[], Awaitable[bool]] | None = field(
        default=None, repr=False, compare=False,
    )
    # RuntimePolicy-bound external provider approval is never serialized or
    # accepted from request metadata. Missing approval is denied when the
    # installation requires privileged external execution.
    authorize_external_engine_attempt: Callable[[], Awaitable[bool]] | None = field(
        default=None, repr=False, compare=False,
    )
    # Tracked by the canonical gateway to prohibit switching models after a
    # partial response has already been made visible to the consumer.
    stream_started: bool = field(default=False, repr=False, compare=False)
    # Host-only restriction for private evidence; never derived from client metadata.
    local_only: bool = False
    # Host-only live authorization; never populated from request metadata.
    authorize_private_evidence_attempt: Callable[[], Awaitable[bool]] | None = field(
        default=None, repr=False, compare=False,
    )

    # Trusted runtime meter callback, never supplied by client metadata.
    remaining_execution_ms: Callable[[], Awaitable[float]] | None = field(
        default=None, repr=False, compare=False,
    )

    # Workflow synthesis carries the original in-process grant. The canonical
    # endpoint adapter reserves actual transport attempts, not engine guesses.
    execution_admission: GovernedToolModelAdmission | None = field(
        default=None, repr=False, compare=False,
    )

    # Runtime/CORTEX capabilities above describe authorized work, not
    # endpoint features. Only explicitly typed provider requirements are
    # consumed by endpoint selection; they never grant runtime permissions.
    required_provider_capabilities: list[str] = field(default_factory=list)
    forbidden_provider_capabilities: list[str] = field(default_factory=list)

    # Host-owned structured response contract, never from client metadata.
    response_schema: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    async def require_remaining_execution_ms(self) -> float:
        """Read the original execution deadline without renewing its budget."""
        if self.remaining_execution_ms is None:
            raise ExecutionDeadlineExceeded("execution_deadline_authority_unavailable")
        try:
            remaining = await self.remaining_execution_ms()
            if (
                type(remaining) not in (int, float)
                or not math.isfinite(remaining)
                or remaining <= 0
            ):
                raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")
        except ExecutionDeadlineExceeded:
            raise
        except Exception:
            raise ExecutionDeadlineExceeded("execution_deadline_authority_unavailable") from None
        return float(remaining)

    async def require_private_evidence_authorization(self) -> None:
        if not self.local_only:
            return
        try:
            authorized = (
                await self.authorize_private_evidence_attempt()
                if self.authorize_private_evidence_attempt is not None else False
            )
        except Exception:
            raise PrivateEvidenceAuthorizationError("attachment_session_denied") from None
        if authorized is not True:
            raise PrivateEvidenceAuthorizationError("attachment_session_denied")

@dataclass(slots=True)
class ExpressionResult:
    task_id: str
    text: str
    provider: str | None
    model: str | None
    engine_id: str
    engine_mode: str
    runtime_engine: str | None
    response_source: str
    attempts: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    latency_ms: float
    degraded: bool = False
    degradation_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

@dataclass(slots=True)
class EngineHealth:
    engine_id: str
    status: Literal['healthy','degraded','unavailable','disabled']
    capabilities: list[str]
    models: list[str]
    latency_ms: float | None = None
    reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


MAX_EXPRESSION_VERSION = 2**53 - 1  # Exact JSON integer in Python and browser clients.


# Expressions declare applications of intelligence, not identities or executors.
# Ownership and visibility must be resolved by the authenticated catalog.
# An identifier is not proof of ownership or authorization.
@dataclass(frozen=True, slots=True)
class ExpressionDefinition:
    expression_id: str
    version: int
    name: str
    purpose: str
    required_capabilities: tuple[str, ...] = ()
    optional_capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        import re

        if not isinstance(self.expression_id, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,95}", self.expression_id
        ):
            raise ValueError("Invalid Expression identifier")
        if type(self.version) is not int or not 1 <= self.version <= MAX_EXPRESSION_VERSION:
            raise ValueError("Invalid Expression version")
        for value, limit in ((self.name, 100), (self.purpose, 1000)):
            if (
                not isinstance(value, str) or not value.strip() or len(value) > limit
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise ValueError("Invalid Expression descriptive field")
        for group in (self.required_capabilities, self.optional_capabilities):
            if not isinstance(group, tuple) or len(group) > 32:
                raise ValueError("Invalid Expression capability references")
            for capability in group:
                if not isinstance(capability, str) or not re.fullmatch(
                    r"[a-z][a-z0-9_.-]{0,127}", capability
                ):
                    raise ValueError("Invalid Expression capability reference")
            if len(set(group)) != len(group):
                raise ValueError("Duplicate Expression capability reference")
        if set(self.required_capabilities) & set(self.optional_capabilities):
            raise ValueError("Required and optional capabilities must be disjoint")

    def validate_capability_references(self, registry: Any) -> None:
        """Validate against the existing registry; registration is not readiness."""
        registered = set(registry.ids())
        if not set(self.required_capabilities + self.optional_capabilities) <= registered:
            raise ValueError("Expression references an unregistered capability")


# Preferences are routing hints, never execution grants.
# Conversation uses existing model selection, not a second preference.
ExpressionPreferenceMode = Literal["inherit", "disabled", "automatic", "custom"]


@dataclass(frozen=True, slots=True)
class ExpressionPreference:
    mode: ExpressionPreferenceMode = "inherit"
    provider: str | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in ("inherit", "disabled", "automatic", "custom"):
            raise ValueError("Invalid Expression preference mode")
        if self.mode != "custom":
            if self.provider is not None or self.model is not None:
                raise ValueError("Only custom preferences may specify a model pair")
            return
        for value, limit in ((self.provider, 100), (self.model, 250)):
            if (
                not isinstance(value, str) or not value.strip()
                or value != value.strip() or len(value) > limit
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise ValueError("Custom preference requires a valid provider/model pair")
        if self.model.casefold() == "auto":
            raise ValueError("Automatic is a preference mode, not a concrete model")


def resolve_expression_preference(
    personal: ExpressionPreference | None,
    workspace: ExpressionPreference | None,
) -> ExpressionPreference:
    """Resolve preference only; runtime eligibility and authorization are separate.

    Workspace disabled is a conservative ceiling. An absent or inherited
    preference never activates a specialized experience by itself.
    """
    if workspace is not None and workspace.mode == "disabled":
        return workspace
    if personal is not None and personal.mode != "inherit":
        return personal
    if workspace is not None and workspace.mode != "inherit":
        return workspace
    return ExpressionPreference(mode="disabled")
