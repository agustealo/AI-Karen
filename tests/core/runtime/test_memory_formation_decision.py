import pytest

from ai_karen_engine.core.cortex.memory_formation import request_memory_formation
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision


def _request(messages, metadata=None):
    return ChatExecutionRequest(
        messages=messages,
        metadata=metadata or {},
        context=ChatExecutionContext(
            user_id="user-1",
            tenant_id="tenant-1",
            session_id="session-1",
            conversation_id="conversation-1",
            request_id="request-1",
            correlation_id="correlation-1",
        ),
    )


def test_user_interaction_requests_governed_candidate_formation():
    decision = request_memory_formation(
        _request([{"role": "user", "content": "I prefer concise responses."}]),
        ExecutionDecision(),
    )

    assert decision.policy_constraints["memory_formation_requested"] is True
    assert decision.policy_constraints["memory_write_requested"] is True
    assert decision.policy_constraints["memory_formation_source"] == "user_interaction"
    assert "memory.write" in decision.required_capabilities
    assert "memory_formation_requested" in decision.reason_codes
    assert decision.memory_write_allowed is False
    assert decision.memory_recall_required is False


def test_empty_or_assistant_only_interaction_does_not_request_formation():
    decision = request_memory_formation(
        _request([{"role": "assistant", "content": "Generated text"}]),
        ExecutionDecision(),
    )

    assert "memory.write" not in decision.required_capabilities
    assert decision.policy_constraints.get("memory_formation_requested") is not True


def test_write_authorization_does_not_implicitly_enable_recall():
    decision = ExecutionDecision(
        memory_write_allowed=True,
        memory_recall_required=False,
        required_capabilities=["memory.write"],
    )

    assert decision.memory_write_allowed is True
    assert decision.memory_recall_required is False


# ---- CTX-06-D1: formation must honor declared capability prohibitions ----


def test_forbidden_memory_write_is_not_re_requested_by_formation():
    """CTX-06-D1: CORTEX forbids memory.write for unresolved negated-state
    corrections. Formation checks only the memory_write_denied constraint
    and therefore re-requested the forbidden capability, forcing
    RuntimePolicy into a CAPABILITY_CONFLICT denial of an otherwise
    harmless correction acknowledgment. A declared prohibition is
    authoritative: formation returns the decision unchanged."""
    decision = ExecutionDecision(
        forbidden_capabilities=["memory.write"],
        reason_codes=["negated_state_correction_acknowledgment"],
    )
    formed = request_memory_formation(
        _request([{"role": "user", "content": "Not anymore."}]),
        decision,
    )
    assert "memory.write" not in formed.required_capabilities
    assert formed.policy_constraints.get("memory_formation_requested") is not True
    assert formed.policy_constraints.get("memory_write_requested") is not True
    assert "memory_formation_requested" not in formed.reason_codes


def test_explicit_save_without_prohibition_still_requests_formation():
    """Eligibility guard: the prohibition applies only to declared
    prohibitions. An explicit user save without one still requests
    governed formation."""
    formed = request_memory_formation(
        _request([{"role": "user", "content": "Remember that my name is Andrea."}]),
        ExecutionDecision(),
    )
    assert "memory.write" in formed.required_capabilities
    assert formed.policy_constraints["memory_write_requested"] is True


@pytest.mark.asyncio
async def test_negated_correction_survives_formation_and_policy_chain():
    """Full downstream chain (CTX-06-D1 acceptance): CORTEX forbids
    memory.write → formation preserves the prohibition → RuntimePolicy
    authorizes the otherwise-eligible clarification instead of denying a
    capability conflict → the authorized decision excludes memory.write."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
    from ai_karen_engine.core.intelligence.contracts import SemanticInterpretation
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.policy import RuntimePolicyEnforcer

    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="general_assist",
        intent_confidence=0.0,
        interpretation=SemanticInterpretation(
            intent_family="general_assist",
            requested_profile_attribute="residence_location",
            subject="user",
            speech_act="negated_continuation",
            evidence_needs=(),
        ),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = CortexExecutionDecider.__new__(CortexExecutionDecider)
    decider._force_graph = False
    decider._intelligence = SimpleNamespace(analyze=analyze)
    request = _request(
        [
            {"role": "user", "content": "Where do I live?"},
            {"role": "assistant", "content": "You live in Detroit."},
            {"role": "user", "content": "Not anymore."},
        ],
        # An incidental client/analysis write hint must not survive.
        metadata={"memory_write_requested": True},
    )
    decision = await decider.decide(request)

    # CORTEX prohibition (CTX-06).
    assert "memory.write" in decision.forbidden_capabilities
    assert "memory.write" not in decision.required_capabilities
    assert decision.policy_constraints.get("memory_write_requested") is not True

    # Formation preserves the prohibition (CTX-06-D1).
    formed = request_memory_formation(request, decision)
    assert "memory.write" not in formed.required_capabilities
    assert formed.policy_constraints.get("memory_write_requested") is not True
    assert formed.forbidden_capabilities == decision.forbidden_capabilities

    # RuntimePolicy authorizes the clarification — no capability conflict.
    pipeline = RuntimeDecisionPipeline.__new__(RuntimeDecisionPipeline)
    pipeline._policy = RuntimePolicyEnforcer()
    policy = await pipeline._evaluate_execution_policy(request, formed)
    assert policy.allowed is True, (
        f"the correction acknowledgment must not be policy-denied; "
        f"reasons={policy.reason_codes}"
    )
    decision_after_policy = pipeline._apply_execution_policy(formed, policy)
    assert "memory.write" not in decision_after_policy.required_capabilities
    assert decision_after_policy.policy_constraints.get("memory_write_requested") is not True
