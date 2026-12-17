from __future__ import annotations

"""Runtime-owned cognitive decision, evidence, and authorization lifecycle.

The lifecycle keeps authorities separate:

1. CORTEX Stage 1 produces preliminary cognition and typed context needs.
2. RuntimePolicy authorizes governed evidence access.
3. Runtime resolves authorized evidence through canonical domain authorities.
4. CORTEX Stage 2 refines cognition from the typed resolved context.
5. RuntimePolicy authorizes the final execution request.
6. ChatRuntime executes the resulting decision and consumes the same evidence.

CORTEX never performs retrieval. Runtime evidence resolution delegates memory
selection exclusively to MemoryRuntimeManager -> NeuroRecall.
"""

import logging
from dataclasses import replace
from typing import Optional

from ai_karen_engine.config.runtime import get_runtime_settings
from ai_karen_engine.core.cognitive.state import (
    CognitiveState,
    ContextSnapshot,
    MetaSnapshot,
    PolicySnapshot,
)
from ai_karen_engine.core.context.contracts import CognitiveContext, ContextRequirements
from ai_karen_engine.core.cortex.context_stages import (
    build_context_requirements,
    finalize_decision_with_context,
    scoped_authorized_evidence_ids,
    scoped_conflict_evidence_ids,
)
from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.cortex.routing_intents import (
    ATTACHED_DOCUMENT_INTENT, parse_attached_document_command,
)
from ai_karen_engine.core.cortex.memory_formation import request_memory_formation
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionRequest, PersonalModelAdmissionDenied
from ai_karen_engine.core.runtime.policy.runtime_policy import chat_tool_call_limit
from ai_karen_engine.core.runtime.evidence_resolver import RuntimeEvidenceResolver
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
    RiskLevel,
    RuntimeExecutionMode,
)
from ai_karen_engine.core.runtime.policy import (
    PolicyDecision,
    PolicyEvaluationRequest,
    RuntimeLevel,
    RuntimePolicyEnforcer,
)


logger = logging.getLogger(__name__)


class RuntimeDecisionPipeline:
    """Coordinate two-stage cognition, governed evidence, and RuntimePolicy."""

    def __init__(
        self,
        *,
        cortex: Optional[CortexExecutionDecider] = None,
        policy: Optional[RuntimePolicyEnforcer] = None,
        evidence_resolver: Optional[RuntimeEvidenceResolver] = None,
    ) -> None:
        self._cortex = cortex or CortexExecutionDecider()
        self._policy = policy or RuntimePolicyEnforcer()
        self._evidence_resolver = evidence_resolver or RuntimeEvidenceResolver()

    @property
    def cortex(self) -> CortexExecutionDecider:
        return self._cortex

    @property
    def policy(self) -> RuntimePolicyEnforcer:
        return self._policy

    @property
    def evidence_resolver(self) -> RuntimeEvidenceResolver:
        return self._evidence_resolver

    async def decide(self, request: ChatExecutionRequest) -> ExecutionDecision:
        self._validate_connection_selection(request)
        preliminary = await self._cortex.decide(request)
        if request.model_connection_scope == "personal":
            # Personal qualification is direct chat only. Do not automatically
            # request memory formation, and deny explicit cognitive memory
            # access before resolving evidence (not after a private read).
            if (
                preliminary.memory_recall_required
                or preliminary.memory_write_allowed
                or preliminary.policy_constraints.get("memory_write_requested")
                or {"memory.read", "memory.write"}.intersection(preliminary.required_capabilities)
            ):
                raise PersonalModelAdmissionDenied("personal_model_chat_admission_denied")
        else:
            preliminary = request_memory_formation(request, preliminary)
        requirements = build_context_requirements(request, preliminary)
        cognitive_context = await self._authorize_context(
            request,
            preliminary,
            requirements,
        )
        cognitive_context = await self._evidence_resolver.resolve(
            request,
            cognitive_context,
        )
        if (
            request.model_connection_scope == "personal"
            and request.admitted_model_selection() is not None
            and (
                "conversation" not in cognitive_context.authorized_sources
                or "conversation" in cognitive_context.denied_sources
                or "conversation" in cognitive_context.unresolved_sources
                or cognitive_context.metadata.get("conversation_history_status") not in {"loaded", "empty"}
            )
        ):
            # A durable personal turn must not silently degrade to unverified
            # or ingress-only conversation context after denied/failed reads.
            raise PersonalModelAdmissionDenied("personal_model_chat_admission_denied")
        cognitive = finalize_decision_with_context(preliminary, cognitive_context)
        cognitive = self._recommend_workload_duration(request, cognitive)
        policy = await self._evaluate_execution_policy(request, cognitive)
        # Only the actual issuer-returned, authorized PolicyDecision can pin
        # execution provenance to the original authenticated request context.
        # This witness is never included in ExecutionDecision metadata.
        if policy.allowed and request.context.authenticated_user is not None:
            # A non-executing diagnostics probe has no authenticated ingress
            # principal and cannot mint model execution authority.
            self._policy.bind_chat_model_policy(
                context=request.context,
                decision=policy,
            )
        authorized_decision = self._apply_execution_policy(cognitive, policy)
        # A CORTEX-originated value cannot supply a trusted policy proof.
        constraints = dict(authorized_decision.policy_constraints)
        constraints.pop("response_strategy_policy_probe", None)
        constraints.pop("verification_alternative_readiness", None)
        if (
            request.model_connection_scope != "personal"
            and get_runtime_settings().features.enable_verification_strategy_policy_probe
        ):
            direct_plan = (
                policy.allowed
                and authorized_decision.intent not in {"automation.task.save", "automation.task.propose"}
                and authorized_decision.topology == ExecutionTopology.DIRECT
                and not authorized_decision.reasoning_modes
                and not authorized_decision.requires_human_gate
                and not authorized_decision.tool_requirements
                and not authorized_decision.plugin_candidates
                and not authorized_decision.requires_agent_delegation
                and not authorized_decision.requires_parallel_execution
                and not authorized_decision.requires_resumability
                and not scoped_conflict_evidence_ids(cognitive_context)
            )
            if direct_plan:
                try:
                    permission = await self._policy.probe_optional_verification(
                        self._build_execution_policy_request(request, cognitive),
                        policy,
                        direct_plan_authorized=True,
                    )
                except Exception as exc:
                    # Optional research evidence must not interrupt an
                    # already authorized chat execution or create fake proof.
                    logger.warning(
                        "response_strategy_policy_probe_failed",
                        extra={
                            "error_type": type(exc).__name__,
                            "policy_decision_id": policy.decision_id,
                            "correlation_id": request.context.correlation_id,
                        },
                    )
                else:
                    constraints["response_strategy_policy_probe"] = (
                        permission.to_metadata()
                    )
                    try:
                        from ai_karen_engine.core.runtime.reasoning_bridge import (
                            get_runtime_reasoning_bridge,
                        )

                        readiness = (
                            get_runtime_reasoning_bridge()
                            .inspect_optional_verification_readiness(
                                permission=permission,
                                decision=authorized_decision,
                                preferred_provider=request.preferred_provider,
                                preferred_model=request.preferred_model,
                            )
                        )
                    except Exception as exc:
                        # Research diagnostics are never an execution grant.
                        # Failure leaves the chosen, authorized reply intact.
                        logger.warning(
                            "verification_alternative_readiness_probe_failed",
                            extra={
                                "error_type": type(exc).__name__,
                                "policy_decision_id": policy.decision_id,
                                "correlation_id": request.context.correlation_id,
                            },
                        )
                    else:
                        constraints["verification_alternative_readiness"] = (
                            readiness.to_metadata()
                        )
        authorized_decision = replace(
            authorized_decision, policy_constraints=constraints,
        )
        return replace(
            authorized_decision,
            cognitive_state=self._project_cognitive_state(
                request,
                authorized_decision,
                cognitive_context,
            ),
        )

    @staticmethod
    def _project_cognitive_state(
        request: ChatExecutionRequest,
        decision: ExecutionDecision,
        cognitive_context: CognitiveContext,
    ) -> CognitiveState:
        """Project typed, scoped cognitive evidence after the final policy gate.

        This is a request-scoped projection, not a memory store or an extra
        cognitive executive. Untested numeric calibration is never asserted.
        """
        ctx = request.context
        conflict_ids = scoped_conflict_evidence_ids(cognitive_context)
        return CognitiveState(
            state_id=f"cognitive-{cognitive_context.context_id}",
            request_id=ctx.request_id or cognitive_context.request_id,
            correlation_id=ctx.correlation_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            session_id=ctx.session_id,
            conversation_id=ctx.conversation_id,
            context=ContextSnapshot(
                plan_id=cognitive_context.context_id,
                selected_count=len(scoped_authorized_evidence_ids(cognitive_context)),
                policy_version=cognitive_context.policy_version or decision.policy_version,
                metadata={
                    "authorized_sources": list(cognitive_context.authorized_sources),
                    "denied_sources": list(cognitive_context.denied_sources),
                    "unresolved_sources": list(cognitive_context.unresolved_sources),
                },
            ),
            meta=MetaSnapshot(
                assessment_id=f"meta-{cognitive_context.context_id}",
                status="conflicted" if conflict_ids else "unassessed",
                reason_codes=(
                    ["source_reported_evidence_conflict"] if conflict_ids else []
                ),
                recommended_actions=(
                    ["verify_conflicting_evidence"] if conflict_ids else []
                ),
                metadata={
                    "calibration_status": "not_evaluated",
                    "confidence_status": "unverified",
                    "evidence_conflict_ids": conflict_ids,
                    "verification_authorized": (
                        "verification" in decision.reasoning_modes
                    ),
                },
            ),
            policy=PolicySnapshot(
                policy_id=decision.policy_decision_id or "",
                tenant_id=ctx.tenant_id,
                allowed_behaviors=list(decision.required_capabilities),
                blocked_behaviors=list(decision.forbidden_capabilities),
                approval_required=decision.requires_human_gate,
                policy_version=decision.policy_version,
                metadata={
                    "reason_codes": list(decision.policy_reason_codes),
                    "allowed_reasoning_modes": list(decision.reasoning_modes),
                },
            ),
            policy_version=decision.policy_version,
            metadata={
                "epistemic_status": (
                    "source_conflict_requires_verification"
                    if conflict_ids else "not_assessed"
                ),
                "assessment_method": "authorized_source_conflict_projection_v1",
                "verified_cognitive_improvement": False,
            },
        )

    async def _authorize_context(
        self,
        request: ChatExecutionRequest,
        preliminary: ExecutionDecision,
        requirements: ContextRequirements,
    ) -> CognitiveContext:
        ctx = request.context

        if not requirements.requirements:
            return CognitiveContext(
                context_id=f"context-{ctx.correlation_id}",
                request_id=ctx.request_id or "",
                correlation_id=ctx.correlation_id,
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                requirements=requirements,
                metadata={"authorization_status": "not_required"},
            )

        policy_request = PolicyEvaluationRequest(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            session_id=getattr(ctx, "session_id", None),
            correlation_id=getattr(ctx, "correlation_id", None),
            roles=list(ctx.roles or []),
            permissions=list(ctx.permissions or []),
            action="context.resolve",
            requested_capabilities=requirements.requested_capabilities,
            forbidden_capabilities=list(preliminary.forbidden_capabilities),
            requested_reasoning_modes=[],
            max_model_calls=0,
            risk_signals=dict(
                preliminary.policy_constraints.get("risk_signals", {}) or {}
            ),
            runtime_level=self._runtime_level_for(preliminary.risk_level),
            environment="production",
            execution_topology={
                "context_sources": [
                    requirement.source.value
                    for requirement in requirements.requirements
                ],
                "context_required_sources": [
                    requirement.source.value
                    for requirement in requirements.requirements
                    if requirement.required
                ],
            },
        )
        policy = await self._policy.evaluate(policy_request)

        allowed_capabilities = set(policy.allowed_capabilities) if policy.allowed else set()
        authorized_sources: list[str] = []
        denied_sources: list[str] = []

        for requirement in requirements.requirements:
            target = (
                authorized_sources
                if requirement.capability in allowed_capabilities
                else denied_sources
            )
            if requirement.source.value not in target:
                target.append(requirement.source.value)

        return CognitiveContext(
            context_id=f"context-{ctx.correlation_id}",
            request_id=ctx.request_id or "",
            correlation_id=ctx.correlation_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            requirements=requirements,
            authorized_sources=authorized_sources,
            denied_sources=denied_sources,
            unresolved_sources=list(authorized_sources),
            policy_decision_id=policy.decision_id,
            policy_version=policy.policy_version,
            metadata={
                "authorization_status": "allowed" if policy.allowed else "denied",
                "policy_reason_codes": [code.value for code in policy.reason_codes],
            },
        )

    @staticmethod
    def _recommend_workload_duration(
        request: ChatExecutionRequest, cognitive: ExecutionDecision,
    ) -> ExecutionDecision:
        """Consume Model Runtime evidence before issuing the single policy grant.

        This first slice handles explicit shared-local ordinary chat targets.
        It never performs model discovery, a probe, or an additional inference.
        Missing or unsuitable evidence preserves the original recommendation.
        """
        from ai_karen_engine.core.expression.settings import (
            get_expression_settings, resolve_default_execution_budget_ms,
        )
        # Discard any cognitive/client-shaped copy of this operational evidence.
        constraints = dict(cognitive.policy_constraints or {})
        constraints.pop("workload_duration_recommendation", None)
        cognitive = replace(cognitive, policy_constraints=constraints)
        if not (
            request.model_connection_scope == "shared"
            and get_expression_settings().policies.adaptive_timeout_enabled is True
            and cognitive.intent == "general_assist"
            and cognitive.topology == ExecutionTopology.DIRECT
            and cognitive.risk_level == RiskLevel.LOW
            and cognitive.max_model_calls > 0
            and not cognitive.reasoning_modes
            and not cognitive.requires_human_gate
            and not cognitive.tool_requirements
            and not cognitive.plugin_candidates
            and not cognitive.requires_agent_delegation
            and not cognitive.requires_parallel_execution
            and not cognitive.requires_resumability
            and not cognitive.workflow_id
            and not request.attachment_references
            and "time_budget_ms" not in (request.metadata or {})
            and cognitive.time_budget_ms == resolve_default_execution_budget_ms()
            and request.preferred_provider and request.preferred_model
            and request.context.authenticated_user is not None
        ):
            return cognitive
        try:
            from ai_karen_engine.core.model_runtime.provider_registry_service import (
                get_provider_registry_service,
            )
            from ai_karen_engine.core.model_runtime.workload_latency import message_content_bytes

            ctx = request.context
            ctx.require_authenticated_user()
            config = get_runtime_settings().llm
            requested = (
                request.max_tokens if request.max_tokens is not None
                else config.chat_default_max_output_tokens
            )
            if type(requested) is not int or requested <= 0:
                return cognitive
            output_limit = min(requested, config.max_tokens, request.max_tokens or 4096)
            input_bytes = message_content_bytes(request.messages)
            if not input_bytes:
                return cognitive
            recommendation = get_provider_registry_service().recommend_workload_duration(
                tenant_id=ctx.tenant_id, user_id=ctx.user_id, request_id=ctx.request_id,
                provider_id=request.preferred_provider, model_id=request.preferred_model,
                transport="sse" if request.stream else "text",
                input_bytes=input_bytes, output_limit=output_limit,
                baseline_ms=cognitive.time_budget_ms,
            )
            if recommendation is None:
                return cognitive
            constraints["workload_duration_recommendation"] = {
                "source": recommendation.source,
                "sample_count": recommendation.sample_count,
                "baseline_ms": cognitive.time_budget_ms,
                "recommended_ms": recommendation.duration_ms,
                "estimated_transport_ms": recommendation.estimated_transport_ms,
                "transport_cap_limited": recommendation.transport_cap_limited,
            }
            logger.info("runtime_workload_duration_recommended", extra={
                "correlation_id": ctx.correlation_id,
                **constraints["workload_duration_recommendation"],
            })
            return replace(
                cognitive, time_budget_ms=recommendation.duration_ms,
                policy_constraints=constraints,
            )
        except Exception as exc:
            logger.warning("runtime_workload_duration_unavailable", extra={
                "error_type": type(exc).__name__,
            })
            return cognitive

    def _build_execution_policy_request(
        self,
        request: ChatExecutionRequest,
        cognitive: ExecutionDecision,
    ) -> PolicyEvaluationRequest:
        """Single request-construction owner for selected and shadow checks."""
        from ai_karen_engine.core.runtime.automation_receipt_contract import (
            STANDALONE_TASK_SAVE_CAPABILITY, validated_standalone_confirmation,
        )

        ctx = request.context
        binding = (
            validated_standalone_confirmation(request)
            if cognitive.intent == STANDALONE_TASK_SAVE_CAPABILITY else None
        )
        requested_agents = [
            str(agent_id).strip()
            for agent_id in list(request.metadata.get("requested_agents") or [])
            if str(agent_id).strip()
        ]
        return PolicyEvaluationRequest(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            session_id=getattr(ctx, "session_id", None),
            correlation_id=getattr(ctx, "correlation_id", None),
            roles=list(ctx.roles or []),
            permissions=list(ctx.permissions or []),
            action=cognitive.intent or "general_assist",
            standalone_task_proposal_digest=binding["proposal_digest"] if binding else None,
            attachment_references=[dict(item) for item in request.attachment_references],
            document_operation=(
                parse_attached_document_command(
                    next((item.get("content") for item in reversed(request.messages)
                          if item.get("role") == "user"), None),
                    request.attachment_references,
                ) if cognitive.intent == ATTACHED_DOCUMENT_INTENT else None
            ),
            requested_capabilities=list(dict.fromkeys([
                *cognitive.required_capabilities,
                *(["data:read"] if request.attachment_references else []),
            ])),
            forbidden_capabilities=list(cognitive.forbidden_capabilities),
            requested_reasoning_modes=list(cognitive.reasoning_modes),
            max_model_calls=cognitive.max_model_calls,
            requested_duration_ms=cognitive.time_budget_ms,
            risk_signals=dict(
                cognitive.policy_constraints.get("risk_signals", {}) or {}
            ),
            runtime_level=self._runtime_level_for(cognitive.risk_level),
            tool_id=(
                cognitive.tool_requirements[0]
                if cognitive.tool_requirements else None
            ),
            environment="production",
            execution_topology={
                "tool_requirements": list(cognitive.tool_requirements),
                "plugin_candidates": list(cognitive.plugin_candidates),
                "requested_agents": requested_agents,
                "requires_human_gate": cognitive.requires_human_gate,
                "graph_required": cognitive.is_graph_required,
                "requires_parallel_execution": cognitive.requires_parallel_execution,
                "requires_resumability": cognitive.requires_resumability,
                "reasoning_modes": list(cognitive.reasoning_modes),
                "max_model_calls": cognitive.max_model_calls,
                "max_steps": cognitive.max_steps,
                "workflow_id": cognitive.workflow_id,
                "agent_delegation": cognitive.requires_agent_delegation,
            },
        )

    @staticmethod
    def _validate_connection_selection(request: ChatExecutionRequest) -> None:
        request.admitted_model_selection()
        scope = request.model_connection_scope
        if scope == "shared":
            return
        from ai_karen_engine.core.expression.settings import (
            get_expression_settings, personal_model_external_policy_allowed,
        )

        if (
            scope != "personal"
            or not personal_model_external_policy_allowed(get_expression_settings().policies)
            or request.search_retrieval_options is not None
            or request.attachment_references
            or request.context.has_runtime_attachment_scope()
            or request.metadata.get("approval_id")
            or any(
                not isinstance(value, str) or not value or value != value.strip()
                or value.casefold() == "auto"
                or len(value) > limit or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
                for value, limit in ((request.preferred_provider, 100), (request.preferred_model, 200))
            )
        ):
            raise PersonalModelAdmissionDenied("personal_model_chat_admission_denied")

    async def _evaluate_execution_policy(
        self,
        request: ChatExecutionRequest,
        cognitive: ExecutionDecision,
    ) -> PolicyDecision:
        self._validate_connection_selection(request)
        policy_request = self._build_execution_policy_request(request, cognitive)
        if request.model_connection_scope == "personal":
            if (
                cognitive.topology is not ExecutionTopology.DIRECT
                or cognitive.execution_mode is not RuntimeExecutionMode.DIRECT
                or cognitive.memory_write_allowed
                or cognitive.policy_constraints.get("memory_write_requested")
            ):
                raise PersonalModelAdmissionDenied("personal_model_chat_admission_denied")
            try:
                selection = request.admitted_model_selection()
                return await self._policy.evaluate_personal_model_chat(
                    context=request.context, request=policy_request,
                    provider_id=request.preferred_provider, model_id=request.preferred_model,
                    **({"expected_credential_id": selection.credential_id}
                       if selection is not None else {}),
                )
            except Exception:
                # No generic evaluator, approval or shared credential fallback
                # after denial, unavailable Vault, or an ambiguous candidate.
                raise PersonalModelAdmissionDenied("personal_model_chat_admission_denied") from None
        return await self._policy.evaluate(policy_request)

    def _apply_execution_policy(
        self,
        cognitive: ExecutionDecision,
        policy: PolicyDecision,
    ) -> ExecutionDecision:
        if not policy.allowed:
            return replace(
                cognitive,
                execution_mode=RuntimeExecutionMode.DEGRADED,
                graph_required=False,
                topology=ExecutionTopology.DIRECT,
                reasoning_modes=[],
                memory_recall_required=False,
                memory_write_allowed=False,
                tool_requirements=[],
                plugin_candidates=[],
                required_capabilities=[],
                forbidden_capabilities=list(policy.denied_capabilities),
                requires_human_gate=True,
                max_steps=0,
                max_model_calls=0,
                time_budget_ms=0,
                token_budget=0,
                policy_decision_id=policy.decision_id,
                policy_version=policy.policy_version,
                policy_reason_codes=[code.value for code in policy.reason_codes],
                reason_codes=["policy_denied", *cognitive.reason_codes],
                policy_constraints={
                    **cognitive.policy_constraints,
                    "allowed_tools": [],
                    "allowed_plugins": [],
                    "allowed_agents": [],
                    "allowed_reasoning_modes": [],
                    "denied_reasoning_modes": list(policy.denied_reasoning_modes),
                    "reasoning_denial_reasons": dict(policy.reasoning_denial_reasons),
                },
            )

        authorized_budget = policy.authorized_budget()
        allowed_modes = list(policy.allowed_reasoning_modes)
        requested_modes = list(cognitive.reasoning_modes)
        memory_write_requested = bool(
            cognitive.policy_constraints.get("memory_write_requested", False)
        )
        allowed_capabilities = list(policy.allowed_capabilities)
        memory_write_allowed = (
            memory_write_requested
            and "memory.write" in cognitive.required_capabilities
            and "memory.write" in allowed_capabilities
        )

        topology = cognitive.topology
        graph_required = cognitive.graph_required
        execution_mode = cognitive.execution_mode

        if (
            requested_modes
            and not allowed_modes
            and topology == ExecutionTopology.REASONING
        ):
            topology = (
                ExecutionTopology.WORKFLOW
                if cognitive.workflow_id or cognitive.requires_agent_delegation
                else ExecutionTopology.DIRECT
            )
            graph_required = topology in {
                ExecutionTopology.WORKFLOW,
                ExecutionTopology.MULTI_AGENT,
            }
            execution_mode = (
                RuntimeExecutionMode.GRAPH
                if graph_required
                else RuntimeExecutionMode.DIRECT
            )

        return replace(
            cognitive,
            execution_mode=execution_mode,
            graph_required=graph_required,
            topology=topology,
            reasoning_modes=allowed_modes,
            memory_write_allowed=memory_write_allowed,
            time_budget_ms=min(cognitive.time_budget_ms, authorized_budget.max_duration_ms),
            max_steps=min(cognitive.max_steps, authorized_budget.max_reasoning_steps),
            max_model_calls=min(cognitive.max_model_calls, authorized_budget.max_model_calls),
            required_capabilities=allowed_capabilities,
            forbidden_capabilities=list(
                dict.fromkeys(
                    [
                        *cognitive.forbidden_capabilities,
                        *policy.denied_capabilities,
                    ]
                )
            ),
            policy_decision_id=policy.decision_id,
            policy_version=policy.policy_version,
            policy_reason_codes=[code.value for code in policy.reason_codes],
            policy_constraints={
                **cognitive.policy_constraints,
                "memory_write_authorized": memory_write_allowed,
                "max_duration_ms": authorized_budget.max_duration_ms,
                "max_output_tokens": authorized_budget.max_output_tokens,
                "max_tool_calls": policy.runtime_constraints.get(
                    "max_tool_calls", chat_tool_call_limit(cognitive.tool_requirements),
                ),
                "requested_reasoning_modes": requested_modes,
                "allowed_reasoning_modes": allowed_modes,
                "denied_reasoning_modes": list(policy.denied_reasoning_modes),
                "reasoning_denial_reasons": dict(policy.reasoning_denial_reasons),
                "allowed_tools": list(
                    policy.runtime_constraints.get("allowed_tools") or []
                ),
                "allowed_plugins": list(
                    policy.runtime_constraints.get("allowed_plugins") or []
                ),
                "allowed_agents": list(
                    policy.runtime_constraints.get("allowed_agents") or []
                ),
                "attachment_references": [
                    dict(item) for item in
                    (policy.runtime_constraints.get("attachment_references") or [])
                ],
                # Only the policy issuer may populate this commitment.
                "document_operation_digest": policy.runtime_constraints.get("document_operation_digest"),
                "standalone_task_proposal_digest": policy.runtime_constraints.get("standalone_task_proposal_digest"),
            },
        )

    @staticmethod
    def _runtime_level_for(risk_level: RiskLevel) -> RuntimeLevel:
        mapping = {
            RiskLevel.LOW: RuntimeLevel.FULL,
            RiskLevel.MEDIUM: RuntimeLevel.REDUCED,
            RiskLevel.HIGH: RuntimeLevel.SAFE,
            RiskLevel.CRITICAL: RuntimeLevel.EMERGENCY,
        }
        return mapping.get(risk_level, RuntimeLevel.FULL)


__all__ = ["RuntimeDecisionPipeline"]
