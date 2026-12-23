from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from ai_karen_engine.core.expression.settings import (
    resolve_default_execution_budget_ms,
    resolve_effective_execution_budget_ms,
)
from ai_karen_engine.core.intelligence import get_intelligence_runtime
from ai_karen_engine.core.cortex.routing_intents import (
    GENERATED_TEXT_ARTIFACT_CAPABILITY,
    ATTACHED_DOCUMENT_INTENT,
    parse_attached_document_command,
    parse_owner_generated_text_request,
    parse_research_handoff_question,
    resolve_capability_decision,
    resolve_search_mode,
)
from ai_karen_engine.core.reasoning.contracts import normalize_reasoning_modes
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
    RiskLevel,
    RuntimeExecutionMode,
)

logger = logging.getLogger(__name__)

_FORCE_GRAPH_ENV = "KARI_RUNTIME_FORCE_GRAPH"
_SOFT_REASONING_MAX_MODEL_CALLS = 30
_ANALYTICAL_REASONING_CUES = (
    "analyze",
    "analyse",
    "compare",
    "contrast",
    "evaluate",
    "prove",
    "verify",
    "debug",
    "diagnose",
    "architect",
    "tradeoff",
    "trade-off",
    "calculate",
    "solve",
    "derive",
    "explain why",
    "step by step",
    "step-by-step",
    "strategy",
    "critique",
    "audit",
    "optimize",
    "refactor",
)


class CortexExecutionDecider:
    """Canonical cognitive executive for KAREN.

    CORTEX decides what the request appears to need. It does not authorize the
    decision and it never executes providers, tools, plugins, memory, graphs, or
    persistence. RuntimePolicy is invoked by Runtime after this decision returns.

    The returned ``ExecutionDecision`` therefore represents requested cognitive
    intent. Policy-owned fields remain empty/false until Runtime authorizes them.
    """

    def __init__(self, *, force_graph: Optional[bool] = None):
        self._force_graph = (
            force_graph
            if force_graph is not None
            else os.environ.get(_FORCE_GRAPH_ENV, "false").lower()
            in ("1", "true", "yes")
        )
        self._intelligence = get_intelligence_runtime()

    async def decide(self, request: ChatExecutionRequest) -> ExecutionDecision:
        meta = request.metadata or {}
        ctx = request.context
        reason_codes: List[str] = []

        latest_user = next(
            (item.get("content") for item in reversed(request.messages)
             if item.get("role") == "user"),
            None,
        )
        from ai_karen_engine.core.runtime.automation_receipt_contract import (
            STANDALONE_TASK_SAVE_CAPABILITY, STANDALONE_TASK_PROPOSE_CAPABILITY,
            validated_standalone_confirmation,
        )
        from ai_karen_engine.core.cortex.routing_intents import is_standalone_task_proposal_request

        confirmed = getattr(request, "standalone_task_confirmation", None) is not None
        if confirmed or is_standalone_task_proposal_request(latest_user):
            capability = STANDALONE_TASK_SAVE_CAPABILITY if confirmed else STANDALONE_TASK_PROPOSE_CAPABILITY
            # Internal continuation only; a keyword or metadata cannot select
            # this mutation. CORTEX recommends a route, never a grant.
            incompatible = self._force_graph or any(meta.get(key) for key in (
                "graph_required", "force_graph", "workflow_required", "agent_delegation",
                "tool_requirements", "plugin_candidates", "required_capabilities",
                "requested_agents", "reasoning_modes", "memory_recall_required",
                "memory_write_requested", "requires_resumability",
                "requires_parallel_execution", "workflow_id", "requires_human_gate",
                "approval_id", "clarification_effective_query",
            ))
            forbidden = list(meta.get("forbidden_capabilities") or [])
            if (
                incompatible
                or getattr(request, "attachment_references", None)
                or getattr(request, "search_retrieval_options", None) is not None
                or (confirmed and validated_standalone_confirmation(request) is None)
            ):
                forbidden.append(capability)
            return ExecutionDecision(
                intent=capability, intent_confidence=1.0,
                required_capabilities=[capability],
                forbidden_capabilities=list(dict.fromkeys(forbidden)),
                max_model_calls=0, max_steps=1,
                reason_codes=["attested_standalone_task_confirmation" if confirmed
                              else "explicit_standalone_task_authoring"],
                policy_constraints={
                    "direct_capability": True, "memory_write_requested": False,
                    "memory_write_denied": True,
                },
            )
        document_command = parse_attached_document_command(
            latest_user, request.attachment_references,
        )
        if document_command is not None:
            # Search arguments are inert private data, not an ML intent prompt.
            # This exact route cannot inherit incidental tools or memory hints.
            incompatible = self._force_graph or any(meta.get(key) for key in (
                "graph_required", "force_graph", "workflow_required", "agent_delegation",
                "tool_requirements", "plugin_candidates", "required_capabilities",
                "requested_agents", "reasoning_modes", "memory_recall_required",
                "memory_write_requested", "requires_resumability",
                "requires_parallel_execution", "workflow_id", "requires_human_gate",
                "approval_id", "clarification_effective_query",
            )) or getattr(request, "search_retrieval_options", None) is not None or (
                meta.get("original_user_input") not in (None, latest_user)
                or getattr(request, "research_continuation_question", None) is not None
            )
            forbidden = list(meta.get("forbidden_capabilities") or [])
            if incompatible:
                forbidden.append(ATTACHED_DOCUMENT_INTENT)
            return ExecutionDecision(
                intent=ATTACHED_DOCUMENT_INTENT,
                intent_confidence=1.0,
                required_capabilities=[ATTACHED_DOCUMENT_INTENT, "data:read"],
                forbidden_capabilities=list(dict.fromkeys(forbidden)),
                plugin_candidates=[ATTACHED_DOCUMENT_INTENT],
                max_model_calls=0,
                max_steps=1,
                reason_codes=["explicit_attached_document_operation"],
                policy_constraints={
                    "direct_capability": True,
                    "memory_write_requested": False,
                    "memory_write_denied": True,
                },
            )
        explicit_artifact = parse_owner_generated_text_request(latest_user) is not None
        user_content = (
            latest_user if explicit_artifact else
            str(meta.get("clarification_effective_query") or self._extract_user_content(request.messages))
        )
        has_search_options = getattr(request, "search_retrieval_options", None) is not None
        routing_text = user_content
        research_continuation = getattr(request, "research_continuation_question", None)
        analysis = await self._analyze_request(
            routing_text, ctx, has_search_options=has_search_options,
            **({"research_continuation": True} if research_continuation is not None else {}),
            messages=list(request.messages or []),
        )
        if research_continuation is not None:
            reason_codes.append(
                "research_continuation" if research_continuation
                else "research_continuation_retrieval_contract_unverified"
            )
        handoff_question = parse_research_handoff_question(routing_text)
        if handoff_question is not None:
            user_content = handoff_question
        if explicit_artifact:
            # Keep observed risk and explicit graph/approval restrictions.
            # Incidental ML tools, workflow and recall hints are not consent.
            risk = self._assess_risk_level(analysis)
            requires_human_gate = bool(analysis.get("requires_human_gate")) or risk in (
                RiskLevel.HIGH, RiskLevel.CRITICAL,
            )
            graph_required = bool(
                self._force_graph or meta.get("graph_required") or meta.get("force_graph")
                or meta.get("workflow_required") or meta.get("agent_delegation")
                or requires_human_gate
            )
            forbidden = list(dict.fromkeys([
                *(analysis.get("forbidden_capabilities") or []),
                *(meta.get("forbidden_capabilities") or []),
            ]))
            if (
                meta.get("original_user_input") not in (None, latest_user)
                or has_search_options
                or meta.get("tool_requirements") or meta.get("plugin_candidates")
                or meta.get("required_capabilities") or meta.get("requested_agents")
                or meta.get("reasoning_modes")
                or meta.get("memory_recall_required") or meta.get("memory_write_requested")
                or meta.get("requires_resumability") or meta.get("requires_parallel_execution")
                or meta.get("workflow_id") or meta.get("requires_human_gate")
            ):
                forbidden.append(GENERATED_TEXT_ARTIFACT_CAPABILITY)
            return ExecutionDecision(
                intent=GENERATED_TEXT_ARTIFACT_CAPABILITY,
                intent_confidence=1.0,
                risk_level=risk,
                graph_required=graph_required,
                requires_human_gate=requires_human_gate,
                requires_agent_delegation=bool(meta.get("agent_delegation")),
                required_capabilities=[GENERATED_TEXT_ARTIFACT_CAPABILITY],
                forbidden_capabilities=list(dict.fromkeys(forbidden)),
                max_model_calls=min(1, int(meta.get("max_model_calls", 1))),
                max_steps=int(meta.get("max_steps", analysis.get("max_steps", 10))),
                time_budget_ms=resolve_effective_execution_budget_ms(
                    meta["time_budget_ms"]
                    if "time_budget_ms" in meta
                    else analysis.get("time_budget_ms")
                ),
                token_budget=int(meta.get("token_budget", analysis.get("token_budget", 4096))),
                reason_codes=["explicit_owner_text_creation"],
                policy_constraints={
                    "memory_write_requested": False,
                    "memory_write_denied": True,
                    "risk_signals": dict(analysis.get("risk_signals") or {}),
                },
            )

        explicit_graph = bool(meta.get("graph_required") or meta.get("force_graph"))
        if explicit_graph:
            reason_codes.append("explicit_graph_request")

        topology_triggers = self._evaluate_topology_triggers(analysis)
        graph_required = explicit_graph or bool(topology_triggers)
        reason_codes.extend(topology_triggers)

        tool_requirements = analysis.get("tool_requirements", []) or list(
            meta.get("tool_requirements") or []
        )
        plugin_candidates = analysis.get("plugin_candidates", []) or list(
            meta.get("plugin_candidates") or []
        )
        required_capabilities = analysis.get("required_capabilities", []) or list(
            meta.get("required_capabilities") or []
        )
        forbidden_capabilities = analysis.get("forbidden_capabilities", []) or list(
            meta.get("forbidden_capabilities") or []
        )

        # Caller metadata and ML hints cannot widen an exact owner-code read
        # into filesystem access, shell execution, arbitrary plugins or agents.
        # Keep explicit graph/human policy gates: they may deny the direct read.
        artifact_view = analysis.get("intent") == "artifact.code.read"
        if artifact_view:
            tool_requirements = []
            plugin_candidates = []
            required_capabilities = ["artifact.code.read"]
        if analysis.get("intent") == "runtime.inspect":
            # Introspection has no delegated tools or plugin execution.
            # Only RuntimePolicy may authorize its one read-only capability.
            tool_requirements = []
            plugin_candidates = []
            required_capabilities = ["runtime.inspect"]
            analysis["agent_delegation"] = False
            analysis["workflow_required"] = False


        if meta.get("agent_delegation"):
            analysis["agent_delegation"] = True
        if meta.get("workflow_required"):
            analysis["workflow_required"] = True

        if tool_requirements or plugin_candidates:
            if analysis.get("direct_capability", False):
                reason_codes.append("direct_capability_request")
            else:
                graph_required = True
                reason_codes.append("tool_or_plugin_requirements")
        if analysis.get("workflow_required") or analysis.get("agent_delegation"):
            graph_required = True
            reason_codes.append("workflow_capability")

        risk_level = self._assess_risk_level(analysis)
        requires_human_gate = bool(analysis.get("requires_human_gate", False)) or risk_level in (
            RiskLevel.HIGH,
            RiskLevel.CRITICAL,
        )
        requires_resumability = bool(analysis.get("requires_resumability", False))
        requires_parallel_execution = bool(
            analysis.get("requires_parallel_execution", False)
        )
        requires_agent_delegation = bool(analysis.get("agent_delegation", False))

        if requires_human_gate:
            graph_required = True
            reason_codes.append("human_gate_recommended")
        if requires_agent_delegation:
            graph_required = True
            reason_codes.append("agent_delegation_required")

        # CORTEX owns the requested recall decision; the runtime still
        # authorizes any access through policy and tenant-scoped memory.
        # A live weather request without a named place needs user context,
        # regardless of whether Intelligence supplied a memory hint.
        capability_route = analysis.get("capability_decision")
        needs_location_recall = (
            analysis.get("intent") == "search.weather"
            and "location.current" in getattr(capability_route, "missing_requirements", ())
        )
        from ai_karen_engine.core.memory.signals.semantic_classifier import (
            is_personal_memory_recall_query,
        )
        from ai_karen_engine.core.intelligence.profile_attribute import (
            referenced_profile_attribute,
            is_profile_summary_request,
            is_profile_summary_followup,
            requested_profile_query,
            negated_state_continuation_attribute,
        )
        profile_query = requested_profile_query(user_content)
        # KCOG-CTX-02 correction: the canonical structured ProfileQueryIntent
        # is authoritative for predicate, qualifiers and unsupported
        # historical/scope semantics. The contextual interpretation extends
        # that contract — it is consumed only when the structured resolution
        # has no explicit attribute, and a restricted question (historical /
        # unresolved scope) is never silently resolved into a current/global
        # attribute by the contextual path.
        interpretation_attribute = analysis.get("requested_profile_attribute")
        if profile_query.attribute is not None:
            # Structured resolution is authoritative: attribute, qualifiers
            # and unsupported-context restrictions all flow from here.
            resolved_discourse_attribute = profile_query.attribute
        elif profile_query.unsupported_context is not None:
            # Defensive: a restricted question must not fall through to a
            # contextual resolution that strips the restriction.
            resolved_discourse_attribute = None
        elif interpretation_attribute is not None:
            # Contextual reference only when explicit structured resolution
            # is absent and the question carries no unsupported-context
            # restriction.
            resolved_discourse_attribute = interpretation_attribute
        else:
            resolved_discourse_attribute = referenced_profile_attribute(
                user_content, request.messages
            )
        # KCOG-CTX-04: a negated-state continuation ("Not anymore.") bound to
        # the immediately preceding user turn rejects that attribute's current
        # value. It is a denial, not an affirmative recall request: it must
        # never resolve into repeating the stale fact, carries no replacement
        # value, and requests no memory retrieval. The check runs on the
        # canonical profile-attribute contract directly so the degraded
        # Intelligence fallback is covered too.
        negated_correction_attribute = negated_state_continuation_attribute(
            user_content, request.messages
        )
        personal_recall_query = (
            getattr(capability_route, "intent", None) != "artifact.code.read"
            and (
                is_personal_memory_recall_query(user_content)
                or resolved_discourse_attribute is not None
                or is_profile_summary_followup(user_content, request.messages)
            )
        )
        memory_recall_required = not artifact_view and bool(
            analysis.get("memory_recall_required", False)
            or meta.get("memory_recall_required", False)
            or needs_location_recall
            or personal_recall_query
        )
        if negated_correction_attribute is not None:
            # KCOG-CTX-04: acknowledging a denied value reads no evidence.
            # No retrieval runs for this turn — nothing is read, nothing is
            # asserted from saved memories, and nothing is mutated.
            memory_recall_required = False
        if personal_recall_query:
            if negated_correction_attribute is None:
                # KCOG-CTX-04: a negated-state correction is not an explicit
                # recall request; only an affirmative personal recall turn
                # carries this reason code.
                reason_codes.append("explicit_personal_memory_recall")
            # Explicit user-profile recall wins over an unrelated ML intent label.
            # This only routes recall; RuntimePolicy still owns authorization.
            # For negated-state corrections the label routes the deterministic
            # correction acknowledgment, never affirmative evidence.
            analysis["intent"] = "memory.recall"
            analysis["intent_confidence"] = 0.0
        memory_write_requested = bool(
            analysis.get("memory_write_requested", False)
            or meta.get("memory_write_requested", False)
        )
        from ai_karen_engine.core.memory.signals.semantic_classifier import (
            is_explicit_memory_save_request,
        )
        memory_write_requested = memory_write_requested or is_explicit_memory_save_request(user_content)
        if analysis.get("memory_write_denied", False):
            memory_write_requested = False
        if artifact_view or negated_correction_attribute is not None:
            memory_write_requested = False

        memory_scope = (
            "user" if (needs_location_recall or personal_recall_query) else str(
                analysis.get("memory_scope", meta.get("memory_scope", "session"))
            )
        )
        memory_top_k = int(
            analysis.get("memory_top_k", meta.get("memory_top_k", 10))
        )
        memory_classes = list(analysis.get("memory_classes", []))

        max_steps = int(meta.get("max_steps", analysis.get("max_steps", 10)))
        time_budget_ms = resolve_effective_execution_budget_ms(
            meta["time_budget_ms"]
            if "time_budget_ms" in meta
            else analysis.get("time_budget_ms")
        )
        token_budget = int(
            meta.get("token_budget", analysis.get("token_budget", 4096))
        )
        reasoning_depth = str(
            meta.get("reasoning_depth", analysis.get("reasoning_depth", "standard"))
        )
        raw_reasoning_modes = (
            analysis.get("reasoning_modes") or meta.get("reasoning_modes") or []
        )
        if isinstance(raw_reasoning_modes, str):
            raw_reasoning_modes = [raw_reasoning_modes]
        reasoning_modes = normalize_reasoning_modes(list(raw_reasoning_modes))
        if artifact_view:
            reasoning_modes = []
            reasoning_depth = "standard"
        if (
            not artifact_view
            and (reasoning_depth == "deep" or analysis.get("reasoning_required"))
            and not reasoning_modes
        ):
            # Depth/effort alone never establishes a causal-identification
            # request. Preserve explicit Intelligence/CORTEX modes above;
            # otherwise use a conservative, noncausal reasoning preflight.
            # RuntimePolicy still decides whether either mode may execute.
            reasoning_modes = normalize_reasoning_modes(
                ["verification", "metacognition"]
            )
            reason_codes.append("generic_reasoning_modes_noncausal")

        inferred_model_calls = int(analysis.get("max_model_calls", max_steps))
        if "soft_exploration" in reasoning_modes:
            inferred_model_calls = max(
                inferred_model_calls,
                _SOFT_REASONING_MAX_MODEL_CALLS,
            )
        max_model_calls = int(meta.get("max_model_calls", inferred_model_calls))

        requested_capabilities = list(required_capabilities)
        if negated_correction_attribute is not None:
            # An unresolved denial supplies no replacement value. A stale
            # analysis/metadata write hint must not turn acknowledgment into
            # a durable mutation. RuntimePolicy still owns authorization.
            requested_capabilities = [
                cap for cap in requested_capabilities if cap != "memory.write"
            ]
            forbidden_capabilities = list(dict.fromkeys([*forbidden_capabilities, "memory.write"]))
        if memory_write_requested and "memory.write" not in requested_capabilities:
            requested_capabilities.append("memory.write")

        if self._force_graph:
            graph_required = True
            reason_codes.append("force_graph_override")

        # A single authorized live-data lookup cannot be replaced by an
        # incidental reasoning recommendation from Intelligence. Preserve
        # explicit workflows, human approvals, and all graph requirements.
        # A verified research continuation may request a bounded assessment
        # after retrieval and synthesis. This is a mode recommendation, not a
        # graph or authorization. Preserve the caller's existing call ceiling.
        research_assessment_requested = (
            bool(research_continuation)
            and analysis.get("intent") == "search.general"
            and analysis.get("direct_capability", False)
            and not graph_required
            and not requires_human_gate
            and not requires_agent_delegation
            and risk_level in {RiskLevel.LOW, RiskLevel.MEDIUM}
            and max_model_calls >= 2
            and max_steps >= 1
        )
        if analysis.get("direct_capability", False) and not graph_required:
            if reasoning_modes:
                reason_codes.append("direct_live_capability_over_incidental_reasoning")
            reasoning_modes = ["verification"] if research_assessment_requested else []
            if research_assessment_requested:
                reason_codes.append("research_post_generation_assessment_requested")

        execution_mode = (
            RuntimeExecutionMode.GRAPH
            if graph_required
            else RuntimeExecutionMode.DIRECT
        )

        topology = ExecutionTopology.DIRECT
        if requires_agent_delegation:
            topology = ExecutionTopology.MULTI_AGENT
        elif reasoning_modes and not research_assessment_requested:
            topology = ExecutionTopology.REASONING
        elif graph_required:
            topology = ExecutionTopology.WORKFLOW

        policy_constraints = dict(meta.get("policy_constraints") or {})
        policy_constraints.pop("personal_evidence_attribute", None)
        policy_constraints.pop("personal_evidence_query_scope", None)
        policy_constraints.pop("personal_evidence_query_issue", None)
        # A generic ML memory.recall label is NOT an explicit request to
        # repeat a personal biography. Strip any client-supplied claim, then
        # let the canonical intelligence grammar attest only a current-turn
        # broad profile question. Follow-ups without a named predicate remain
        # eligible for authorized memory and ordinary model synthesis.
        policy_constraints.pop("personal_evidence_identity_summary_requested", None)
        policy_constraints.pop("personal_evidence_expansion_requested", None)
        from ai_karen_engine.core.intelligence.profile_attribute import (
            is_profile_summary_expansion_followup,
        )
        if is_profile_summary_expansion_followup(user_content, request.messages):
            policy_constraints["personal_evidence_expansion_requested"] = True
            memory_recall_required = True
            memory_top_k = max(memory_top_k, 12)
            reason_codes.append("explicit_identity_expansion_followup")
        elif is_profile_summary_request(user_content):
            policy_constraints["personal_evidence_identity_summary_requested"] = True
            reason_codes.append("explicit_identity_summary_requested")
        # The intelligence-owned resolver is deterministic and remains available
        # when ML analysis degrades or does not populate the semantic envelope.
        semantic_attribute = (
            resolved_discourse_attribute
            if personal_recall_query else None
        )
        if negated_correction_attribute is not None and personal_recall_query:
            # KCOG-CTX-04: the attribute names the value being denied. It
            # routes the deterministic correction acknowledgment through the
            # governed query-issue vocabulary — it is never affirmative
            # recall evidence, no replacement value is fabricated, and no
            # durable mutation is requested here. A subsequent explicit
            # correction still follows the canonical MemoryFormation path.
            policy_constraints["personal_evidence_attribute"] = (
                negated_correction_attribute
            )
            policy_constraints["personal_evidence_query_issue"] = (
                "negated_state_correction"
            )
            reason_codes.append("negated_state_correction_acknowledgment")
        elif personal_recall_query and semantic_attribute:
            policy_constraints["personal_evidence_attribute"] = semantic_attribute
            if profile_query.attribute == semantic_attribute:
                if profile_query.qualifiers:
                    policy_constraints["personal_evidence_query_scope"] = dict(
                        profile_query.qualifiers
                    )
                if profile_query.unsupported_context:
                    policy_constraints["personal_evidence_query_issue"] = (
                        profile_query.unsupported_context
                    )
        policy_constraints.update(
            {
                "memory_write_requested": memory_write_requested,
                "risk_signals": dict(analysis.get("risk_signals", {}) or {}),
                "current_domains": list(analysis.get("topics", []) or []),
                "max_model_calls": max_model_calls,
                "max_steps": max_steps,
                "direct_capability": bool(analysis.get("direct_capability", False)),
            }
        )

        # Bind the mode to the server-produced decision, never to request
        # metadata. Runtime still independently admits the capability and meter.
        retrieval = getattr(request, "search_retrieval_options", None)
        automatic_search_mode = (
            resolve_search_mode(routing_text, "auto")
            if getattr(retrieval, "mode", None) == "auto"
            and analysis.get("intent") in {"search.general", "search.weather"}
            else None
        )
        return ExecutionDecision(
            automatic_search_mode=automatic_search_mode,
            execution_mode=execution_mode,
            graph_required=graph_required,
            topology=topology,
            intent=analysis.get("intent", "general_assist"),
            intent_confidence=float(analysis.get("intent_confidence", 0.0)),
            recurring_briefing=(
                getattr(analysis.get("capability_decision"), "recurring_briefing", None)
                if analysis.get("direct_capability") and analysis.get("intent") == "automation.create"
                else None
            ),
            risk_level=risk_level,
            reasoning_depth=reasoning_depth,
            reasoning_modes=reasoning_modes,
            memory_recall_required=memory_recall_required,
            memory_write_allowed=False,
            memory_scope=memory_scope,
            memory_top_k=memory_top_k,
            memory_classes=memory_classes,
            tool_requirements=tool_requirements,
            plugin_candidates=plugin_candidates,
            required_capabilities=requested_capabilities,
            forbidden_capabilities=forbidden_capabilities,
            requires_human_gate=requires_human_gate,
            requires_resumability=requires_resumability,
            requires_parallel_execution=requires_parallel_execution,
            requires_agent_delegation=requires_agent_delegation,
            max_steps=max_steps,
            max_model_calls=max_model_calls,
            time_budget_ms=time_budget_ms,
            token_budget=token_budget,
            workflow_id=analysis.get("workflow_id"),
            workflow_version="v1",
            policy_decision_id=None,
            policy_version="",
            policy_reason_codes=[],
            reason_codes=reason_codes,
            policy_constraints=policy_constraints,
        )

    def _extract_user_content(self, messages: List[Dict[str, Any]]) -> str:
        if not messages:
            return ""
        for msg in reversed(messages):
            role = str(msg.get("role", "")).lower()
            if role == "user":
                return str(msg.get("content", ""))
        return str(messages[-1].get("content", ""))

    async def _analyze_request(
        self, text: str, ctx: ChatExecutionContext, has_search_options: bool = False,
        research_continuation: bool = False,
        messages: List[Dict[str, Any]] | None = None,
    ) -> Dict[str, Any]:
        if not text or not text.strip():
            return self._default_analysis()

        routing_text = text
        capability_decision = None
        handoff_question = parse_research_handoff_question(routing_text)
        if handoff_question is not None:
            text = handoff_question

        try:
            analysis = await self._intelligence.analyze(
                text,
                {"user_id": ctx.user_id, "session_id": ctx.session_id},
                tenant_id=str(ctx.tenant_id),
                # KCOG-CTX-01: bounded server-side conversation context so
                # interpretation can resolve continuations and subjects that
                # are undecidable from the utterance alone. The same
                # request.messages the downstream consumption stage uses.
                messages=messages,
            )
            intent_value = analysis.intent or "general_assist"
            confidence = analysis.intent_confidence or 0.0
            capability_decision = resolve_capability_decision(
                routing_text, confidence=float(confidence),
                has_search_options=has_search_options,
                research_continuation=research_continuation,
            )

            topology = self._infer_topology_from_analysis(analysis, user_text=text)
            capabilities = self._infer_capabilities_from_analysis(analysis)
            memory_policy = self._infer_memory_policy_from_analysis(analysis)
            # Consume the canonical Intelligence interpretation as an evidence
            # request, not as an authorization or a new model-routing decision.
            interpretation = getattr(analysis, "interpretation", None)
            evidence_needs = tuple(
                str(source).casefold()
                for source in (getattr(interpretation, "evidence_needs", ()) or ())
            )
            if "memory" in evidence_needs:
                memory_policy["recall_required"] = True
                memory_policy["scope"] = "user"
            if self._personal_recall_query(text) or "location.current" in capability_decision.missing_requirements:
                memory_policy["recall_required"] = True
                memory_policy["scope"] = "user"
                memory_policy["top_k"] = max(15, memory_policy["top_k"])
            workflow = self._infer_workflow_from_analysis(analysis)
            risk_level = self._assess_risk_level(analysis)

            direct_capability = self._apply_direct_capability_route(
                capability_decision,
                topology=topology,
                capabilities=capabilities,
            )
            if direct_capability and capability_decision.intent in {
                "search.general", "search.weather", "time.current",
                "time.stopwatch", "planner.read",
            }:
                # A single authorized live-read capability is direct. An
                # uncalibrated workflow/agent hint must not turn it into a
                # graph request that bypasses the capability executor.
                analysis["workflow_required"] = False
                analysis["agent_delegation"] = False
                topology["workflow_required"] = False
                topology["agent_delegation"] = False
                topology["requires_parallel_execution"] = False
                topology["requires_resumability"] = False
                workflow = {"required": False, "workflow_id": None}
            raw_modes = getattr(analysis, "reasoning_modes", []) or []
            if isinstance(raw_modes, str):
                raw_modes = [raw_modes]
            reasoning_modes = normalize_reasoning_modes(list(raw_modes))

            # Compatibility feature extraction. These deterministic hints are
            # scheduled to move under Intelligence; CORTEX only consumes their
            # resulting tool requirement until that migration is complete.
            lower_text = text.lower()
            heuristic_tools: List[str] = []
            if any(
                k in lower_text
                for k in ["debug", "error", "traceback", "exception", "bug"]
            ):
                heuristic_tools.append("code_execution")
            if any(
                k in lower_text
                for k in ["repository", "repo", "codebase", "folder", "directory"]
            ):
                heuristic_tools.append("filesystem_operation")
            for tool in heuristic_tools:
                if tool not in topology.get("tool_requirements", []):
                    topology.setdefault("tool_requirements", []).append(tool)

            if capability_decision.intent == "plugin.inspect":
                # Plugin management/use language is an intent hint, never a
                # general tool or plugin execution grant. Keep CORTEX's risk
                # observations and RuntimePolicy as final authority, but
                # restrict this read-only preflight to its one capability.
                # In particular, ML hints and incidental "debug/code" words
                # cannot add filesystem, shell, search, or provider actions.
                topology["tool_requirements"] = []
                topology["plugin_candidates"] = []
                topology["agent_delegation"] = False
                topology["requires_parallel_execution"] = False
                topology["requires_resumability"] = False
                capabilities["required"] = ["plugin.inspect"]
                workflow = {"required": False, "workflow_id": None}
                memory_policy["write_requested"] = False
                memory_policy["recall_required"] = False

            if capability_decision.intent == "runtime.inspect":
                # A model's own claimed abilities cannot override registry
                # truth or convert inspection into plugin/tool execution.
                topology["tool_requirements"] = []
                topology["plugin_candidates"] = []
                topology["agent_delegation"] = False
                topology["requires_parallel_execution"] = False
                topology["requires_resumability"] = False
                capabilities["required"] = ["runtime.inspect"]
                workflow = {"required": False, "workflow_id": None}
                reasoning_modes = []
                memory_policy["write_requested"] = False
                memory_policy["recall_required"] = False

            if capability_decision.intent == "artifact.code.read":
                # Viewing one's existing code is not code execution, shell
                # access, file mutation, search or an agent workflow. ML and
                # heuristic tool hints cannot widen this owner-only read.
                # RuntimePolicy may still deny the request on security risk.
                topology["tool_requirements"] = []
                topology["plugin_candidates"] = []
                topology["agent_delegation"] = False
                topology["requires_parallel_execution"] = False
                topology["requires_resumability"] = False
                capabilities["required"] = ["artifact.code.read"]
                workflow = {"required": False, "workflow_id": None}
                reasoning_modes = []
                memory_policy["write_requested"] = False
                memory_policy["recall_required"] = False

            return {
                "intent": (
                    capability_decision.intent
                    if direct_capability
                    else intent_value
                ),
                "intent_confidence": (
                    max(float(confidence), float(capability_decision.confidence))
                    if direct_capability
                    else confidence
                ),
                "direct_capability": direct_capability,
                "capability_decision": capability_decision,
                "task_complexity": getattr(analysis, "task_complexity", "simple"),
                "topics": list(getattr(analysis, "topics", []) or []),
                "memory_relevance": getattr(analysis, "memory_relevance", 0.0),
                "topology_signals": getattr(analysis, "topology_signals", {}),
                "risk_signals": getattr(analysis, "risk_signals", {}),
                "capability_hints": getattr(analysis, "capability_hints", {}),
                "tool_requirements": topology.get("tool_requirements", []),
                "plugin_candidates": topology.get("plugin_candidates", []),
                "required_capabilities": capabilities.get("required", []),
                "forbidden_capabilities": capabilities.get("forbidden", []),
                "reasoning_modes": reasoning_modes,
                "reasoning_required": bool(reasoning_modes)
                or topology.get("reasoning_depth") == "deep",
                "requested_profile_attribute": getattr(getattr(analysis, "interpretation", None), "requested_profile_attribute", None),
                "interpretation_subject": getattr(getattr(analysis, "interpretation", None), "subject", None),
                "interpretation_temporal_reference": getattr(getattr(analysis, "interpretation", None), "temporal_reference", None),
                "evidence_needs": list(
                    getattr(getattr(analysis, "interpretation", None), "evidence_needs", ()) or ()
                ),
                "candidate_interpretations": list(
                    getattr(getattr(analysis, "interpretation", None), "candidate_interpretations", ()) or ()
                ),
                "memory_recall_required": memory_policy.get("recall_required", False),
                "memory_write_requested": memory_policy.get("write_requested", False),
                "memory_write_denied": memory_policy.get("write_denied", False),
                "memory_scope": memory_policy.get("scope", "session"),
                "memory_top_k": memory_policy.get("top_k", 10),
                "memory_classes": memory_policy.get("classes", []),
                "requires_human_gate": topology.get("requires_human_gate", False)
                or risk_level in (RiskLevel.HIGH, RiskLevel.CRITICAL),
                "requires_resumability": topology.get("requires_resumability", False),
                "requires_parallel_execution": topology.get(
                    "requires_parallel_execution", False
                ),
                "agent_delegation": topology.get("agent_delegation", False),
                "max_steps": topology.get("max_steps", 10),
                "max_model_calls": topology.get(
                    "max_model_calls", topology.get("max_steps", 10)
                ),
                "time_budget_ms": resolve_effective_execution_budget_ms(
                    topology.get("time_budget_ms")
                ),
                "token_budget": topology.get("token_budget", 4096),
                "reasoning_depth": topology.get("reasoning_depth", "standard"),
                "workflow_required": workflow.get("required", False),
                "workflow_id": workflow.get("workflow_id"),
                "risk_level": risk_level.value,
                "risk_score": (getattr(analysis, "risk_signals", {}) or {}).get(
                    "score", 0.0
                ),
                "risk_categories": (
                    getattr(analysis, "risk_signals", {}) or {}
                ).get("categories", []),
            }
        except Exception as exc:
            logger.warning("CORTEX analysis failed, using safe defaults: %s", exc)
            fallback = self._default_analysis()
            if capability_decision is None:
                capability_decision = resolve_capability_decision(
                    routing_text, has_search_options=has_search_options,
                    research_continuation=research_continuation,
                )
            fallback["capability_decision"] = capability_decision
            topology = {
                "tool_requirements": fallback["tool_requirements"],
                "plugin_candidates": fallback["plugin_candidates"],
            }
            capabilities = {
                "required": fallback["required_capabilities"],
                "forbidden": fallback["forbidden_capabilities"],
            }
            direct_capability = self._apply_direct_capability_route(
                capability_decision,
                topology=topology,
                capabilities=capabilities,
            )
            if direct_capability:
                fallback["intent"] = capability_decision.intent
                fallback["intent_confidence"] = float(
                    capability_decision.confidence
                )
                fallback["direct_capability"] = True
            if self._personal_recall_query(text):
                fallback["intent"] = "memory.recall"
                fallback["intent_confidence"] = 0.0
                from ai_karen_engine.core.intelligence.profile_attribute import (
                    referenced_profile_attribute,
                    requested_profile_query,
                )
                # KCOG-CTX-02: the degraded fallback path resolves through
                # the structured contract too — a bare attribute resolver can
                # collapse a scoped question into a compound attribute string
                # that bypasses the structured query scope.
                fallback["requested_profile_attribute"] = (
                    requested_profile_query(text).attribute
                    or referenced_profile_attribute(text, messages or [])
                )
            if self._personal_recall_query(text) or "location.current" in capability_decision.missing_requirements:
                fallback["memory_recall_required"] = True
                fallback["memory_scope"] = "user"
                fallback["memory_top_k"] = 15
            return fallback

    @staticmethod
    def _personal_recall_query(text: str) -> bool:
        """Delegate recognition to Intelligence's canonical memory signals."""
        from ai_karen_engine.core.memory.signals.semantic_classifier import (
            is_personal_memory_recall_query,
        )

        return is_personal_memory_recall_query(text)

    @staticmethod
    def _apply_direct_capability_route(
        capability_decision: Any,
        *,
        topology: Dict[str, Any],
        capabilities: Dict[str, Any],
    ) -> bool:
        if not capability_decision.requires_tool:
            return False

        preferred_plugin = str(
            capability_decision.preferred_plugin or ""
        ).strip()
        handler = str(capability_decision.handler or "").strip()
        required_capability = str(
            capability_decision.capability or ""
        ).strip()

        plugin_candidates = topology.setdefault("plugin_candidates", [])
        if preferred_plugin and preferred_plugin not in plugin_candidates:
            plugin_candidates.append(preferred_plugin)

        # Time Query is the governed time authority. Do not invent a parallel
        # time tool because the compatibility route still exposes an old label.
        tool_requirements = topology.setdefault("tool_requirements", [])
        if (
            handler
            and capability_decision.intent not in {"time.current", "time.stopwatch"}
            and handler not in tool_requirements
        ):
            tool_requirements.append(handler)

        required = capabilities.setdefault("required", [])
        if required_capability and required_capability not in required:
            required.append(required_capability)

        return True

    def _default_analysis(self) -> Dict[str, Any]:
        return {
            "intent": "general_assist",
            "intent_confidence": 0.0,
            "task_complexity": "simple",
            "topics": [],
            "memory_relevance": 0.0,
            "topology_signals": {},
            "risk_signals": {"categories": [], "score": 0.0},
            "capability_hints": {},
            "direct_capability": False,
            "tool_requirements": [],
            "plugin_candidates": [],
            "required_capabilities": [],
            "forbidden_capabilities": [],
            "reasoning_modes": [],
            "reasoning_required": False,
            "memory_recall_required": False,
            "memory_write_requested": False,
            "memory_write_denied": False,
            "memory_scope": "session",
            "memory_top_k": 10,
            "memory_classes": [],
            "requires_human_gate": False,
            "requires_resumability": False,
            "requires_parallel_execution": False,
            "agent_delegation": False,
            "max_steps": 10,
            "max_model_calls": 10,
            "time_budget_ms": resolve_default_execution_budget_ms(),
            "token_budget": 4096,
            "reasoning_depth": "standard",
            "workflow_required": False,
            "workflow_id": None,
            "risk_level": RiskLevel.LOW.value,
            "risk_score": 0.0,
            "risk_categories": [],
        }

    @staticmethod
    def _is_short_conversational_turn(
        user_text: str,
        topology_signals: Dict[str, Any],
        raw_reasoning_modes: Any,
    ) -> bool:
        """Guard against uncalibrated ML 'complex' labels escalating short
        greetings, dialect turns, or clarifications into deep reasoning."""
        stripped = (user_text or "").strip()
        if not stripped or "\n" in stripped:
            return False
        if raw_reasoning_modes:
            return False
        if any(
            bool(topology_signals.get(flag))
            for flag in (
                "multiple_actions",
                "dependency_chain",
                "external_lookup",
                "code_execution",
                "filesystem_operation",
                "parallelizable",
            )
        ):
            return False
        words = stripped.split()
        if len(words) > 12:
            return False
        lower = stripped.lower()
        if any(cue in lower for cue in _ANALYTICAL_REASONING_CUES):
            return False
        return True

    def _infer_topology_from_analysis(
        self, analysis: Any, *, user_text: str = ""
    ) -> Dict[str, Any]:
        topology: Dict[str, Any] = {
            "tool_requirements": [],
            "plugin_candidates": [],
            "requires_human_gate": False,
            "requires_resumability": False,
            "requires_parallel_execution": False,
            "agent_delegation": False,
            "max_steps": 10,
            "max_model_calls": 10,
            "time_budget_ms": resolve_default_execution_budget_ms(),
            "token_budget": 4096,
            "reasoning_depth": "standard",
        }
        topology_signals = getattr(analysis, "topology_signals", {}) or {}
        capability_hints = getattr(analysis, "capability_hints", {}) or {}
        task_complexity = getattr(analysis, "task_complexity", "simple")
        raw_reasoning_modes = getattr(analysis, "reasoning_modes", None)

        if topology_signals.get("external_lookup"):
            topology["tool_requirements"].append("search")
        if topology_signals.get("code_execution"):
            topology["tool_requirements"].append("code_execution")
        if topology_signals.get("filesystem_operation"):
            topology["tool_requirements"].append("filesystem_operation")
        if capability_hints.get("web_search"):
            topology["tool_requirements"].append("web_search")

        if topology_signals.get("multiple_actions") or topology_signals.get(
            "dependency_chain"
        ):
            topology["requires_resumability"] = True
            topology["reasoning_depth"] = "deep"
        if topology_signals.get("parallelizable"):
            topology["requires_parallel_execution"] = True

        # Complexity may increase reasoning budget, but it is not by itself a
        # workflow/graph semantic. Also prevent uncalibrated complexity scores
        # on short conversational turns (greetings, dialects, clarifications)
        # from escalating into deep reasoning with no reasoning artifacts.
        if task_complexity == "complex" and not self._is_short_conversational_turn(
            user_text, topology_signals, raw_reasoning_modes
        ):
            topology["reasoning_depth"] = "deep"
            topology["max_steps"] = max(topology["max_steps"], 20)
            topology["max_model_calls"] = max(topology["max_model_calls"], 20)

        return topology

    def _infer_capabilities_from_analysis(self, analysis: Any) -> Dict[str, Any]:
        capabilities: Dict[str, Any] = {"required": [], "forbidden": []}
        capability_hints = getattr(analysis, "capability_hints", {}) or {}
        risk_signals = getattr(analysis, "risk_signals", {}) or {}

        if capability_hints.get("web_search"):
            capabilities["required"].append("web")
        if capability_hints.get("code_execution"):
            capabilities["required"].append("code_execution")
        if capability_hints.get("filesystem_read"):
            capabilities["required"].append("filesystem_read")
        if capability_hints.get("filesystem_write"):
            capabilities["required"].append("filesystem_write")
        if capability_hints.get("structured_output"):
            capabilities["required"].append("structured_output")
        if capability_hints.get("deep_reasoning"):
            capabilities["required"].append("reasoning")

        risk_categories = risk_signals.get("categories", [])
        if "credential_access" in risk_categories or "production_impact" in risk_categories:
            capabilities["forbidden"].append("admin")
        if "destructive_action" in risk_categories:
            capabilities["forbidden"].append("delete")
        return capabilities

    def _infer_memory_policy_from_analysis(self, analysis: Any) -> Dict[str, Any]:
        policy: Dict[str, Any] = {
            "recall_required": False,
            "write_requested": False,
            "write_denied": False,
            "scope": "session",
            "top_k": 10,
            "classes": [],
        }
        memory_relevance = getattr(analysis, "memory_relevance", 0.0) or 0.0
        task_complexity = getattr(analysis, "task_complexity", "simple")
        if memory_relevance >= 0.5:
            policy["recall_required"] = True
            policy["scope"] = "user"
            policy["top_k"] = 15
        if task_complexity == "complex":
            policy["top_k"] = max(policy["top_k"], 20)
        return policy

    def _infer_workflow_from_analysis(self, analysis: Any) -> Dict[str, Any]:
        workflow: Dict[str, Any] = {"required": False, "workflow_id": None}
        topology_signals = getattr(analysis, "topology_signals", {}) or {}
        capability_hints = getattr(analysis, "capability_hints", {}) or {}
        if topology_signals.get("dependency_chain") or topology_signals.get(
            "multiple_actions"
        ):
            workflow["required"] = True
            workflow["workflow_id"] = "multi_step_pipeline"
        if capability_hints.get("code_execution") and topology_signals.get(
            "external_lookup"
        ):
            workflow["required"] = True
            workflow["workflow_id"] = "research_and_code"
        return workflow

    def _evaluate_topology_triggers(self, analysis: Dict[str, Any]) -> List[str]:
        triggers: List[str] = []
        if analysis.get("requires_human_gate"):
            triggers.append("human_gate_required")
        if analysis.get("requires_resumability"):
            triggers.append("resumability")
        if analysis.get("requires_parallel_execution"):
            triggers.append("parallel_execution")
        if analysis.get("agent_delegation"):
            triggers.append("agent_delegation")
        if analysis.get("workflow_required"):
            triggers.append("workflow_required")
        return triggers

    def _assess_risk_level(self, analysis: Any) -> RiskLevel:
        if hasattr(analysis, "get"):
            risk_signals = dict((analysis.get("risk_signals", {}) or {}))
        else:
            risk_signals = dict(getattr(analysis, "risk_signals", {}) or {})
        risk_score = float(risk_signals.get("score", 0.0) or 0.0)
        categories = risk_signals.get("categories", []) or []

        if "production_impact" in categories:
            risk_score = max(risk_score, 0.8)
        if "credential_access" in categories:
            risk_score = max(risk_score, 0.7)
        if "financial_consequence" in categories:
            risk_score = max(risk_score, 0.6)
        if "destructive_action" in categories:
            risk_score = max(risk_score, 0.5)
        if "admin_scope" in categories:
            risk_score = max(risk_score, 0.4)

        risk_signals["score"] = risk_score
        if hasattr(analysis, "__setitem__"):
            analysis["risk_signals"] = risk_signals
        else:
            analysis.risk_signals = risk_signals

        if risk_score >= 0.8:
            return RiskLevel.CRITICAL
        if risk_score >= 0.5:
            return RiskLevel.HIGH
        if risk_score >= 0.2:
            return RiskLevel.MEDIUM
        return RiskLevel.LOW

    def cortex_never_executes(self) -> bool:
        return True
