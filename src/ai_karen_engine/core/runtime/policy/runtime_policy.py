"""
Runtime Policy — global execution authorization outside LangGraph.

CORTEX decides what execution and reasoning are cognitively desirable.
RuntimePolicy decides what is authorized. Runtime executes the resulting plan.
LangGraph remains a workflow executor and never owns global policy.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from uuid import UUID
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, NotRequired, Optional, TypedDict
from weakref import WeakValueDictionary, finalize

from ai_karen_engine.core.expression.settings import (
    MAX_EXECUTION_TIMEOUT_MS,
    resolve_default_execution_budget_ms,
)
from ai_karen_engine.core.model_runtime.model_qualification_authority import (
    SEARCH_SEMANTIC_EXTRACTION_CAPABILITY, is_search_semantic_extraction_claim,
)
from ai_karen_engine.core.runtime.contracts import (
    GENERATED_TEXT_ARTIFACT_CAPABILITY,
    AuthorizedExecutionPlan,
    DegradationState,
    ExecutionBudget,
    ExecutionContext,
    ExecutionTopology,
)
from ai_karen_engine.core.runtime.policy.reasoning_policy import (
    ReasoningModePolicyResult,
    authorize_reasoning_modes,
)

if TYPE_CHECKING:
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.document_consent_approval import (
        DocumentConsentApprovalScope,
    )
    from ai_karen_engine.core.runtime.plugin_lifecycle_approval import (
        PluginLifecycleApprovalScope,
    )

logger = logging.getLogger(__name__)


# Reserved for a future host-owned, source-bound qualification admission.
# A capability name is not a grant and no positive issuer exists yet.
_CALIBRATION_ANNOTATION_NAMESPACE = "knowledge.calibration.annotation"


def _is_calibration_annotation_claim(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    return (normalized == _CALIBRATION_ANNOTATION_NAMESPACE
            or normalized.startswith(_CALIBRATION_ANNOTATION_NAMESPACE + "."))


def chat_tool_call_limit(tool_requirements: list[str]) -> int:
    """Preserve the existing chat allowance for declared tools and retries."""
    return len(tool_requirements) + 5

class RuntimeLevel(str, Enum):
    FULL = "FULL"
    REDUCED = "REDUCED"
    SAFE = "SAFE"
    EMERGENCY = "EMERGENCY"


class PolicyReasonCode(str, Enum):
    ALLOWED = "allowed"
    MISSING_IDENTITY = "missing_identity"
    CAPABILITY_CONFLICT = "capability_conflict"
    INSUFFICIENT_PERMISSION = "insufficient_permission"
    TOOL_RISK_DENIED = "tool_risk_denied"
    RUNTIME_LEVEL_DENIED = "runtime_level_denied"
    RESOURCE_SCOPE_DENIED = "resource_scope_denied"
    REASONING_MODE_RESTRICTED = "reasoning_mode_restricted"
    POLICY_CHECK_PASSED = "policy_check_passed"


@dataclass
class PolicyResourceScope:
    """Trusted resource scope for policy decisions."""

    allowed_paths: List[str] = field(default_factory=list)
    forbidden_paths: List[str] = field(default_factory=list)
    max_file_size_mb: int = 10
    allowed_networks: List[str] = field(default_factory=lambda: ["internal"])
    forbidden_networks: List[str] = field(default_factory=list)


class FileExplorerOperationScope(TypedDict):
    """Exact owner-organization operation arguments, not filesystem paths."""

    operation: str
    availability_only: NotRequired[bool]
    name: NotRequired[str]
    folder_id: NotRequired[str]
    parent_folder_id: NotRequired[str | None]
    source_id: NotRequired[str]
    destination_id: NotRequired[str | None]
    expected_revision: NotRequired[int]


@dataclass
class ProviderConstraints:
    """Typed provider constraints from policy decision."""

    eligible_providers: List[str] = field(default_factory=list)
    forbidden_providers: List[str] = field(default_factory=list)
    local_only: bool = False
    external_allowed: bool = True
    capability_restrictions: List[str] = field(default_factory=list)
    resource_constraints: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResourceConstraints:
    """Typed resource constraints from policy decision."""

    max_memory_mb: int = 256
    max_cpu_time_seconds: int = 30
    max_wall_time_seconds: int = 60
    max_output_size_kb: int = 1024
    max_file_descriptors: int = 64
    max_processes: int = 1
    max_threads: int = 4


@dataclass
class PolicyEvaluationRequest:
    """Typed request for RuntimePolicy evaluation."""

    user_id: str
    tenant_id: str
    session_id: Optional[str] = None
    correlation_id: Optional[str] = None
    roles: List[str] = field(default_factory=list)
    permissions: List[str] = field(default_factory=list)
    action: str = "general_assist"
    resource: Optional[str] = None
    # Host-normalized selected artifact revisions, not client-granted access.
    attachment_references: List[Dict[str, str]] = field(default_factory=list)
    requested_capabilities: List[str] = field(default_factory=list)
    forbidden_capabilities: List[str] = field(default_factory=list)
    requested_reasoning_modes: List[str] = field(default_factory=list)
    max_model_calls: int = 0
    risk_signals: Dict[str, Any] = field(default_factory=dict)
    runtime_level: RuntimeLevel = RuntimeLevel.FULL
    extension_id: Optional[str] = None
    plugin_id: Optional[str] = None
    tool_id: Optional[str] = None
    provider_constraints: Optional[ProviderConstraints] = None
    environment: str = "production"
    resource_scope: PolicyResourceScope | FileExplorerOperationScope | None = None
    execution_topology: Dict[str, Any] = field(default_factory=dict)
    # Explicit host-selected operation; never a capability or source grant by itself.
    document_operation: Optional[Dict[str, Any]] = field(default=None, repr=False)
    standalone_task_proposal_digest: Optional[str] = field(default=None, repr=False)
    # Advisory host/cognitive duration; only the issuer commits a limit.
    requested_duration_ms: Optional[int] = None


@dataclass
class PolicyDecision:
    """Typed RuntimePolicy authorization decision."""

    decision_id: str
    policy_version: str
    allowed: bool
    reason_codes: List[PolicyReasonCode] = field(default_factory=list)
    allowed_capabilities: List[str] = field(default_factory=list)
    denied_capabilities: List[str] = field(default_factory=list)
    allowed_reasoning_modes: List[str] = field(default_factory=list)
    denied_reasoning_modes: List[str] = field(default_factory=list)
    reasoning_denial_reasons: Dict[str, List[str]] = field(default_factory=dict)
    requires_human_gate: bool = False
    runtime_constraints: Dict[str, Any] = field(default_factory=dict)
    resource_scope: PolicyResourceScope | FileExplorerOperationScope | None = None
    provider_constraints: Optional[ProviderConstraints] = None
    resource_constraints: Optional[ResourceConstraints] = None
    risk_level: Optional[str] = None
    evaluated_at: Optional[float] = None

    @property
    def forbidden_capabilities(self) -> List[str]:
        """Backward-compatible alias for denied_capabilities."""
        return self.denied_capabilities

    @forbidden_capabilities.setter
    def forbidden_capabilities(self, value: List[str]) -> None:
        self.denied_capabilities = list(value)

    @property
    def authorized_duration_ms(self) -> int:
        """Return the committed duration, never grant time from a malformed value."""
        if not self.allowed:
            return 0
        if "max_duration_ms" in self.runtime_constraints:
            duration = self.runtime_constraints["max_duration_ms"]
        elif (
            type(self.runtime_constraints.get("max_model_calls")) is int
            and self.runtime_constraints["max_model_calls"] > 0
        ):
            duration = resolve_default_execution_budget_ms()
        elif self.resource_constraints is not None:
            # Preserve explicit non-model resource limits.
            wall_seconds = self.resource_constraints.max_wall_time_seconds
            duration = wall_seconds * 1000 if type(wall_seconds) is int else 0
        else:
            # One owner for the default: the configured expression policy
            # budget, not a second hardcoded literal. The previous constant
            # (30000) disagreed with the installed default (120000) and
            # silently clamped execution that the policy had authorized.
            duration = resolve_default_execution_budget_ms()
        if type(duration) is not int or duration < 0:
            return 0
        duration = min(duration, MAX_EXECUTION_TIMEOUT_MS)
        if self.resource_constraints is not None:
            wall_seconds = self.resource_constraints.max_wall_time_seconds
            if type(wall_seconds) is not int or wall_seconds < 0:
                return 0
            duration = min(duration, wall_seconds * 1000)
        return duration

    def authorized_budget(self) -> ExecutionBudget:
        """Project the issuer's existing limits through one budget constructor."""
        resource = self.resource_constraints
        return ExecutionBudget(
            max_duration_ms=self.authorized_duration_ms,
            max_model_calls=self.runtime_constraints.get("max_model_calls", 10),
            max_tool_calls=self.runtime_constraints.get(
                "max_tool_calls", ExecutionBudget().max_tool_calls,
            ),
            max_reasoning_steps=self.runtime_constraints.get("max_reasoning_steps", 10),
            max_output_tokens=(
                resource.max_output_size_kb * 1024
                if resource else ExecutionBudget().max_output_tokens
            ),
        )

    def to_authorized_plan(self) -> AuthorizedExecutionPlan:
        """Convert policy truth to the canonical runtime execution plan."""
        topology = ExecutionTopology.DIRECT
        if self.requires_human_gate:
            topology = ExecutionTopology.WORKFLOW
        if self.runtime_constraints.get("agent_delegation"):
            topology = ExecutionTopology.MULTI_AGENT
        if self.allowed_reasoning_modes:
            topology = ExecutionTopology.REASONING
        elif self.runtime_constraints.get("workflow_id"):
            topology = ExecutionTopology.WORKFLOW

        resource = self.resource_constraints
        scope = self.resource_scope
        plan_scope: Dict[str, Any] = {}
        if isinstance(scope, PolicyResourceScope):
            plan_scope = {
                "allowed_paths": list(scope.allowed_paths),
                "forbidden_paths": list(scope.forbidden_paths),
                "max_file_size_mb": scope.max_file_size_mb,
            }
        elif isinstance(scope, dict):
            # Explorer's exact mutation arguments are a different contract
            # from path/network constraints. Never forward arbitrary maps
            # into another plugin's authorization plan.
            from ai_karen_engine.auth.rbac_middleware import (
                FILE_EXPLORER_MUTATION_PERMISSIONS, Permission,
            )

            operation = scope.get("operation")
            entitlement = (FILE_EXPLORER_MUTATION_PERMISSIONS.get(operation)
                           if isinstance(operation, str) else None)
            if self.allowed and scope:
                if (
                    entitlement is None
                    or "file-explorer" not in (self.runtime_constraints.get("allowed_plugins") or [])
                    or not {"file-explorer", Permission.DATA_READ.value,
                            entitlement.value, operation}.issubset(self.allowed_capabilities)
                ):
                    raise ValueError("policy_operation_scope_invalid")
                plan_scope = deepcopy(dict(scope))
        elif scope is not None:
            raise ValueError("policy_resource_scope_invalid")
        document_digest = self.runtime_constraints.get("document_operation_digest")
        if self.allowed and document_digest is not None:
            if plan_scope or not {"content-intelligence", "data:read"}.issubset(self.allowed_capabilities):
                raise ValueError("policy_operation_scope_invalid")
            plan_scope = {
                "attachment_references": deepcopy(self.runtime_constraints["attachment_references"]),
                "document_operation_digest": document_digest,
            }
        standalone_digest = self.runtime_constraints.get("standalone_task_proposal_digest")
        if self.allowed and standalone_digest is not None:
            if plan_scope or set(self.allowed_capabilities) != {"automation.task.save"}:
                raise ValueError("policy_operation_scope_invalid")
            plan_scope = {"standalone_task_proposal_digest": standalone_digest}
        return AuthorizedExecutionPlan(
            execution_id=self.decision_id,
            policy_decision_id=self.decision_id,
            authorized_user_id=str(
                self.runtime_constraints.get("authorized_user_id") or ""
            ),
            authorized_tenant_id=str(
                self.runtime_constraints.get("authorized_tenant_id") or ""
            ),
            authorized_session_id=self.runtime_constraints.get(
                "authorized_session_id"
            ),
            topology=topology,
            allowed_capabilities=list(self.allowed_capabilities),
            allowed_tools=list(self.runtime_constraints.get("allowed_tools") or []),
            allowed_plugins=list(self.runtime_constraints.get("allowed_plugins") or []),
            allowed_agents=list(self.runtime_constraints.get("allowed_agents") or []),
            provider_constraints=(
                {
                    "eligible_providers": list(self.provider_constraints.eligible_providers),
                    "forbidden_providers": list(self.provider_constraints.forbidden_providers),
                    "local_only": self.provider_constraints.local_only,
                    "external_allowed": self.provider_constraints.external_allowed,
                    **(
                        {
                            "provider": self.runtime_constraints["personal_model_credential"]["provider_id"],
                            "model": self.runtime_constraints["personal_model_credential"]["model_id"],
                            "personal_model_credential": deepcopy(
                                self.runtime_constraints["personal_model_credential"]
                            ),
                            "personal_model_credential_revision": self.runtime_constraints["personal_model_credential_revision"],
                        }
                        if self.allowed and "personal_model_credential" in self.runtime_constraints
                        else {}
                    ),
                }
                if self.provider_constraints
                else {}
            ),
            memory_scope=str(self.runtime_constraints.get("memory_scope", "session")),
            resource_scope=plan_scope,
            budget=self.authorized_budget(),
            approval_requirements=["human_gate"] if self.requires_human_gate else [],
            reasoning_modes=list(self.allowed_reasoning_modes),
            workflow_id=self.runtime_constraints.get("workflow_id"),
            agent_topology=self.runtime_constraints.get("agent_topology"),
            degraded_allowed=bool(self.runtime_constraints.get("degraded_allowed", True)),
            degradation_state=(
                DegradationState(
                    degraded=True,
                    reason_code=self.reason_codes[0].value if self.reason_codes else None,
                    level=str(self.risk_level or "none").lower(),
                )
                if not self.allowed
                else None
            ),
            audit_context={
                "decision_id": self.decision_id,
                "policy_version": self.policy_version,
                "evaluated_at": self.evaluated_at,
                "risk_level": self.risk_level,
                "correlation_id": self.runtime_constraints.get("correlation_id"),
                "allowed_reasoning_modes": list(self.allowed_reasoning_modes),
                "denied_reasoning_modes": list(self.denied_reasoning_modes),
                "reasoning_denial_reasons": dict(self.reasoning_denial_reasons),
            },
        )


@dataclass(frozen=True, slots=True)
class ResponseStrategyPolicyProbe:
    """Read-only policy permission; never action eligibility or OPE evidence.

    This does not authorize any change to the CORTEX-selected execution plan.
    Provider availability, actual execution and reward remain unverified.
    """

    source_decision_id: str
    source_policy_version: str
    selected_action: str
    policy_permitted_actions: tuple[str, ...]
    status: str
    alternative_policy_decision_id: Optional[str] = None
    alternative_policy_version: Optional[str] = None

    def to_metadata(self) -> Dict[str, Any]:
        return {
            "schema_version": "response_strategy_policy_probe_v1",
            "source_decision_id": self.source_decision_id,
            "source_policy_version": self.source_policy_version,
            "selected_action": self.selected_action,
            "policy_permitted_actions": list(self.policy_permitted_actions),
            "status": self.status,
            "alternative_policy_decision_id": self.alternative_policy_decision_id,
            "alternative_policy_version": self.alternative_policy_version,
            "execution_eligibility_established": False,
            "randomized_selection": False,
            "ope_eligible": False,
        }


class PolicyCheckResult:
    def __init__(self, allowed: bool, reason: str, severity: str = "info"):
        self.allowed = allowed
        self.reason = reason
        self.severity = severity


@dataclass
class RuntimePolicyConfig:
    default_level: RuntimeLevel = RuntimeLevel.FULL
    enable_degraded_mode: bool = True
    enable_routing_restrictions: bool = True
    enable_execution_constraints: bool = True
    enable_safety_overrides: bool = True


class RuntimePolicyEnforcer:
    """Enforce authorization across direct, reasoning, tool and graph paths."""

    def __init__(self, config: Optional[RuntimePolicyConfig] = None):
        self.config = config or RuntimePolicyConfig()
        # The existing RuntimePolicy is the sole issuer. A policy ID or a
        # caller-constructed PolicyDecision is never an execution grant.
        # Weak values expire with the actual issuer-returned decision.
        self._issued_model_decisions: WeakValueDictionary[str, PolicyDecision] = (
            WeakValueDictionary()
        )
        # Immutable issuer-time content, retained only as long as the
        # original weakly held decision exists. An in-process mutation of
        # PolicyDecision.runtime_constraints cannot increase privileges.
        self._issued_model_claims: Dict[str, Any] = {}
        self._issued_model_lock = threading.RLock()
        self.level_transitions = {
            RuntimeLevel.FULL: [RuntimeLevel.REDUCED],
            RuntimeLevel.REDUCED: [RuntimeLevel.SAFE, RuntimeLevel.FULL],
            RuntimeLevel.SAFE: [RuntimeLevel.EMERGENCY, RuntimeLevel.REDUCED],
            RuntimeLevel.EMERGENCY: [RuntimeLevel.SAFE],
        }

    @staticmethod
    def authorize_external_provider_execution(
        *,
        context: "ChatExecutionContext",
        plan: AuthorizedExecutionPlan,
        expression_policies: object,
        provider_id: str | None = None,
    ) -> bool:
        """Verify a cloud attempt against the original authenticated chat plan.

        RuntimePolicy is the only authority. This is called immediately before
        every eligible cloud-engine attempt, including fallback, so a forged
        request role, detached task, or revoked permission cannot act as a grant.
        No model, endpoint, or credential selection occurs here.
        """
        from ai_karen_engine.config.runtime import local_only_mode_enabled

        # Recheck the deployment restriction for every external attempt,
        # including governed callers outside the direct-chat constructor.
        if local_only_mode_enabled():
            return False
        if (
            not plan.policy_decision_id
            or not plan.matches_execution_scope(
                user_id=str(context.user_id),
                tenant_id=str(context.tenant_id),
                session_id=context.session_id,
            )
            or getattr(expression_policies, "allow_external_engines", None) is not True
        ):
            return False
        try:
            principal = context.require_authenticated_user()
        except (PermissionError, AttributeError):
            return False
        constraints = plan.provider_constraints
        capabilities = plan.allowed_capabilities
        has_personal_claim = isinstance(constraints, dict) and "personal_model_credential" in constraints
        has_personal_capability = (
            isinstance(capabilities, (list, tuple, set))
            and "model.personal_key.execute" in capabilities
        )
        if has_personal_claim or has_personal_capability:
            from ai_karen_engine.core.expression.settings import personal_model_external_policy_allowed

            binding = vars(context).get("_runtime_model_authority")
            # The owner policy is never an alternative permission for ordinary
            # shared calls. Require the exact previously bound personal root.
            return bool(
                has_personal_claim and has_personal_capability
                and personal_model_external_policy_allowed(expression_policies)
                and isinstance(binding, tuple) and len(binding) == 2
                and context.original_runtime_model_plan(binding[1]) is plan
            )
        require_admin = getattr(expression_policies, "require_admin_for_external", None)
        if require_admin is False:
            return True
        if require_admin is not True:
            return False
        from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

        rbac = get_rbac_manager()
        if rbac.has_permission(principal, Permission.ADMIN_PROVIDERS_MANAGE):
            return True
        if not rbac.has_permission(principal, Permission.CHAT_EXTERNAL_PROVIDER):
            return False
        # A standard user may use only a shared provider the administrator has
        # enabled and published for chat. The provider registry stays the
        # authority; this permission grants no management or health authority.
        constraints = plan.provider_constraints if isinstance(plan.provider_constraints, dict) else {}
        resolved_provider = str(provider_id or constraints.get("provider") or "").strip()
        if not resolved_provider:
            return False
        try:
            from ai_karen_engine.config.llm_provider_config import (
                get_provider_config_manager,
            )

            provider = get_provider_config_manager().get_provider(resolved_provider)
        except Exception:
            return False
        return bool(
            provider is not None
            and provider.enabled is True
            and provider.chat_enabled is True
        )

    async def probe_optional_verification(
        self,
        request: PolicyEvaluationRequest,
        selected_policy: PolicyDecision,
        *,
        direct_plan_authorized: bool,
    ) -> ResponseStrategyPolicyProbe:
        """Independently check *policy permission* for optional verification.

        Only the already authorized direct reply can be considered a chosen
        strategy. A second, isolated RuntimePolicy evaluation checks whether a
        verification reasoning mode would be permitted with the same trusted
        principal, capability restrictions, risk signals and model budget.
        Neither result proves that the alternative is executable; callers must
        not use this probe for sampling, eligibility, or an OPE receipt.
        """
        # The selected policy must belong to the exact authenticated context.
        # Matching only the shadow decision would allow cross-principal source
        # lineage to be relabelled as a valid optional-verification probe.
        selected_scope = selected_policy.runtime_constraints
        if (
            not direct_plan_authorized
            or not selected_policy.allowed
            or selected_scope.get("authorized_user_id") != request.user_id
            or selected_scope.get("authorized_tenant_id") != request.tenant_id
            or selected_scope.get("authorized_session_id") != request.session_id
            or selected_scope.get("correlation_id") != request.correlation_id
        ):
            return ResponseStrategyPolicyProbe(
                source_decision_id=selected_policy.decision_id,
                source_policy_version=selected_policy.policy_version,
                selected_action="",
                policy_permitted_actions=(),
                status="not_authorized",
            )
        selected_only = ResponseStrategyPolicyProbe(
            source_decision_id=selected_policy.decision_id,
            source_policy_version=selected_policy.policy_version,
            selected_action="respond_direct",
            policy_permitted_actions=("respond_direct",),
            status="selected_only",
        )
        topology = request.execution_topology
        if (
            selected_policy.requires_human_gate
            or selected_policy.risk_level not in {"low", "medium"}
            or not selected_policy.decision_id
            or not selected_policy.policy_version
            or request.runtime_level not in {RuntimeLevel.FULL, RuntimeLevel.REDUCED}
            or request.max_model_calls < 2
            or request.requested_reasoning_modes
            or selected_policy.allowed_reasoning_modes
            or selected_policy.denied_reasoning_modes
            or request.tool_id
            or request.plugin_id
            or request.extension_id
            or request.resource
            or topology.get("tool_requirements")
            or topology.get("plugin_candidates")
            or topology.get("requested_agents")
            or topology.get("requires_human_gate")
            or topology.get("agent_delegation")
            or topology.get("workflow_id")
            or any(
                capability.startswith(
                    ("channel.", "automation.", "model.personal_key.")
                )
                for capability in request.requested_capabilities
            )
        ):
            return selected_only

        # A separate permission evaluation does not touch the selected plan.
        alt_request = replace(
            request,
            requested_reasoning_modes=["verification"],
            execution_topology={
                **topology,
                "reasoning_modes": ["verification"],
            },
        )
        alternative = await self.evaluate(alt_request)
        if (
            not alternative.allowed
            or alternative.requires_human_gate
            or alternative.risk_level != selected_policy.risk_level
            or alternative.policy_version != selected_policy.policy_version
            or alternative.allowed_reasoning_modes != ["verification"]
            or alternative.denied_reasoning_modes
            or alternative.runtime_constraints.get("authorized_user_id") != request.user_id
            or alternative.runtime_constraints.get("authorized_tenant_id") != request.tenant_id
            or alternative.runtime_constraints.get("authorized_session_id") != request.session_id
        ):
            return selected_only

        return ResponseStrategyPolicyProbe(
            source_decision_id=selected_policy.decision_id,
            source_policy_version=selected_policy.policy_version,
            selected_action="respond_direct",
            policy_permitted_actions=("respond_direct", "verify_then_respond"),
            status="alternative_reasoning_mode_policy_permitted",
            alternative_policy_decision_id=alternative.decision_id,
            alternative_policy_version=alternative.policy_version,
        )

    async def authorize_document_consent_preflight(
        self,
        *,
        context: "ChatExecutionContext",
        scope: "DocumentConsentApprovalScope",
    ) -> PolicyDecision:
        """Host-only document author admission; NEVER an executable grant.

        A generic PolicyEvaluationRequest remains categorically denied.
        Runtime executes only after independently revalidating the bearer,
        canonical source revision and an approved, one-shot PostgreSQL CAS.
        """
        from ai_karen_engine.core.runtime.document_consent_approval import (
            DocumentConsentApprovalScope,
        )

        reason = PolicyReasonCode.RESOURCE_SCOPE_DENIED
        valid_scope = isinstance(scope, DocumentConsentApprovalScope)
        if self.config.default_level is not RuntimeLevel.FULL:
            reason = PolicyReasonCode.RUNTIME_LEVEL_DENIED
        elif not valid_scope:
            reason = PolicyReasonCode.RESOURCE_SCOPE_DENIED
        else:
            try:
                principal = context.require_authenticated_user()
                scope.require_matching_context(context)
                if (
                    scope.action != "issue"
                    or not principal.is_active
                    or not principal.is_verified
                    or scope.analysis_allowed is not True
                    or type(scope.style_use_allowed) is not bool
                    or scope.expires_at <= datetime.now(timezone.utc)
                ):
                    reason = PolicyReasonCode.RESOURCE_SCOPE_DENIED
                else:
                    reason = PolicyReasonCode.ALLOWED
            except (AttributeError, PermissionError, TypeError, ValueError):
                reason = PolicyReasonCode.MISSING_IDENTITY

        allowed = reason is PolicyReasonCode.ALLOWED
        action = "writing_style.document_consent.issue"
        return PolicyDecision(
            decision_id=f"policy-document-consent-preflight-{time.time_ns()}",
            policy_version="v2-document-author-preflight",
            allowed=allowed,
            reason_codes=[reason],
            # This policy permits proceeding to durable author evidence; it
            # is not a right to mint a receipt without that evidence.
            allowed_capabilities=[],
            denied_capabilities=[] if allowed else [action],
            requires_human_gate=True,
            risk_level="high",
            evaluated_at=time.time(),
            runtime_constraints=(
                {
                    "authorized_user_id": scope.author_actor_id,
                    "authorized_tenant_id": scope.tenant_id,
                    "authorized_session_id": scope.session_id,
                    "document_consent_approval_only": True,
                    "document_consent_source_sha256": scope.source_sha256,
                    "document_consent_fingerprint": scope.fingerprint(),
                } if allowed else {}
            ),
        )

    async def authorize_document_consent_revocation(
        self,
        *,
        context: "ChatExecutionContext",
        tenant_id: str,
        actor_id: str,
    ) -> PolicyDecision:
        """Host-only owner revocation preflight, not a consent mutation grant.

        The issuer must revalidate the bearer and update only the author's
        existing receipt under PostgreSQL RLS and the one-way revoke trigger.
        """
        reason = PolicyReasonCode.INSUFFICIENT_PERMISSION
        if self.config.default_level is not RuntimeLevel.FULL:
            reason = PolicyReasonCode.RUNTIME_LEVEL_DENIED
        else:
            try:
                principal = context.require_authenticated_user()
                if (
                    context.tenant_id == tenant_id
                    and context.user_id == actor_id
                    and principal.tenant_id == tenant_id
                    and principal.user_id == actor_id
                    and principal.is_active
                    and principal.is_verified
                ):
                    reason = PolicyReasonCode.ALLOWED
            except (AttributeError, PermissionError, TypeError, ValueError):
                reason = PolicyReasonCode.MISSING_IDENTITY
        allowed = reason is PolicyReasonCode.ALLOWED
        action = "writing_style.document_consent.revoke"
        return PolicyDecision(
            decision_id=f"policy-document-consent-revoke-{time.time_ns()}",
            policy_version="v2-document-author-revoke",
            allowed=allowed,
            reason_codes=[reason],
            allowed_capabilities=[],
            denied_capabilities=[] if allowed else [action],
            requires_human_gate=True,
            risk_level="high",
            evaluated_at=time.time(),
            runtime_constraints=(
                {
                    "authorized_user_id": actor_id,
                    "authorized_tenant_id": tenant_id,
                    "authorized_session_id": context.session_id,
                    "document_consent_revocation_only": True,
                } if allowed else {}
            ),
        )

    def _plugin_lifecycle_preflight_reason(
        self,
        *,
        context: "ChatExecutionContext",
        scope: "PluginLifecycleApprovalScope",
        observed_state: str,
        manifest_checksum: str,
        revision: int,
        disposition: str,
    ) -> PolicyReasonCode:
        """One RuntimePolicy owner for both prepare and post-consent evidence."""
        from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
        from ai_karen_engine.core.runtime.plugin_lifecycle_approval import (
            PluginLifecycleApprovalScope,
        )

        if not isinstance(scope, PluginLifecycleApprovalScope):
            return PolicyReasonCode.RESOURCE_SCOPE_DENIED
        if self.config.default_level is not RuntimeLevel.FULL:
            return PolicyReasonCode.RUNTIME_LEVEL_DENIED
        try:
            principal = context.require_authenticated_user()
            scope.require_matching_context(context)
        except (PermissionError, AttributeError, TypeError, ValueError):
            return PolicyReasonCode.MISSING_IDENTITY
        if not get_rbac_manager().has_permission(
            principal, Permission.ADMIN_PLUGINS_MANAGE,
        ):
            return PolicyReasonCode.INSUFFICIENT_PERMISSION
        if (
            observed_state != scope.expected_state
            or manifest_checksum != scope.manifest_checksum
            or type(revision) is not int
            or revision != scope.expected_revision
            or disposition != "ready"
        ):
            return PolicyReasonCode.RESOURCE_SCOPE_DENIED
        return PolicyReasonCode.ALLOWED

    async def authorize_plugin_lifecycle_preflight(
        self,
        *,
        context: "ChatExecutionContext",
        scope: "PluginLifecycleApprovalScope",
        observed_state: str,
        manifest_checksum: str,
        revision: int,
        disposition: str,
    ) -> PolicyDecision:
        """Authorize requesting consent, never executing a physical transition.

        Host-only callers must first obtain scope from a verified kernel
        observation and the global ledger. Deliberately grant zero executable
        capabilities. ActionExecutionGate must deny this decision even when
        RuntimePolicy allows asking a human for approval.
        """
        from ai_karen_engine.core.runtime.plugin_lifecycle_approval import (
            PluginLifecycleApprovalScope,
        )

        reason = self._plugin_lifecycle_preflight_reason(
            context=context,
            scope=scope,
            observed_state=observed_state,
            manifest_checksum=manifest_checksum,
            revision=revision,
            disposition=disposition,
        )
        allowed = reason is PolicyReasonCode.ALLOWED
        action = (
            "plugin.lifecycle." + scope.action
            if isinstance(scope, PluginLifecycleApprovalScope)
            else "plugin.lifecycle.invalid"
        )
        return PolicyDecision(
            decision_id=f"policy-plugin-lifecycle-preflight-{time.time_ns()}",
            policy_version="v2-lifecycle-preflight",
            allowed=allowed,
            reason_codes=[reason],
            # A preapproval is not a capability grant. Consent and a fresh
            # post-approval decision are required before ActionExecutionGate.
            allowed_capabilities=[],
            denied_capabilities=[] if allowed else [action],
            requires_human_gate=True,
            risk_level="high",
            evaluated_at=time.time(),
            runtime_constraints=(
                {
                    "authorized_user_id": scope.user_id,
                    "authorized_tenant_id": scope.tenant_id,
                    "authorized_session_id": scope.session_id,
                    "plugin_lifecycle_approval_only": True,
                    "plugin_lifecycle_installation_id": scope.installation_id,
                    "plugin_lifecycle_expected_revision": scope.expected_revision,
                    "plugin_lifecycle_manifest_checksum": scope.manifest_checksum,
                } if allowed else {}
            ),
        )

    async def authorize_approved_plugin_lifecycle(
        self,
        *,
        context: "ChatExecutionContext",
        scope: "PluginLifecycleApprovalScope",
        approval: Dict[str, Any],
        observed_state: str,
        manifest_checksum: str,
        revision: int,
        disposition: str,
    ) -> PolicyDecision:
        """Evaluate one host-retrieved, action-bound plugin lifecycle grant.

        This method does not execute a plugin and is not reachable through a
        generic PolicyEvaluationRequest. Its approval must be read by
        ApprovalService from the authenticated tenant/user scope; arbitrary
        UI/chat permission claims and supplied receipt dictionaries are never
        an independent grant. PluginService owns the execution admission.
        """
        from ai_karen_engine.core.runtime.plugin_lifecycle_approval import (
            PluginLifecycleApprovalScope,
        )

        now = datetime.now(timezone.utc)
        decision_id = f"policy-plugin-lifecycle-{time.time_ns()}"
        action = (
            "plugin.lifecycle." + scope.action
            if isinstance(scope, PluginLifecycleApprovalScope)
            else "plugin.lifecycle.invalid"
        )
        allowed = False
        reason = PolicyReasonCode.INSUFFICIENT_PERMISSION
        try:
            reason = self._plugin_lifecycle_preflight_reason(
                context=context,
                scope=scope,
                observed_state=observed_state,
                manifest_checksum=manifest_checksum,
                revision=revision,
                disposition=disposition,
            )
            if reason is not PolicyReasonCode.ALLOWED:
                raise PermissionError("Plugin lifecycle preconditions no longer authorize execution")
            if (
                not isinstance(approval, dict)
                or approval.get("status") != "approved"
                or approval.get("tenant_id") != scope.tenant_id
                or approval.get("user_id") != scope.user_id
                or approval.get("conversation_id") != scope.conversation_id
                or approval.get("decided_by") != scope.user_id
                or approval.get("intent") != action
                or approval.get("risk_level") not in {"high", "critical"}
                or not str(approval.get("policy_decision_id") or "").strip()
                or approval.get("request_payload", {}).get(
                    "plugin_lifecycle_scope"
                ) != scope.to_record()
            ):
                raise PermissionError("Plugin lifecycle approval scope is unavailable")
            expiry = approval.get("expires_at")
            if (
                not isinstance(expiry, datetime)
                or expiry.tzinfo is None
                or expiry <= now
            ):
                raise PermissionError("Plugin lifecycle approval expired")
            allowed = True
            reason = PolicyReasonCode.ALLOWED
        except (PermissionError, AttributeError, TypeError, ValueError):
            pass

        constraints: Dict[str, Any] = {}
        if allowed:
            constraints = {
                "authorized_user_id": scope.user_id,
                "authorized_tenant_id": scope.tenant_id,
                "authorized_session_id": scope.session_id,
                "correlation_id": context.correlation_id,
                "plugin_lifecycle_approval_id": approval.get("approval_id"),
                "plugin_lifecycle_installation_id": scope.installation_id,
                "plugin_lifecycle_expected_revision": scope.expected_revision,
                "plugin_lifecycle_manifest_checksum": scope.manifest_checksum,
                "plugin_lifecycle_original_policy_decision_id": approval.get(
                    "policy_decision_id"
                ),
            }
        return PolicyDecision(
            decision_id=decision_id,
            policy_version="v2-lifecycle-bound",
            allowed=allowed,
            reason_codes=[reason],
            allowed_capabilities=[action] if allowed else [],
            denied_capabilities=[] if allowed else [action],
            requires_human_gate=True,
            risk_level="high",
            evaluated_at=time.time(),
            runtime_constraints=constraints,
        )

    async def evaluate(self, request: PolicyEvaluationRequest) -> PolicyDecision:
        """Evaluate once, then retain exact original decision object provenance.

        The identity record belongs to RuntimePolicy, not to ChatRuntime,
        a provider, an SDK or a copyable policy ID. An unapproved decision
        cannot issue model execution permission.
        """
        decision = await self._evaluate_policy_request(request)
        return self._finalize_model_policy(request, decision)

    def _finalize_model_policy(
        self, request: PolicyEvaluationRequest, decision: PolicyDecision,
    ) -> PolicyDecision:
        """Use the same issuer record and deadline for every selected admission."""
        if decision.allowed:
            # Issue the duration once, before freezing the authorization claims.
            # Explicit malformed requests fail closed rather than receiving extra time.
            requested = request.requested_duration_ms
            if requested is not None:
                decision.runtime_constraints["max_duration_ms"] = (
                    min(requested, MAX_EXECUTION_TIMEOUT_MS)
                    if type(requested) is int and requested >= 0 else 0
                )
            decision.runtime_constraints["max_duration_ms"] = decision.authorized_duration_ms
            self._record_issued_model_decision(decision)
            if request.action == "plugin_execution" and request.plugin_id == "intelligent-search":
                # Preserve the issuer's exact standalone grant, including budget,
                # approvals and resource constraints. No second policy decision.
                decision.__dict__["_issued_standalone_search_plan"] = deepcopy(
                    decision.to_authorized_plan()
                )
        return decision

    @staticmethod
    def personal_model_target_eligible(provider_id: str, model_id: str) -> bool:
        """Read-only configured target eligibility, not health or execution authority."""
        from ai_karen_engine.config.llm_provider_config import get_provider_config_manager
        from ai_karen_engine.core.model_runtime.provider_registry_service import (
            get_provider_registry_service,
        )

        endpoint = get_provider_registry_service().get_personal_model_provider_endpoint(provider_id)
        config = get_provider_config_manager().get_provider(provider_id)
        return bool(
            endpoint is not None and endpoint.provider_id == provider_id
            and endpoint.enabled is True and endpoint.fallback_eligible is False
            and config is not None and config.enabled is True and config.chat_enabled is True
            and isinstance(config.chat_model_visibility, dict)
            and config.chat_model_visibility.get(model_id, True) is True
        )

    @classmethod
    async def read_personal_model_connections(
        cls, *, context: "ChatExecutionContext", limit: int = 50,
        after: Optional[UUID] = None,
    ) -> dict[str, Any]:
        """Current eligible owner locators; observation, not an issuance path."""
        from ai_karen_engine.core.expression.settings import (
            get_expression_settings, personal_model_external_policy_allowed,
        )
        from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunModelSelection
        from ai_karen_engine.services.identity_vault.credential_vault_service import get_credential_vault_service

        context.require_authenticated_user()
        await context.revalidate_runtime_attachment_session()
        enabled = personal_model_external_policy_allowed(get_expression_settings().policies)
        connections: list[dict[str, str]] = []
        if not enabled:
            return {"policy_enabled": False, "connections": connections, "next_cursor": None,
                    "runtime_authorized": False}
        candidates, cursor = await get_credential_vault_service().list_owned_consented_model_key_candidates(
            context=context, limit=limit, after=after,
        )
        for credential_id, provider, model in candidates:
            try:
                selection = ChatRunModelSelection("personal", provider, model, credential_id)
            except ValueError:
                continue
            if cls.personal_model_target_eligible(selection.provider, selection.model):
                connections.append({
                    "scope": "personal", "provider": selection.provider, "model": selection.model,
                    "credential_id": str(selection.credential_id),
                })
        # Recheck mutable network qualification after metadata access.
        if not personal_model_external_policy_allowed(get_expression_settings().policies):
            return {"policy_enabled": False, "connections": [], "next_cursor": None,
                    "runtime_authorized": False}
        return {"policy_enabled": True, "connections": connections,
                "next_cursor": str(cursor) if cursor is not None else None,
                "runtime_authorized": False}

    async def evaluate_personal_model_chat(
        self, *, context: "ChatExecutionContext",
        request: PolicyEvaluationRequest, provider_id: str, model_id: str,
        expected_credential_id: Optional[UUID] = None,
    ) -> PolicyDecision:
        """Host-only first admission for an exact, consented direct-chat key.

        A trusted host may narrow admission to an exact credential locator
        from durable run admission. This never replaces current owner consent
        or the provider and session checks. No generic metadata credential,
        second policy decision, provider fallback or secret lookup. Limited
        to low-risk ordinary direct chat during local qualification.
        The distinct owner-execution policy and master network restriction remain authoritative.
        """
        from ai_karen_engine.auth.rbac_middleware import get_rbac_manager
        from ai_karen_engine.core.expression.settings import (
            get_expression_settings, personal_model_external_policy_allowed,
        )
        from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
        from ai_karen_engine.services.identity_vault.credential_vault_service import (
            get_credential_vault_service,
        )

        denial = "personal_model_chat_admission_denied"
        if not isinstance(context, ChatExecutionContext) or not isinstance(request, PolicyEvaluationRequest):
            raise PermissionError(denial)
        # Detach the cognitive request before any IO; it is not grant authority.
        request = deepcopy(request)
        principal = context.require_authenticated_user()
        topology = request.execution_topology
        if (
            "_runtime_policy_issuance" in vars(context)
            or "_runtime_model_authority" in vars(context)
            or not context.request_id or not context.correlation_id or not context.session_id
            or (request.user_id, request.tenant_id, request.session_id, request.correlation_id)
            != (context.user_id, context.tenant_id, context.session_id, context.correlation_id)
            or request.action != "general_assist"
            or self.config.default_level is not RuntimeLevel.FULL
            or request.runtime_level is not RuntimeLevel.FULL
            or type(request.max_model_calls) is not int or request.max_model_calls < 1
            or (request.requested_duration_ms is not None and (
                type(request.requested_duration_ms) is not int or request.requested_duration_ms <= 0
            ))
            or request.attachment_references or request.document_operation is not None
            or request.standalone_task_proposal_digest is not None
            or request.resource_scope is not None or request.resource is not None
            or request.provider_constraints is not None
            or request.extension_id or request.plugin_id or request.tool_id
            or request.requested_reasoning_modes
            # Conversation continuity is an independently governed read,
            # not a new tool, memory, or external-provider capability.
            or not set(request.requested_capabilities).issubset({"network_access", "conversation.read"})
            or ("conversation.read" in request.requested_capabilities and not context.conversation_id)
            or {"network_access", "model.personal_key.execute", "all"}.intersection(request.forbidden_capabilities)
            or not isinstance(topology, dict)
            or any(topology.get(name) for name in (
                "tool_requirements", "plugin_candidates", "requested_agents",
                "requires_human_gate", "graph_required", "requires_parallel_execution",
                "requires_resumability", "reasoning_modes", "workflow_id", "agent_delegation",
            ))
            or any(
                not isinstance(value, str) or not value or value != value.strip()
                or len(value) > limit or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
                for value, limit in ((provider_id, 128), (model_id, 255))
            )
            or model_id.casefold() == "auto"
            or (expected_credential_id is not None and (
                type(expected_credential_id) is not UUID or expected_credential_id.int == 0
            ))
        ):
            raise PermissionError(denial)

        def external_policy_permits_personal() -> bool:
            return personal_model_external_policy_allowed(get_expression_settings().policies)

        def target_eligible() -> bool:
            return self.personal_model_target_eligible(provider_id, model_id)

        if not external_policy_permits_personal() or not target_eligible():
            raise PermissionError(denial)
        # Reuse the existing durable session witness and data-read fence. No
        # request roles/permissions or client consent flag are trusted.
        await context.revalidate_runtime_attachment_session()
        if context.require_authenticated_user() is not principal:
            raise PermissionError(denial)
        if "conversation.read" in request.requested_capabilities:
            from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
                get_conversation_runtime_gateway,
            )
            # Recheck actual owner; a cognitive capability is not object access.
            await get_conversation_runtime_gateway().require_owned_conversation(context)
        snapshot = await get_credential_vault_service().read_owned_model_key_authorization_snapshot(
            context=context, provider_id=provider_id, consented_model_id=model_id,
            **({"expected_credential_id": expected_credential_id}
               if expected_credential_id is not None else {}),
        )
        if (
            not isinstance(snapshot, tuple) or len(snapshot) != 2
            or not isinstance(snapshot[0], UUID) or snapshot[0].int == 0
            or not isinstance(snapshot[1], str) or not snapshot[1] or len(snapshot[1]) > 64
        ):
            raise PermissionError(denial)
        credential_id, credential_revision = snapshot
        if (
            (expected_credential_id is not None and credential_id != expected_credential_id)
            or not external_policy_permits_personal() or not target_eligible()
            or context.require_authenticated_user() is not principal
            or "_runtime_policy_issuance" in vars(context)
            or "_runtime_model_authority" in vars(context)
        ):
            raise PermissionError(denial)

        request = replace(
            request,
            roles=list(principal.roles),
            permissions=sorted(p.value for p in get_rbac_manager().get_user_permissions(principal)),
            max_model_calls=1,
            execution_topology={"tool_requirements": [], "max_steps": 0},
            provider_constraints=ProviderConstraints(
                eligible_providers=[provider_id], forbidden_providers=[],
                local_only=False, external_allowed=True,
            ),
        )
        decision = await self._evaluate_policy_request(request)
        if not decision.allowed or decision.requires_human_gate or decision.risk_level != "low":
            raise PermissionError(denial)
        if (
            not external_policy_permits_personal() or not target_eligible()
            or context.require_authenticated_user() is not principal
            or "_runtime_policy_issuance" in vars(context)
            or "_runtime_model_authority" in vars(context)
        ):
            raise PermissionError(denial)
        decision.allowed_capabilities.append("model.personal_key.execute")
        decision.runtime_constraints["max_tool_calls"] = 0
        decision.runtime_constraints["max_reasoning_steps"] = 0
        decision.runtime_constraints["degraded_allowed"] = False
        decision.runtime_constraints["personal_model_credential"] = {
            "credential_id": str(credential_id), "provider_id": provider_id, "model_id": model_id,
        }
        decision.runtime_constraints["personal_model_credential_revision"] = credential_revision
        # Exactly the selected evaluator decision is frozen and bound. The
        # downstream canonical plan/meter must still be bound by ChatRuntime.
        decision = self._finalize_model_policy(request, decision)
        self.bind_chat_model_policy(context=context, decision=decision)
        return decision

    @staticmethod
    def _snapshot_issued_model_claims(decision: PolicyDecision) -> tuple[Any, ...]:
        """Freeze the evaluator-issued grants, separate from mutable decisions."""
        return (
            decision.allowed,
            decision.decision_id,
            decision.policy_version,
            deepcopy(decision.runtime_constraints),
            tuple(decision.allowed_capabilities),
            tuple(decision.denied_capabilities),
            tuple(decision.allowed_reasoning_modes),
            tuple(decision.denied_reasoning_modes),
            deepcopy(decision.provider_constraints),
            deepcopy(decision.resource_constraints),
        )

    def _record_issued_model_decision(self, decision: PolicyDecision) -> None:
        """Private policy-issuer bookkeeping, not an alternative grant path."""
        if not decision.allowed:
            raise PermissionError("runtime_model_policy_issuance_invalid")
        with self._issued_model_lock:
            existing = self._issued_model_decisions.get(decision.decision_id)
            if existing is not None and existing is not decision:
                raise PermissionError("runtime_model_policy_issuance_conflict")
            if existing is decision:
                if not self._matches_issued_model_claims(decision):
                    raise PermissionError("runtime_model_policy_issuance_invalid")
                return
            # Also freeze duration for internal issuer-owned legacy decisions.
            decision.runtime_constraints.setdefault("max_duration_ms", decision.authorized_duration_ms)
            claim = self._snapshot_issued_model_claims(decision)
            self._issued_model_decisions[decision.decision_id] = decision
            self._issued_model_claims[decision.decision_id] = claim
            finalize(
                decision,
                self._issued_model_claims.pop,
                decision.decision_id,
                None,
            )

    def _matches_issued_model_claims(self, decision: PolicyDecision) -> bool:
        return (
            self._issued_model_decisions.get(decision.decision_id) is decision
            and self._issued_model_claims.get(decision.decision_id)
            == self._snapshot_issued_model_claims(decision)
        )

    def bind_chat_model_policy(
        self,
        *,
        context: "ChatExecutionContext",
        decision: PolicyDecision,
    ) -> None:
        """Prove this authenticated request owns a real issuer-returned decision."""
        from ai_karen_engine.core.runtime.chat_runtime_contract import (
            ChatExecutionContext,
        )

        if not isinstance(context, ChatExecutionContext):
            raise PermissionError("runtime_model_policy_issuance_invalid")
        context.require_authenticated_user()
        constraints = decision.runtime_constraints
        with self._issued_model_lock:
            if (
                not decision.allowed
                or not self._matches_issued_model_claims(decision)
                or constraints.get("authorized_user_id") != context.user_id
                or constraints.get("authorized_tenant_id") != context.tenant_id
                or constraints.get("authorized_session_id") != context.session_id
                or constraints.get("correlation_id") != context.correlation_id
            ):
                raise PermissionError("runtime_model_policy_issuance_invalid")
            original_context = decision.__dict__.get("_issued_model_context")
            bound_decision = context.__dict__.get("_runtime_policy_issuance")
            if original_context is None and bound_decision is None:
                decision.__dict__["_issued_model_context"] = context
                context.__dict__["_runtime_policy_issuance"] = (self, decision)
            elif (
                original_context is not context
                or bound_decision is None
                or bound_decision[0] is not self
                or bound_decision[1] is not decision
            ):
                raise PermissionError("runtime_model_policy_issuance_invalid")

    def bind_standalone_search_policy(
        self, *, owner: object, context: ExecutionContext, decision: PolicyDecision,
        plan: AuthorizedExecutionPlan, payload: Dict[str, Any],
    ) -> tuple[Any, ...]:
        """Bind one fresh issuer-approved standalone Search invocation."""
        from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

        with self._issued_model_lock:
            issued = decision.__dict__.get("_issued_standalone_search_plan")
            if (
                not isinstance(context, ExecutionContext)
                or not isinstance(plan, AuthorizedExecutionPlan)
                or not isinstance(issued, AuthorizedExecutionPlan)
                or not self._matches_issued_model_claims(decision)
                or not decision.allowed or decision.requires_human_gate
                or plan != issued or decision.to_authorized_plan() != issued
                or plan.topology is not ExecutionTopology.DIRECT
                or plan.approval_requirements or plan.allowed_tools or plan.allowed_agents
                or plan.allowed_plugins != ["intelligent-search"]
                or not plan.matches_execution_scope(
                    user_id=context.user_id, tenant_id=context.tenant_id,
                    session_id=context.session_id, policy_decision_id=context.policy_decision_id,
                )
                or context.correlation_id != plan.audit_context.get("correlation_id")
                or context.allowed_capabilities != plan.allowed_capabilities
                or context.resource_scope != plan.resource_scope
                or decision.__dict__.get("_issued_model_context") is not None
            ):
                raise PermissionError("extension_runtime_authority_invalid")
            meter = ExecutionBudgetMeter(plan.budget)
            meter.start()
            # Existing issuer decision identity prevents a second bind (even
            # with a copied plan). Keep the immutable scope and payload witness.
            binding = (owner, decision, plan, meter, deepcopy(context), deepcopy(payload))
            decision.__dict__["_issued_model_context"] = owner
            decision.__dict__["_standalone_search_binding"] = binding
            decision.__dict__["_standalone_search_phase"] = "bound"
            return binding

    def verify_standalone_search_policy(
        self, *, owner: object, context: ExecutionContext, binding: Any,
        payload: Optional[Dict[str, Any]] = None,
        transition: Optional[str] = None,
    ) -> tuple[Any, Any]:
        """Verify the original grant and optionally claim one execution phase."""
        with self._issued_model_lock:
            bound_owner, decision, plan, meter, scope, committed_payload = binding
            if (
                bound_owner is not owner
                or not isinstance(context, ExecutionContext)
                or decision.__dict__.get("_issued_model_context") is not owner
                or decision.__dict__.get("_standalone_search_binding") is not binding
                or not self._matches_issued_model_claims(decision)
                or not decision.allowed or decision.requires_human_gate
                or plan != decision.__dict__.get("_issued_standalone_search_plan")
                or decision.to_authorized_plan() != plan
                or meter.budget is not plan.budget
                or not meter.retains_initial_budget_limits()
                or context != scope
                or (payload is not None and payload != committed_payload)
            ):
                raise PermissionError("extension_runtime_authority_invalid")
            if transition is not None:
                required = {"claimed": "bound", "started": "claimed"}.get(transition)
                if required is None or payload is None or decision.__dict__.get(
                    "_standalone_search_phase"
                ) != required:
                    raise PermissionError("extension_runtime_authority_invalid")
                decision.__dict__["_standalone_search_phase"] = transition
            return plan, meter

    @staticmethod
    def _respects_issued_provider_scope(
        plan: AuthorizedExecutionPlan, decision: PolicyDecision,
    ) -> bool:
        """Prevent a submitted plan from widening the issuer's provider policy."""
        issued = decision.provider_constraints
        if issued is None:
            return True
        proposed = plan.provider_constraints
        if not isinstance(proposed, dict):
            return False
        eligible = proposed.get("eligible_providers")
        forbidden = proposed.get("forbidden_providers")
        if (
            not isinstance(eligible, (list, tuple, set))
            or not isinstance(forbidden, (list, tuple, set))
            or not all(isinstance(item, str) and item for item in eligible)
            or not all(isinstance(item, str) and item for item in forbidden)
        ):
            return False
        issuer_eligible = set(issued.eligible_providers)
        narrowed_eligible = set(eligible)
        if issuer_eligible and (
            not narrowed_eligible or not narrowed_eligible.issubset(issuer_eligible)
        ):
            return False
        if not set(issued.forbidden_providers).issubset(set(forbidden)):
            return False
        if issued.local_only and proposed.get("local_only") is not True:
            return False
        if not issued.external_allowed and proposed.get("external_allowed") is not False:
            return False
        return True

    def verifies_chat_model_policy(
        self,
        *,
        context: "ChatExecutionContext",
        plan: AuthorizedExecutionPlan,
    ) -> bool:
        """Check actual issuer provenance, original context and budget bounds."""
        binding = context.__dict__.get("_runtime_policy_issuance")
        if not isinstance(binding, tuple) or len(binding) != 2:
            return False
        issuer, decision = binding
        if issuer is not self or not isinstance(decision, PolicyDecision):
            return False
        with self._issued_model_lock:
            if (
                not decision.allowed
                or not self._matches_issued_model_claims(decision)
                or decision.__dict__.get("_issued_model_context") is not context
                or not self._respects_issued_provider_scope(plan, decision)
                or plan.policy_decision_id != decision.decision_id
                or not plan.matches_execution_scope(
                    user_id=context.user_id,
                    tenant_id=context.tenant_id,
                    session_id=context.session_id,
                )
            ):
                return False
            constraints = decision.runtime_constraints
            personal_claim = constraints.get("personal_model_credential")
            proposed_provider = plan.provider_constraints
            has_personal_claim = (
                isinstance(proposed_provider, dict)
                and "personal_model_credential" in proposed_provider
            )
            if personal_claim is None:
                if has_personal_claim or (
                    isinstance(proposed_provider, dict)
                    and "personal_model_credential_revision" in proposed_provider
                ) or (
                    isinstance(plan.allowed_capabilities, (list, tuple, set))
                    and "model.personal_key.execute" in plan.allowed_capabilities
                ):
                    return False
            elif (
                not has_personal_claim
                or proposed_provider != decision.to_authorized_plan().provider_constraints
                or not isinstance(plan.allowed_capabilities, (list, tuple, set))
                or set(plan.allowed_capabilities) != set(decision.allowed_capabilities)
                or plan.topology is not ExecutionTopology.DIRECT
                or plan.degraded_allowed is not False
                or plan.resource_scope or plan.approval_requirements
                or plan.allowed_tools or plan.allowed_plugins or plan.allowed_agents
                or plan.reasoning_modes or plan.workflow_id
                or plan.budget.max_model_calls != 1
                or plan.budget.max_tool_calls != 0 or plan.budget.max_reasoning_steps != 0
            ):
                return False
            if (
                constraints.get("authorized_user_id") != context.user_id
                or constraints.get("authorized_tenant_id") != context.tenant_id
                or constraints.get("authorized_session_id") != context.session_id
                or constraints.get("correlation_id") != context.correlation_id
            ):
                return False
            # Source/revision scope must match the issuer's original decision.
            issued_attachments = constraints.get("attachment_references", [])
            selected_scope = plan.resource_scope.get(
                "attachment_references", []
            ) if isinstance(plan.resource_scope, dict) else None
            if (
                selected_scope != issued_attachments
                or (issued_attachments and "data:read" not in plan.allowed_capabilities)
                or plan.resource_scope.get("document_operation_digest")
                != constraints.get("document_operation_digest")
            ):
                return False
            if constraints.get("document_operation_digest") is not None and (
                set(plan.resource_scope) != {"attachment_references", "document_operation_digest"}
                or not {"content-intelligence", "data:read"}.issubset(plan.allowed_capabilities)
                or set(plan.allowed_plugins) != {"content-intelligence"}
            ):
                return False
            standalone_digest = constraints.get("standalone_task_proposal_digest")
            if plan.resource_scope.get("standalone_task_proposal_digest") != standalone_digest:
                return False
            if standalone_digest is not None and (
                plan.resource_scope != {"standalone_task_proposal_digest": standalone_digest}
                or set(plan.allowed_capabilities) != {"automation.task.save"}
                or plan.topology != ExecutionTopology.DIRECT
                or plan.budget.max_model_calls != 0 or plan.budget.max_tool_calls != 1
                or plan.reasoning_modes or plan.approval_requirements
            ):
                return False
            if "automation.task.propose" in decision.allowed_capabilities and (
                plan.resource_scope or set(plan.allowed_capabilities) != {"automation.task.propose"}
                or plan.topology != ExecutionTopology.DIRECT
                or plan.budget.max_model_calls != 0 or plan.budget.max_tool_calls != 1
                or plan.reasoning_modes or plan.approval_requirements
            ):
                return False
            # A standalone coordinator must not self-issue tool/plugin/agent
            # grants by modifying a serialized plan before first binding.
            # These are the *actual*, issuer-returned allowlists. Empty means
            # deny all members of that category, never unrestricted access.
            for name in ("allowed_tools", "allowed_plugins", "allowed_agents"):
                requested = getattr(plan, name, None)
                issued = constraints.get(name, [])
                if (
                    not isinstance(requested, (list, tuple, set))
                    or not isinstance(issued, (list, tuple, set))
                    or not all(isinstance(item, str) for item in requested)
                    or not all(isinstance(item, str) for item in issued)
                    or not set(requested).issubset(set(issued))
                ):
                    return False
            if (
                not isinstance(plan.allowed_capabilities, (list, tuple, set))
                or not all(
                    isinstance(item, str)
                    for item in plan.allowed_capabilities
                )
                or not set(plan.allowed_capabilities).issubset(
                    set(decision.allowed_capabilities)
                )
            ):
                return False
            # First binding must not add a reasoning mode the issuer denied.
            # Later object-identity/snapshot checks cannot repair a widened
            # plan that was already accepted at initial admission.
            if (
                not isinstance(plan.reasoning_modes, (list, tuple))
                or not all(isinstance(mode, str) for mode in plan.reasoning_modes)
                or not set(plan.reasoning_modes).issubset(
                    set(decision.allowed_reasoning_modes)
                )
            ):
                return False
            quota = constraints.get("max_model_calls")
            tool_quota = constraints.get("max_tool_calls")
            # Do not allow a missing or malformed explicitly issued quota to
            # inherit a constructor default. All remaining budget fields must
            # also be within the issuer's canonical budget at the first bind.
            if (
                type(quota) is not int or quota < 0
                or type(tool_quota) is not int or tool_quota < 0
            ):
                return False
            return decision.to_authorized_plan().budget.allows_budget(plan.budget)

    @staticmethod
    async def authorize_response_feedback_write(
        *, context: "ChatExecutionContext", db_session: Any,
    ) -> None:
        """Authorize owner feedback only; persistence verifies the exact source."""
        await context.revalidate_runtime_feedback_session(db_session=db_session)

    async def authorize_generated_text_write(
        self, *, context: "ChatExecutionContext",
        plan: AuthorizedExecutionPlan, meter: Any,
    ) -> None:
        """Authorize the exact direct-chat execution at its write boundary.

        This is an admission check, not a storage receipt or new execution
        grant. Reuse the issuer, original plan, meter and durable session
        witness. No copied or specialist-derived plan may authorize creation.
        """
        from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

        def authorized() -> bool:
            return (
                isinstance(meter, ExecutionBudgetMeter)
                and context.original_runtime_model_plan(meter) is plan
                and self.verifies_chat_model_policy(context=context, plan=plan)
                and set(plan.allowed_capabilities) == {GENERATED_TEXT_ARTIFACT_CAPABILITY}
                and plan.topology is ExecutionTopology.DIRECT
                and not plan.approval_requirements
                and not plan.allowed_tools
                and not plan.allowed_plugins
                and not plan.allowed_agents
                and not plan.reasoning_modes
            )

        if not authorized():
            raise PermissionError("generated_artifact_authority_denied")
        remaining_ms = await meter.remaining_duration_ms()
        if remaining_ms <= 0:
            raise PermissionError("generated_artifact_deadline")
        async with asyncio.timeout(remaining_ms / 1000):
            await context.revalidate_runtime_artifact_write_session()
        if not authorized() or not await meter.check_duration():
            raise PermissionError("generated_artifact_authority_denied")

    async def authorize_owner_text_transfer(
        self, *, context: "ChatExecutionContext", destination: str, recipe: str,
    ) -> PolicyDecision:
        """Host-only transfer admission; ordinary policy requests cannot issue it."""
        from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

        if (destination, recipe) != ("explorer", "store_only"):
            raise PermissionError("file_upload_destination_denied")
        if self.config.default_level is not RuntimeLevel.FULL:
            raise PermissionError("file_upload_runtime_level_denied")
        await context.revalidate_runtime_artifact_write_session()
        principal = context.require_authenticated_user()
        permissions = sorted(p.value for p in get_rbac_manager().get_user_permissions(principal))
        return await self._evaluate_policy_request(
            PolicyEvaluationRequest(
                user_id=context.user_id, tenant_id=context.tenant_id,
                session_id=context.session_id, correlation_id=context.correlation_id,
                roles=list(principal.roles), permissions=permissions,
                action="plugin_execution", plugin_id="file-upload",
                requested_capabilities=["file-upload", "file_upload.transfer",
                    Permission.DATA_READ.value, Permission.ARTIFACT_CREATE_OWN.value],
                runtime_level=self.config.default_level,
            ),
            owner_upload_context=context,
        )

    async def _evaluate_policy_request(
        self, request: PolicyEvaluationRequest, *,
        owner_upload_context: "ChatExecutionContext | None" = None,
    ) -> PolicyDecision:
        """Evaluate capabilities and reasoning modes as distinct policy domains."""
        decision_id = f"policy-{request.tenant_id}-{request.user_id}-{time.time_ns()}"
        policy_version = "v2"
        evaluated_at = time.time()

        if not request.user_id or not request.tenant_id:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.MISSING_IDENTITY],
                denied_capabilities=["all"],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                evaluated_at=evaluated_at,
            )

        # Search semantic extraction requires executed-revision qualification.
        # An ordinary (even admin or mixed) request cannot issue that grant.
        if (is_search_semantic_extraction_claim(request.action)
                or any(is_search_semantic_extraction_claim(capability)
                       for capability in request.requested_capabilities)):
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=[SEARCH_SEMANTIC_EXTRACTION_CAPABILITY],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # KKNOW-01B.25D.3R: Generic policy evaluation cannot establish a
        # trusted calibration extraction, pinned prompt, or source-bound grant.
        # Reserve the complete namespace before ordinary capability admission,
        # including admin claims and mixed requests. No positive grant path
        # is available until the isolated qualification handoff is proven.
        if (_is_calibration_annotation_claim(request.action)
                or any(_is_calibration_annotation_claim(capability)
                       for capability in request.requested_capabilities)):
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=[_CALIBRATION_ANNOTATION_NAMESPACE],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # An ordinary PolicyEvaluationRequest is not a trusted plugin
        # lifecycle approval. Roles, permissions and capability identifiers in
        # this input may originate from ingress. Until the separate, server-
        # bound revision-fenced lifecycle grant is implemented, fail closed.
        # Do not infer authority from admin roles, plugin name or chat prose.
        lifecycle_requested = (
            isinstance(request.action, str)
            and request.action.startswith("plugin.lifecycle.")
        ) or any(
            isinstance(capability, str)
            and capability.startswith("plugin.lifecycle.")
            for capability in request.requested_capabilities
        )
        if lifecycle_requested:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=[
                    cap
                    for cap in request.requested_capabilities
                    if isinstance(cap, str) and cap.startswith("plugin.lifecycle.")
                ] or [str(request.action)],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                requires_human_gate=True,
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # WS-04A9E: An ordinary policy evaluation is not evidence of an
        # author's explicit, source-scoped consent. RuntimePolicy must deny
        # both mutations even when roles/permissions/capabilities from the
        # request claim authorization. Only a future host-owned authenticated
        # approval flow may bind a separate non-forgeable issuance decision.
        document_consent_prefix = "writing_style.document_consent."
        document_consent_requested = (
            isinstance(request.action, str)
            and request.action.startswith(document_consent_prefix)
        ) or any(
            isinstance(capability, str)
            and capability.startswith(document_consent_prefix)
            for capability in request.requested_capabilities
        )
        if document_consent_requested:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=[
                    capability
                    for capability in request.requested_capabilities
                    if isinstance(capability, str)
                    and capability.startswith(document_consent_prefix)
                ] or [str(request.action)],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                requires_human_gate=True,
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # The host-only Identity Vault resolver requires an exact personal
        # credential execution grant. A general PolicyEvaluationRequest is
        # intentionally NOT that trusted grant source: its capability list,
        # permissions and provider choices can originate at ingress. A later
        # runtime-owned admission step must verify the credential, model and
        # authenticated principal before minting the exact execution grant.
        if any(
            isinstance(value, str) and (
                value.strip().lower() == "model.personal_key"
                or value.strip().lower().startswith("model.personal_key.")
            )
            for value in [request.action, *request.requested_capabilities]
        ):
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=["model.personal_key.execute"],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # Transport side effects must never be granted simply because the
        # caller requested a capability or named an installed plugin.
        # Only trusted ingress-authenticated permission context may authorize
        # these high-impact channel actions. Transport adapters cannot supply
        # that context and RuntimePolicy remains the single decision owner.
        requested_channel_actions = {
            capability for capability in request.requested_capabilities
            if isinstance(capability, str) and capability.startswith("channel.")
        }
        missing_channel_permissions = requested_channel_actions.difference(
            request.permissions
        )
        if missing_channel_permissions:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=sorted(missing_channel_permissions),
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                risk_level="high",
                evaluated_at=evaluated_at,
            )

        # Card Studio draft actions are governed by the existing RBAC manager.
        # The requested capability is never itself a grant. This evaluator
        # receives a server-verified principal only from the runtime service.
        requested_card_actions = sorted({
            capability for capability in request.requested_capabilities
            if isinstance(capability, str) and capability.startswith("card_studio.")
        })
        if requested_card_actions:
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            required_permissions = {
                "card_studio.read": Permission.CARD_STUDIO_READ,
                "card_studio.write": Permission.CARD_STUDIO_WRITE,
            }
            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            manager = get_rbac_manager()
            denied = [
                action for action in requested_card_actions
                if action not in required_permissions
                or not manager.has_permission(principal, required_permissions[action])
            ]
            if denied:
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=denied,
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        # Generated artifacts are a dedicated direct-chat operation. Asking
        # for a capability or possessing read access must not confer write
        # authority. Actual principal/session verification at dispatch remains
        # mandatory even after this issuer decision.
        artifact_requested = (
            request.action == GENERATED_TEXT_ARTIFACT_CAPABILITY
            or GENERATED_TEXT_ARTIFACT_CAPABILITY in request.requested_capabilities
        )
        if artifact_requested:
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            manager = get_rbac_manager()
            topology = request.execution_topology
            if (
                request.action != GENERATED_TEXT_ARTIFACT_CAPABILITY
                or set(request.requested_capabilities) != {GENERATED_TEXT_ARTIFACT_CAPABILITY}
                or request.attachment_references
                or not request.session_id
                or not request.correlation_id
                or request.runtime_level is not RuntimeLevel.FULL
                or type(request.max_model_calls) is not int
                or request.max_model_calls < 1
                or request.requested_reasoning_modes
                or request.tool_id or request.plugin_id or request.extension_id
                or any(topology.get(key) for key in (
                    "tool_requirements", "plugin_candidates", "requested_agents",
                    "workflow_id", "agent_delegation", "requires_human_gate",
                    "requires_resumability", "requires_parallel_execution",
                    "graph_required",
                ))
                or not manager.has_permission(principal, Permission.DATA_READ)
                or not manager.has_permission(principal, Permission.ARTIFACT_CREATE_OWN)
            ):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=[GENERATED_TEXT_ARTIFACT_CAPABILITY],
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        # Freeze the exact selected sources in the issuer's authorization.
        # Client-provided reference IDs never confer read rights by themselves.
        if request.attachment_references:
            from ai_karen_engine.services.database.repositories.conversation_repository import (
                validate_draft_attachment_references,
            )

            try:
                authorized_attachments = validate_draft_attachment_references(
                    request.attachment_references
                )
            except ValueError:
                authorized_attachments = []
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            if (
                not authorized_attachments
                or "data:read" not in request.requested_capabilities
                or not get_rbac_manager().has_permission(principal, Permission.DATA_READ)
            ):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=["data:read"],
                    evaluated_at=evaluated_at,
                )
        else:
            authorized_attachments = []

        # A scoped document operation is a distinct, explicit read-only grant.
        # Do not infer it from attachments, plugin hints or a generic chat action.
        document_digest = None
        document_requested = (
            request.document_operation is not None
            or request.action == "content-intelligence"
            or bool(authorized_attachments) and (
                "content-intelligence" in request.requested_capabilities
                or "content-intelligence" in (request.execution_topology.get("plugin_candidates") or [])
                or request.plugin_id == "content-intelligence"
                or request.extension_id == "content-intelligence"
            )
        )
        if document_requested:
            from ai_karen_engine.core.runtime.document_operation_contract import (
                runtime_content_operation_digest,
            )

            try:
                topology = request.execution_topology
                if (
                    not authorized_attachments
                    or request.action != "content-intelligence"
                    or set(request.requested_capabilities) != {"content-intelligence", "data:read"}
                    or topology.get("plugin_candidates") != ["content-intelligence"]
                    or request.resource_scope is not None
                    or request.tool_id or request.plugin_id or request.extension_id
                    or not request.session_id or not request.correlation_id
                    or request.runtime_level is not RuntimeLevel.FULL
                    or type(request.max_model_calls) is not int or request.max_model_calls != 0
                    or request.requested_reasoning_modes
                    or any(topology.get(key) for key in (
                        "tool_requirements", "requested_agents", "workflow_id",
                        "agent_delegation", "requires_human_gate", "graph_required",
                        "requires_resumability", "requires_parallel_execution",
                    ))
                ):
                    raise PermissionError("document_operation_not_authorized")
                document_digest = runtime_content_operation_digest(
                    authorized_attachments, request.document_operation,
                )
            except (PermissionError, ValueError, TypeError):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.RESOURCE_SCOPE_DENIED],
                    denied_capabilities=["content-intelligence"],
                    evaluated_at=evaluated_at,
                )

        # Generic policy requests cannot authorize File Upload writes.
        # Only the authenticated host transfer admission requests this action.
        upload_actions = {
            capability for capability in request.requested_capabilities
            if isinstance(capability, str) and capability.startswith("file_upload.")
        }
        if request.plugin_id == "file-upload" or request.extension_id == "file-upload" or upload_actions:
            from ai_karen_engine.auth.rbac_middleware import Permission

            required = {Permission.DATA_READ.value, Permission.ARTIFACT_CREATE_OWN.value}
            action = "file_upload.discover"
            if owner_upload_context is not None:
                action = "file_upload.transfer"
                if (
                    request.user_id != owner_upload_context.user_id
                    or request.tenant_id != owner_upload_context.tenant_id
                    or request.session_id != owner_upload_context.session_id
                    or self.config.default_level is not RuntimeLevel.FULL
                ):
                    raise PermissionError("file_upload_identity_changed")
            if (
                request.plugin_id != "file-upload" or request.action != "plugin_execution"
                or set(request.requested_capabilities) != {"file-upload", action, *required}
                or not required.issubset(request.permissions)
                or request.tool_id or request.extension_id
            ):
                return PolicyDecision(
                    decision_id=decision_id, policy_version=policy_version, allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=list(request.requested_capabilities),
                    evaluated_at=evaluated_at,
                )

        # Explorer mutations are owner-only and must not inherit broad data
        # write/delete authority. Unknown future actions default to denial.
        explorer_actions = {
            capability for capability in request.requested_capabilities
            if isinstance(capability, str) and capability.startswith("file_explorer.")
        }
        if explorer_actions:
            from ai_karen_engine.auth.rbac_middleware import (
                FILE_EXPLORER_MUTATION_PERMISSIONS, Permission,
            )

            scope = request.resource_scope
            allowed = (
                len(explorer_actions) == 1
                and request.plugin_id == "file-explorer"
                and request.action == "plugin_execution"
                and isinstance(scope, dict)
                and scope.get("operation") in explorer_actions
                and Permission.DATA_READ.value in request.permissions
                and all(
                    action in FILE_EXPLORER_MUTATION_PERMISSIONS
                    and FILE_EXPLORER_MUTATION_PERMISSIONS[action].value in request.permissions
                    and FILE_EXPLORER_MUTATION_PERMISSIONS[action].value in request.requested_capabilities
                    for action in explorer_actions
                )
            )
            if not allowed:
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=sorted(explorer_actions),
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        # Planner reads expose tenant-private commitments. Requested capability
        # alone never grants access, even for a read-only presentation.
        if "planner.read" in request.requested_capabilities:
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            planner_read_allowed = get_rbac_manager().has_permission(
                principal, Permission.PLANNER_READ,
            )
        else:
            planner_read_allowed = True
        if not planner_read_allowed:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=["planner.read"],
                denied_reasoning_modes=list(request.requested_reasoning_modes),
                evaluated_at=evaluated_at,
            )

        # Personal planner mutations require their own explicit write
        # entitlement. A CORTEX capability request is not an RBAC grant.
        # Service-level authorization and the runtime action attestation
        # remain independent, mandatory checks at execution time.
        requested_planner_mutations = sorted(
            capability
            for capability in request.requested_capabilities
            if capability in {"planner.create", "planner.update"}
        )
        if requested_planner_mutations:
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            if not get_rbac_manager().has_permission(
                principal, Permission.PLANNER_WRITE,
            ):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=requested_planner_mutations,
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        # Saving a task definition is distinct from scheduling or running it.
        # This entitlement alone is not confirmation, agent admission, or an
        # execution grant; those boundaries remain the runtime caller's job.
        standalone_digest = request.standalone_task_proposal_digest
        if (
            {"automation.task.save", "automation.task.propose"}.intersection(request.requested_capabilities)
            or request.action in {"automation.task.save", "automation.task.propose"} or standalone_digest is not None
        ):
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            if (
                request.action not in {"automation.task.save", "automation.task.propose"}
                or set(request.requested_capabilities) != {request.action}
                or (request.action == "automation.task.save" and (
                    not isinstance(standalone_digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", standalone_digest)
                ))
                or (request.action == "automation.task.propose" and standalone_digest is not None)
                or request.attachment_references or request.document_operation
                or request.resource_scope is not None
                or request.max_model_calls != 0 or request.requested_reasoning_modes
                or request.tool_id or request.plugin_id or request.extension_id
                or any(request.execution_topology.get(key) for key in (
                    "tool_requirements", "plugin_candidates", "requested_agents",
                    "requires_human_gate", "graph_required", "requires_parallel_execution",
                    "requires_resumability", "workflow_id", "agent_delegation",
                ))
                or not get_rbac_manager().has_permission(
                    principal, Permission.TASK_DEFINITION_CREATE_OWN,
                )
            ):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=list(request.requested_capabilities),
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        # An authenticated conversation cannot grant itself recurring-task
        # write authority merely by requesting the capability. The canonical
        # scheduler RBAC entitlement applies equally to chat and HTTP callers.
        if "automation.create" in request.requested_capabilities:
            from ai_karen_engine.auth.models import UserData
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            principal = UserData(
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                roles=list(request.roles),
                permissions=list(request.permissions),
            )
            if not get_rbac_manager().has_permission(
                principal, Permission.SCHEDULER_WRITE,
            ):
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                    denied_capabilities=["automation.create"],
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        forbidden = set(request.forbidden_capabilities)
        for cap in request.requested_capabilities:
            if cap in forbidden:
                return PolicyDecision(
                    decision_id=decision_id,
                    policy_version=policy_version,
                    allowed=False,
                    reason_codes=[PolicyReasonCode.CAPABILITY_CONFLICT],
                    denied_capabilities=list(forbidden),
                    denied_reasoning_modes=list(request.requested_reasoning_modes),
                    evaluated_at=evaluated_at,
                )

        topology_tools = request.execution_topology.get("tool_requirements", []) or []
        if not isinstance(topology_tools, list):
            topology_tools = []
        topology_plugins = request.execution_topology.get("plugin_candidates", []) or []
        if not isinstance(topology_plugins, list):
            topology_plugins = []
        topology_agents = request.execution_topology.get("requested_agents", []) or []
        if not isinstance(topology_agents, list):
            topology_agents = []

        risk_score = float(request.risk_signals.get("score", 0.0) or 0.0)
        risk_categories = request.risk_signals.get("categories", []) or []
        if "credential_access" in risk_categories or "production_impact" in risk_categories:
            risk_score = max(risk_score, 0.7)
        if "destructive_action" in risk_categories:
            risk_score = max(risk_score, 0.5)

        risk_level = "low"
        if risk_score >= 0.8:
            risk_level = "critical"
        elif risk_score >= 0.5:
            risk_level = "high"
        elif risk_score >= 0.2:
            risk_level = "medium"

        reasoning_policy: ReasoningModePolicyResult = authorize_reasoning_modes(
            request.requested_reasoning_modes,
            runtime_level=request.runtime_level,
            risk_level=risk_level,
            max_model_calls=request.max_model_calls,
        )
        reasoning_denial_reasons = {
            mode: list(reasons)
            for mode, reasons in reasoning_policy.denial_reasons.items()
        }

        if risk_score >= 0.8 and "admin" not in request.permissions:
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.INSUFFICIENT_PERMISSION],
                denied_capabilities=["admin", "write", "delete"],
                allowed_reasoning_modes=[],
                denied_reasoning_modes=list(reasoning_policy.requested_modes),
                reasoning_denial_reasons=reasoning_denial_reasons,
                requires_human_gate=True,
                risk_level=risk_level,
                evaluated_at=evaluated_at,
            )

        if (
            (request.tool_id or topology_tools)
            and "admin" not in request.permissions
            and risk_score >= 0.5
        ):
            return PolicyDecision(
                decision_id=decision_id,
                policy_version=policy_version,
                allowed=False,
                reason_codes=[PolicyReasonCode.TOOL_RISK_DENIED],
                denied_capabilities=list(forbidden | {"admin", "write", "delete"}),
                allowed_reasoning_modes=[],
                denied_reasoning_modes=list(reasoning_policy.requested_modes),
                reasoning_denial_reasons=reasoning_denial_reasons,
                risk_level=risk_level,
                evaluated_at=evaluated_at,
            )

        allowed_plugins: List[str] = []
        plugin_candidates = [request.plugin_id, request.extension_id, *topology_plugins]
        for candidate in plugin_candidates:
            normalized = str(candidate or "").strip()
            if normalized and normalized not in allowed_plugins:
                allowed_plugins.append(normalized)

        allowed_tools: List[str] = []
        tool_candidates = [request.tool_id, *topology_tools]
        for candidate in tool_candidates:
            normalized = str(candidate or "").strip()
            if normalized and normalized not in allowed_tools:
                allowed_tools.append(normalized)

        # Candidate IDs are advisory, never permission grants. A caller can
        # request delegation, but only separately verified runtime authority
        # may populate AuthorizedExecutionPlan.allowed_agents.
        allowed_agents: List[str] = []

        runtime_constraints = self._build_runtime_constraints(request.runtime_level)
        requested_steps = request.execution_topology.get("max_steps", 10)
        runtime_constraints.update(
            {
                "reasoning_modes": list(reasoning_policy.allowed_modes),
                "reasoning_required": bool(reasoning_policy.allowed_modes),
                "max_model_calls": max(0, int(request.max_model_calls)),
                # Chat already uses a count-derived allowance; standalone
                # policy requests retain the canonical ExecutionBudget default.
                "max_tool_calls": (
                    chat_tool_call_limit(topology_tools)
                    if "tool_requirements" in request.execution_topology
                    else ExecutionBudget().max_tool_calls
                ),
                "max_reasoning_steps": (
                    requested_steps
                    if type(requested_steps) is int and requested_steps >= 0 else 0
                ),
                "workflow_id": request.execution_topology.get("workflow_id"),
                "agent_delegation": bool(
                    request.execution_topology.get("agent_delegation", False)
                ),
                "allowed_plugins": allowed_plugins,
                "allowed_tools": allowed_tools,
                "allowed_agents": allowed_agents,
                "attachment_references": [
                    dict(item) for item in authorized_attachments
                ],
                "authorized_user_id": request.user_id,
                "authorized_tenant_id": request.tenant_id,
                "authorized_session_id": request.session_id,
                "correlation_id": request.correlation_id,
            }
        )

        if document_digest is not None:
            runtime_constraints["document_operation_digest"] = document_digest
            runtime_constraints["max_tool_calls"] = 1

        if standalone_digest is not None:
            runtime_constraints["standalone_task_proposal_digest"] = standalone_digest
        if request.action in {"automation.task.save", "automation.task.propose"}:
            runtime_constraints["max_tool_calls"] = 1

        reason_codes = [PolicyReasonCode.POLICY_CHECK_PASSED]
        if reasoning_policy.denied_modes:
            reason_codes.append(PolicyReasonCode.REASONING_MODE_RESTRICTED)

        return PolicyDecision(
            decision_id=decision_id,
            policy_version=policy_version,
            allowed=True,
            reason_codes=reason_codes,
            allowed_capabilities=list(request.requested_capabilities),
            denied_capabilities=list(forbidden),
            allowed_reasoning_modes=list(reasoning_policy.allowed_modes),
            denied_reasoning_modes=list(reasoning_policy.denied_modes),
            reasoning_denial_reasons=reasoning_denial_reasons,
            runtime_constraints=runtime_constraints,
            resource_scope=request.resource_scope,
            provider_constraints=request.provider_constraints,
            risk_level=risk_level,
            evaluated_at=evaluated_at,
        )

    async def check_routing_policy(
        self, state: Dict[str, Any], provider_selection: Dict[str, Any]
    ) -> PolicyCheckResult:
        if not self.config.enable_routing_restrictions:
            return PolicyCheckResult(True, "Routing restrictions disabled")

        current_level = self._get_runtime_level(state)
        provider = provider_selection.get("provider")
        model = provider_selection.get("model")
        provider_constraints = self._resolve_provider_constraints(state)

        if current_level == RuntimeLevel.EMERGENCY:
            allowed_providers = provider_constraints.eligible_providers or ["local"]
            if provider not in allowed_providers:
                return PolicyCheckResult(
                    False,
                    f"Provider '{provider}' not allowed in {current_level.value} mode",
                    "critical",
                )
        elif current_level == RuntimeLevel.SAFE:
            trusted_providers = provider_constraints.eligible_providers or ["local"]
            if provider not in trusted_providers:
                return PolicyCheckResult(
                    False,
                    f"Provider '{provider}' not trusted in {current_level.value} mode",
                    "high",
                )
        elif current_level == RuntimeLevel.REDUCED:
            complex_models = provider_constraints.resource_constraints.get(
                "reduced_complex_models", []
            )
            if model and model in complex_models:
                return PolicyCheckResult(
                    False,
                    f"Complex models not allowed in {current_level.value} mode",
                    "medium",
                )

        return PolicyCheckResult(True, "Routing policy check passed")

    async def check_execution_policy(
        self, state: Dict[str, Any], execution_plan: Dict[str, Any]
    ) -> PolicyCheckResult:
        if not self.config.enable_execution_constraints:
            return PolicyCheckResult(True, "Execution constraints disabled")

        current_level = self._get_runtime_level(state)
        requested_capabilities = execution_plan.get("requested_capabilities", [])
        forbidden_capabilities = execution_plan.get("forbidden_capabilities", [])

        forbidden = set(forbidden_capabilities)
        for cap in requested_capabilities:
            if cap in forbidden:
                return PolicyCheckResult(
                    False,
                    f"Required capability '{cap}' is forbidden",
                    "high",
                )

        restricted_capabilities = self._resolve_restricted_capabilities(
            current_level, state
        )
        for cap in requested_capabilities:
            if cap in restricted_capabilities:
                return PolicyCheckResult(
                    False,
                    f"Capability '{cap}' not available in {current_level.value} mode",
                    "high",
                )

        tools_required = execution_plan.get("tool_requirements", []) or execution_plan.get(
            "tools_required", []
        )
        if tools_required:
            tool_check = await self._check_tool_availability(
                tools_required, current_level, state
            )
            if not tool_check.allowed:
                return tool_check

        return PolicyCheckResult(True, "Execution policy check passed")

    async def check_response_policy(
        self, state: Dict[str, Any], response_content: str
    ) -> PolicyCheckResult:
        if not self.config.enable_safety_overrides:
            return PolicyCheckResult(True, "Safety overrides disabled")

        current_level = self._get_runtime_level(state)
        if current_level == RuntimeLevel.EMERGENCY and len(response_content) > 500:
            return PolicyCheckResult(
                False, "Response too long for emergency mode", "critical"
            )
        return PolicyCheckResult(True, "Response policy check passed")

    async def enforce_runtime_level_transition(
        self, current_level: RuntimeLevel, target_level: RuntimeLevel
    ) -> PolicyCheckResult:
        if target_level not in self.level_transitions.get(current_level, []):
            return PolicyCheckResult(
                False,
                f"Cannot transition from {current_level.value} to {target_level.value}",
                "critical",
            )
        return PolicyCheckResult(True, "Runtime level transition allowed")

    def _get_runtime_level(self, state: Dict[str, Any]) -> RuntimeLevel:
        level_str = state.get("runtime_level", self.config.default_level.value)
        try:
            return RuntimeLevel(level_str)
        except ValueError:
            logger.warning("Invalid runtime level '%s', using default", level_str)
            return self.config.default_level

    async def _check_tool_availability(
        self,
        tools: List[str],
        runtime_level: RuntimeLevel,
        state: Dict[str, Any],
    ) -> PolicyCheckResult:
        tool_restrictions = {
            RuntimeLevel.FULL: [],
            RuntimeLevel.REDUCED: ["file_access", "system_command"],
            RuntimeLevel.SAFE: ["file_access", "system_command", "code_execution"],
            RuntimeLevel.EMERGENCY: [
                "file_access",
                "system_command",
                "code_execution",
                "network_access",
            ],
        }
        state_restrictions = state.get("runtime_constraints", {}).get(
            "allowed_tool_types", []
        )
        if state_restrictions and "all" not in state_restrictions:
            combined_restrictions = set(tool_restrictions.get(runtime_level, [])) | {
                tool
                for tool in [
                    "file_access",
                    "system_command",
                    "code_execution",
                    "network_access",
                    "web_search",
                ]
                if tool not in state_restrictions
            }
        else:
            combined_restrictions = set(tool_restrictions.get(runtime_level, []))

        for tool in tools:
            if tool in combined_restrictions:
                return PolicyCheckResult(
                    False,
                    f"Tool '{tool}' not available in {runtime_level.value} mode",
                    "high",
                )
        return PolicyCheckResult(True, "Tool availability check passed")

    def _resolve_restricted_capabilities(
        self, runtime_level: RuntimeLevel, state: Dict[str, Any]
    ) -> List[str]:
        capability_restrictions = {
            RuntimeLevel.FULL: [],
            RuntimeLevel.REDUCED: ["admin", "delete", "write"],
            RuntimeLevel.SAFE: ["admin", "delete", "write", "network_access"],
            RuntimeLevel.EMERGENCY: [
                "admin",
                "delete",
                "write",
                "network_access",
                "code_execution",
            ],
        }
        state_restrictions = state.get("runtime_constraints", {}).get(
            "allowed_capabilities", []
        )
        if state_restrictions:
            return [
                cap
                for cap in capability_restrictions.get(runtime_level, [])
                if cap not in state_restrictions
            ]
        return capability_restrictions.get(runtime_level, [])

    def _resolve_provider_constraints(self, state: Dict[str, Any]) -> ProviderConstraints:
        raw = state.get("provider_constraints", {})
        if isinstance(raw, ProviderConstraints):
            return raw
        if not isinstance(raw, dict):
            return ProviderConstraints()

        eligible = (
            raw.get("emergency_allowed_providers")
            or raw.get("safe_trusted_providers")
            or raw.get("eligible_providers")
            or []
        )
        forbidden = raw.get("forbidden_providers", [])
        local_only = raw.get("local_only", False)
        external_allowed = raw.get("external_allowed", True)
        cap_restrictions = raw.get("capability_restrictions") or raw.get(
            "allowed_capabilities"
        ) or []
        res_constraints = raw.get("resource_constraints", {})

        return ProviderConstraints(
            eligible_providers=list(eligible),
            forbidden_providers=list(forbidden),
            local_only=bool(local_only),
            external_allowed=bool(external_allowed),
            capability_restrictions=list(cap_restrictions),
            resource_constraints=(
                dict(res_constraints) if isinstance(res_constraints, dict) else {}
            ),
        )

    def _build_runtime_constraints(self, runtime_level: RuntimeLevel) -> Dict[str, Any]:
        constraints = {
            RuntimeLevel.FULL: {
                "streaming_enabled": True,
                "max_response_length": 100000,
                "enable_tool_execution": True,
                "allowed_tool_types": ["all"],
            },
            RuntimeLevel.REDUCED: {
                "streaming_enabled": True,
                "max_response_length": 5000,
                "enable_tool_execution": True,
                "allowed_tool_types": [
                    "basic_search",
                    "information_retrieval",
                    "text_analysis",
                ],
            },
            RuntimeLevel.SAFE: {
                "streaming_enabled": False,
                "max_response_length": 2000,
                "enable_tool_execution": True,
                "allowed_tool_types": ["basic_search", "information_retrieval"],
            },
            RuntimeLevel.EMERGENCY: {
                "streaming_enabled": False,
                "max_response_length": 500,
                "enable_tool_execution": False,
                "allowed_tool_types": [],
            },
        }
        return constraints.get(runtime_level, constraints[RuntimeLevel.FULL])

    def apply_runtime_constraints(self, state: Dict[str, Any]) -> Dict[str, Any]:
        current_level = self._get_runtime_level(state)
        state["runtime_constraints"] = self._build_runtime_constraints(current_level)
        state["runtime_constraints"]["level"] = current_level.value
        state["runtime_constraints"]["applied_at"] = state.get("timestamp")
        state["runtime_constraints"]["effective_immediately"] = True
        return state
