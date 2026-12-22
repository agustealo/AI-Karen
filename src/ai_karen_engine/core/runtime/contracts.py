from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, fields
from enum import Enum
from types import MappingProxyType
from typing import Any, Dict, List, Optional


@dataclass(frozen=True, slots=True)
class RecurringBriefingRequest:
    """Inert interpretation of a requested recurring deliverable."""

    purpose: str
    frequency: str = "daily"


GENERATED_TEXT_ARTIFACT_CAPABILITY = "artifact.text.create"


class ExecutionTopology(str, Enum):
    """Canonical execution topology for a single request.

    DEGRADED is intentionally NOT a topology. It is execution state/metadata.
    """

    DIRECT = "direct"
    REASONING = "reasoning"
    WORKFLOW = "workflow"
    MULTI_AGENT = "multi_agent"


class ResponseSource(str, Enum):
    """Canonical provenance for every final result."""

    MODEL = "model"
    TOOL = "tool"
    PLUGIN = "plugin"
    AGENT = "agent"
    WORKFLOW = "workflow"
    CACHED = "cached"
    UNAVAILABLE = "unavailable"
    DEGRADED = "degraded"


@dataclass(slots=True)
class ExecutionBudget:
    """Resource boundaries enforced by RuntimeExecutor."""

    max_duration_ms: int = 30000
    max_model_calls: int = 10
    max_reasoning_steps: int = 5
    max_tool_calls: int = 10
    max_agent_turns: int = 5
    max_parallelism: int = 4
    max_input_tokens: int = 8192
    # Aggregate output capacity for the original execution, not the client
    # request's per-generation max_tokens limit.
    max_output_tokens: int = 4096
    max_memory_items: int = 20
    max_external_requests: int = 5

    def allows_budget(self, proposed: ExecutionBudget) -> bool:
        """Every proposed limit must be a nonnegative integer within this grant."""
        if type(self) is not ExecutionBudget or type(proposed) is not ExecutionBudget:
            return False
        for item in fields(ExecutionBudget):
            issued = getattr(self, item.name)
            requested = getattr(proposed, item.name)
            if type(issued) is not int or type(requested) is not int:
                return False
            if not 0 <= requested <= issued:
                return False
        return True


class ExecutionBudgetMeter:
    """Thread-safe-in-event-loop accounting for one authorized execution budget.

    A denied reservation never mutates an accepted usage counter. The first
    start fixes one monotonic deadline; subsequent calls cannot renew it.
    Every reservation also checks that deadline so callers cannot bypass it
    by neglecting to call check_duration() between long-running operations.
    """

    def __init__(self, budget: ExecutionBudget) -> None:
        self._budget = budget
        # The plan retains the original policy budget object for scope
        # identity, but that dataclass is mutable. Capture the original
        # numeric limits once so changing plan.budget after admission
        # cannot grant new model calls, retries, tool turns or time.
        self._authorized_limits = MappingProxyType(
            {
                item.name: getattr(budget, item.name)
                for item in fields(ExecutionBudget)
            }
        )
        self._model_calls = 0
        self._reasoning_steps = 0
        self._tool_calls = 0
        self._agent_turns = 0
        self._external_requests = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._reserved_output_tokens = 0
        self._start_ms: float | None = None
        self._exhausted = False
        self._lock = asyncio.Lock()

    def retains_initial_budget_limits(self) -> bool:
        """Reject a plan whose mutable budget differs from this meter's grant.

        The meter snapshots limits at construction. Initial authority binding
        must check the very same limits enforced by later reservations; object
        identity with a subsequently mutated budget is insufficient.
        """
        return all(
            type(original) is int
            and original >= 0
            and type(getattr(self._budget, name, None)) is int
            and getattr(self._budget, name) == original
            for name, original in self._authorized_limits.items()
        )

    def within_issued_model_quota(self, max_model_calls: int) -> bool:
        """Check the enforceable original limit, not a mutable plan value."""
        return (
            type(max_model_calls) is int
            and max_model_calls >= 0
            and self.retains_initial_budget_limits()
            and self._authorized_limits["max_model_calls"] <= max_model_calls
        )

    def start(self) -> None:
        """Start once; restarting cannot extend an authorized time budget."""
        if self._start_ms is None:
            self._start_ms = time.monotonic() * 1000.0

    def _within_deadline(self) -> bool:
        """Check one deadline while the caller holds the meter lock."""
        if self._exhausted:
            return False
        self.start()
        return self._remaining_started_duration_ms() > 0

    def _remaining_started_duration_ms(self) -> float:
        """Read the same original clock without starting or renewing it."""
        if self._start_ms is None:
            return 0.0
        elapsed_ms = time.monotonic() * 1000.0 - self._start_ms
        remaining = max(0.0, float(self._authorized_limits["max_duration_ms"]) - elapsed_ms)
        if remaining <= 0:
            self._exhausted = True
        return remaining

    async def check_duration(self) -> bool:
        async with self._lock:
            return self._within_deadline()

    async def remaining_duration_ms(self) -> float:
        """Return the original monotonic deadline's remaining milliseconds.

        Caller-specific retries, child graphs and SDK timeouts cannot renew
        this deadline. A zero result means an explicit denied execution.
        """
        async with self._lock:
            if self._exhausted:
                return 0.0
            self.start()
            return self._remaining_started_duration_ms()

    async def remaining_admitted_duration_ms(self) -> float:
        """Time left for already-reserved work, not permission to start work.

        A rejected sibling reservation must not invalidate an earlier
        accepted reservation. All new reservations still fail closed when
        the meter is exhausted. This read never starts or renews the clock.
        """
        async with self._lock:
            return self._remaining_started_duration_ms()

    async def _reserve(self, field: str, limit: int, amount: int = 1) -> bool:
        """Commit an authorized nonnegative reservation exactly once.

        A rejected or invalid operation must never alter usage, particularly
        when a provider or tool retries after a denial.
        """
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("budget reservation must be a nonnegative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("execution budget limit must be a nonnegative integer")
        async with self._lock:
            if not self._within_deadline():
                return False
            used = getattr(self, field)
            # Explicitly accounted output and conservative reservations
            # share one ceiling; a reservation is not observed usage.
            reserved = self._reserved_output_tokens if field == "_output_tokens" else 0
            if used + reserved + amount > limit:
                self._exhausted = True
                return False
            setattr(self, field, used + amount)
            return True

    async def reserve_model_execution(
        self, *, external: bool = False, output_token_limit: int | None = None,
    ) -> bool:
        """Atomically reserve one model call and any HTTP completion allowance.

        The requested completion limit is a conservative, nonrefundable
        capacity charge, not actual provider-reported token usage. Unknown,
        failed or cancelled attempts cannot refund it. Non-generation callers
        retain their existing call-only reservation contract.
        """
        if type(external) is not bool:
            raise ValueError("external model execution must be a boolean")
        if output_token_limit is not None and (
            type(output_token_limit) is not int or output_token_limit <= 0
        ):
            raise ValueError("model output token limit must be a positive integer")
        async with self._lock:
            if not self._within_deadline():
                return False
            limits = [("_model_calls", self._authorized_limits["max_model_calls"], 1)]
            if external:
                limits.append(("_external_requests", self._authorized_limits["max_external_requests"], 1))
            if output_token_limit is not None:
                output_ceiling = self._authorized_limits["max_output_tokens"]
                if type(output_ceiling) is not int or output_ceiling < 0:
                    raise ValueError("execution budget limit must be a nonnegative integer")
                limits.append((
                    "_reserved_output_tokens", output_ceiling - self._output_tokens,
                    output_token_limit,
                ))
            for field_name, limit, amount in limits:
                if type(limit) is not int or limit < 0:
                    raise ValueError("execution budget limit must be a nonnegative integer")
                if getattr(self, field_name) + amount > limit:
                    self._exhausted = True
                    return False
            for field_name, _, amount in limits:
                setattr(self, field_name, getattr(self, field_name) + amount)
            return True

    async def reserve_model_call(self) -> bool:
        return await self.reserve_model_execution()

    async def reserve_reasoning_step(self) -> bool:
        return await self._reserve("_reasoning_steps", self._authorized_limits["max_reasoning_steps"])

    async def reserve_tool_call(self) -> bool:
        return await self._reserve("_tool_calls", self._authorized_limits["max_tool_calls"])

    async def reserve_agent_turn(self) -> bool:
        return await self._reserve("_agent_turns", self._authorized_limits["max_agent_turns"])

    async def reserve_external_request(self) -> bool:
        return await self._reserve("_external_requests", self._authorized_limits["max_external_requests"])

    async def add_input_tokens(self, count: int) -> bool:
        return await self._reserve("_input_tokens", self._authorized_limits["max_input_tokens"], count)

    async def add_output_tokens(self, count: int) -> bool:
        return await self._reserve("_output_tokens", self._authorized_limits["max_output_tokens"], count)

    async def consume_model_call(self) -> bool:
        return await self.reserve_model_call()

    async def consume_reasoning_step(self) -> bool:
        return await self.reserve_reasoning_step()

    async def consume_tool_call(self) -> bool:
        return await self.reserve_tool_call()

    async def consume_agent_turn(self) -> bool:
        return await self.reserve_agent_turn()

    async def consume_external_request(self) -> bool:
        return await self.reserve_external_request()

    @property
    def budget(self) -> ExecutionBudget:
        """The exact immutable-by-contract budget shared with the runtime plan."""
        return self._budget

    @property
    def exhausted(self) -> bool:
        return self._exhausted

    @property
    def model_calls(self) -> int:
        return self._model_calls

    @property
    def reasoning_steps(self) -> int:
        return self._reasoning_steps

    @property
    def tool_calls(self) -> int:
        return self._tool_calls

    @property
    def agent_turns(self) -> int:
        return self._agent_turns

    @property
    def external_requests(self) -> int:
        return self._external_requests

    @property
    def input_tokens(self) -> int:
        return self._input_tokens

    @property
    def output_tokens(self) -> int:
        """Explicit output-token accounting, not reserved HTTP capacity."""
        return self._output_tokens

    @property
    def reserved_output_tokens(self) -> int:
        """Cumulative requested HTTP output capacity, not observed usage."""
        return self._reserved_output_tokens


@dataclass(slots=True)
class DecisionProvenance:
    """Provenance for any decision made in the control plane."""

    decision_id: str
    decision_type: str
    owner: str
    version: str
    inputs_used: List[str] = field(default_factory=list)
    signal_refs: List[str] = field(default_factory=list)
    rule_version: str = "v1"
    confidence: float = 0.0
    created_at: Optional[str] = None


@dataclass(slots=True)
class DegradationState:
    """Canonical degraded-mode state owned by RuntimeResilience."""

    degraded: bool = False
    reason_code: Optional[str] = None
    level: str = "none"
    original_requirement: Optional[str] = None
    actual_execution: Optional[str] = None
    capabilities_lost: List[str] = field(default_factory=list)
    fallback_level: int = 0


@dataclass(slots=True)
class ResponseProvenance:
    """Provenance attached to every final result."""

    response_source: ResponseSource = ResponseSource.UNAVAILABLE
    provider: Optional[str] = None
    model: Optional[str] = None
    engine: Optional[str] = None
    fallback_level: int = 0
    degradation_reason: Optional[str] = None
    correlation_id: Optional[str] = None
    decision_id: Optional[str] = None


@dataclass(slots=True)
class ExecutionContext:
    """Base scoped context for any executor."""

    request_id: str
    correlation_id: str
    user_id: str
    tenant_id: str = "default"
    session_id: Optional[str] = None
    conversation_id: Optional[str] = None
    policy_decision_id: Optional[str] = None
    allowed_capabilities: List[str] = field(default_factory=list)
    resource_scope: Dict[str, Any] = field(default_factory=dict)
    deadline: Optional[str] = None
    budget: Optional[ExecutionBudget] = None
    audit_context: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AuthorizedExecutionPlan:
    """Single runtime instruction after RuntimePolicy evaluation.

    Nothing below RuntimePolicy needs to re-decide authorization. The
    authorization subject is bound into the plan so executors can reject
    cross-user, cross-tenant, or cross-session replay without re-evaluating
    policy. The ``deep``/``standard`` handling below is a compatibility shim
    for the pre-typed ChatRuntime plan builder and must be removed when that
    caller forwards ``ExecutionDecision.reasoning_modes`` directly.
    """

    execution_id: str
    policy_decision_id: str
    authorized_user_id: str = ""
    authorized_tenant_id: str = ""
    authorized_session_id: Optional[str] = None
    topology: ExecutionTopology = ExecutionTopology.DIRECT
    allowed_capabilities: List[str] = field(default_factory=list)
    allowed_tools: List[str] = field(default_factory=list)
    allowed_plugins: List[str] = field(default_factory=list)
    allowed_agents: List[str] = field(default_factory=list)
    provider_constraints: Dict[str, Any] = field(default_factory=dict)
    memory_scope: str = "session"
    resource_scope: Dict[str, Any] = field(default_factory=dict)
    budget: ExecutionBudget = field(default_factory=ExecutionBudget)
    approval_requirements: List[str] = field(default_factory=list)
    reasoning_modes: List[str] = field(default_factory=list)
    workflow_id: Optional[str] = None
    agent_topology: Optional[str] = None
    degraded_allowed: bool = True
    degradation_state: Optional[DegradationState] = None
    audit_context: Dict[str, Any] = field(default_factory=dict)
    provenance: Optional[DecisionProvenance] = None

    def __post_init__(self) -> None:
        raw_modes = [str(mode).strip().lower() for mode in self.reasoning_modes if str(mode).strip()]
        if raw_modes == ["standard"]:
            self.reasoning_modes = []
            return
        if raw_modes == ["deep"]:
            self.reasoning_modes = [
                "causal",
                "evidence_synthesis",
                "verification",
                "refinement",
                "metacognition",
            ]
            return
        self.reasoning_modes = raw_modes

    def matches_execution_scope(
        self,
        *,
        user_id: str,
        tenant_id: str,
        session_id: Optional[str] = None,
        policy_decision_id: Optional[str] = None,
    ) -> bool:
        """Return whether this plan is valid for the supplied runtime subject."""
        if not self.authorized_user_id or not self.authorized_tenant_id:
            return False
        if user_id != self.authorized_user_id or tenant_id != self.authorized_tenant_id:
            return False
        if (
            self.authorized_session_id is not None
            and session_id != self.authorized_session_id
        ):
            return False
        if (
            policy_decision_id is not None
            and policy_decision_id != self.policy_decision_id
        ):
            return False
        return True


@dataclass(slots=True)
class CapabilityDescriptor:
    """Common descriptor protocol for registries to expose."""

    capability_id: str
    version: str
    type: str
    capabilities: List[str] = field(default_factory=list)
    required_permissions: List[str] = field(default_factory=list)
    resource_requirements: Dict[str, Any] = field(default_factory=dict)
    modalities: List[str] = field(default_factory=list)
    locality: str = "any"
    tenant_safe: bool = True
    supports_streaming: bool = False
    supports_interrupt: bool = False
    health_state: str = "healthy"


@dataclass(slots=True)
class ExecutionRequirements:
    """CORTEX-produced requirements before RuntimePolicy evaluation.

    This is an advisory signal contract. It must never contain an implicit
    authorization grant. RuntimePolicy is the only owner that can authorize
    capabilities or durable writes.
    """

    request_id: str
    correlation_id: str
    intent: str = "general_assist"
    intent_confidence: float = 0.0
    required_capabilities: List[str] = field(default_factory=list)
    forbidden_capabilities: List[str] = field(default_factory=list)
    topology_signals: Dict[str, Any] = field(default_factory=dict)
    reasoning_depth: str = "standard"
    reasoning_modes: List[str] = field(default_factory=list)
    memory_recall_required: bool = False
    memory_write_allowed: bool = False
    memory_scope: str = "session"
    memory_top_k: int = 10
    memory_classes: List[str] = field(default_factory=list)
    tool_requirements: List[str] = field(default_factory=list)
    plugin_candidates: List[str] = field(default_factory=list)
    requires_human_gate: bool = False
    requires_resumability: bool = False
    requires_parallel_execution: bool = False
    requires_agent_delegation: bool = False
    max_steps: int = 10
    time_budget_ms: int = 30000
    token_budget: int = 4096
    workflow_id: Optional[str] = None
    workflow_version: str = "v1"
    risk_signals: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RuntimeCapabilitiesSnapshot:
    """Backend-confirmed capability snapshot for UI/transport consumption."""

    available_providers: List[str] = field(default_factory=list)
    available_models: List[str] = field(default_factory=list)
    available_tools: List[str] = field(default_factory=list)
    available_workflows: List[str] = field(default_factory=list)
    available_agents: List[str] = field(default_factory=list)
    available_reasoning_modes: List[str] = field(default_factory=list)
    available_plugins: List[str] = field(default_factory=list)
    degraded_state: bool = False
    degradation_reason: Optional[str] = None
    runtime_mode: str = "normal"
    maintenance_active: bool = False


@dataclass(slots=True)
class GenerationRequest:
    """Canonical request for any model generation."""

    request_id: str
    correlation_id: str
    prompt_contract_id: Optional[str] = None
    prompt_version: Optional[str] = None
    messages: List[Dict[str, Any]] = field(default_factory=list)
    context_sections: List[Dict[str, Any]] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    forbidden_capabilities: List[str] = field(default_factory=list)
    provider_constraints: Dict[str, Any] = field(default_factory=dict)
    model_constraints: Dict[str, Any] = field(default_factory=dict)
    temperature: float = 0.7
    max_tokens: Optional[int] = None
    response_schema: Dict[str, Any] = field(default_factory=dict)
    streaming: bool = False
    policy_decision_id: Optional[str] = None
    execution_context: Optional[ExecutionContext] = None
    budget: Optional[ExecutionBudget] = None


class ActionExecutionGate:
    """Side-effect enforcement point for all external mutations.

    Any component that mutates the outside world must pass through this gate.
    The gate checks the AuthorizedExecutionPlan and never decides policy itself.
    """

    @staticmethod
    async def authorize(plan: AuthorizedExecutionPlan, action: str) -> bool:
        if plan is None:
            return False
        if (
            not plan.degraded_allowed
            and plan.degradation_state
            and plan.degradation_state.degraded
        ):
            return False
        allowed_tools = set(plan.allowed_tools)
        allowed_plugins = set(plan.allowed_plugins)
        allowed_agents = set(plan.allowed_agents)
        if action in allowed_tools or action in allowed_plugins or action in allowed_agents:
            return True
        if not plan.allowed_capabilities:
            return False
        normalized_action = action.replace("_", ".").replace(":", ".")
        normalized_caps = {cap.replace("_", ".").replace(":", ".") for cap in plan.allowed_capabilities}
        return any(
            cap in plan.allowed_capabilities or cap in normalized_caps
            for cap in ["*", action, normalized_action]
        )
