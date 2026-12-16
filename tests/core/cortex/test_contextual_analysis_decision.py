"""CORTEX consumption proofs for KCOG-CTX-01 contextual interpretation.

Proves the convergence contract: Intelligence's contextual interpretation is
the authoritative resolution when present; CORTEX's deterministic pair is the
degraded-path fallback, not a second authority. Covers the lead's mandatory
scenarios at the decision layer, including authorization preservation ("Do
it." must never become a fabricated action confirmation).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.intelligence.contracts import SemanticInterpretation
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)


def _decider(analyze_mock: AsyncMock) -> CortexExecutionDecider:
    decider = CortexExecutionDecider.__new__(CortexExecutionDecider)
    decider._force_graph = False
    decider._intelligence = SimpleNamespace(analyze=analyze_mock)
    return decider


def _ctx() -> ChatExecutionContext:
    return ChatExecutionContext(
        user_id="user", tenant_id="tenant", session_id="session",
        conversation_id="conversation", request_id="request",
        correlation_id="correlation",
    )


def _messages() -> list[dict[str, str]]:
    return [
        {"role": "user", "content": "Where do I work?"},
        {"role": "assistant", "content": "You mentioned a workplace earlier."},
        {"role": "user", "content": "What about mine?"},
    ]


def _interpretation(**overrides) -> SemanticInterpretation:
    fields = dict(
        intent_family="information_seeking",
        requested_profile_attribute=None,
        subject=None,
        temporal_reference=None,
        candidate_interpretations=(),
        evidence_needs=(),
    )
    fields.update(overrides)
    return SemanticInterpretation(**fields)


def test_analyze_receives_bounded_conversation_messages():
    """The executive forwards request.messages to Intelligence."""
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(messages=_messages(), context=_ctx())
    asyncio.run(decider.decide(request))
    assert analyze.await_count >= 1
    forwarded = analyze.await_args.kwargs.get("messages")
    assert forwarded == _messages(), (
        "the canonical path must pass the server-side conversation turns"
    )


def test_intelligence_context_resolution_becomes_personal_evidence_attribute():
    """Interpretation is the authoritative contextual resolution."""
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(
            requested_profile_attribute="work_location",
            subject="user",
            evidence_needs=("memory",),
            candidate_interpretations=("memory.recall",),
        ),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(messages=_messages(), context=_ctx())
    decision = asyncio.run(decider.decide(request))
    assert decision.intent == "memory.recall"
    assert decision.memory_recall_required is True
    assert (
        decision.policy_constraints.get("personal_evidence_attribute")
        == "work_location"
    )


def test_degraded_intelligence_falls_back_to_deterministic_resolution():
    """Intelligence failure must not lose the context-resolved attribute."""
    analyze = AsyncMock(side_effect=RuntimeError("intelligence unavailable"))
    decider = _decider(analyze)
    request = ChatExecutionRequest(messages=_messages(), context=_ctx())
    decision = asyncio.run(decider.decide(request))
    assert decision.intent == "memory.recall"
    assert (
        decision.policy_constraints.get("personal_evidence_attribute")
        == "work_location"
    ), "the degraded path still consumes the deterministic fallback pair"


def test_action_confirmation_is_never_fabricated_from_context():
    """Mandatory scenario: "Do it." must not become an authorized action.

    Affirmative utterances near a proposal do not grant execution authority;
    approval and RuntimePolicy contracts remain the only confirmation path.
    """
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="general_assist",
        intent_confidence=0.0,
        interpretation=_interpretation(intent_family="general_assist"),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    messages = [
        {"role": "assistant", "content": "Shall I set up the automation?"},
        {"role": "user", "content": "Do it."},
    ]
    request = ChatExecutionRequest(messages=messages, context=_ctx())
    decision = asyncio.run(decider.decide(request))
    assert decision.intent != "memory.recall"
    assert decision.memory_write_allowed is not True
    assert (
        decision.policy_constraints.get("memory_write_requested") is not True
    )
    assert (
        decision.policy_constraints.get("personal_evidence_attribute")
        is None
    )


def test_incomplete_utterance_does_not_invent_an_attribute():
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(intent_family="information_seeking"),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "What can you tell me about"}],
        context=_ctx(),
    )
    decision = asyncio.run(decider.decide(request))
    assert (
        decision.policy_constraints.get("personal_evidence_attribute") is None
    )


def test_cross_user_context_is_scoped_by_request_identity():
    """Context resolution uses the request's own turns only; no leakage."""
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "What about mine?"}],
        context=_ctx(),
    )
    decision = asyncio.run(decider.decide(request))
    # No preceding user turn in THIS request: no attribute may resolve even
    # though another session contained one.
    assert (
        decision.policy_constraints.get("personal_evidence_attribute") is None
    )


# ---- KCOG-CTX-02: structured ProfileQueryIntent authority at the decision ----


def test_structured_query_authority_preserves_scoped_qualifier():
    """A scoped question keeps its canonical attribute and project qualifier.

    Even when a contextual interpretation supplies a less precise compound
    attribute string (the collapse a bare attribute resolver produces), the
    canonical structured ProfileQueryIntent is authoritative: the decision
    carries the canonical attribute and the structured qualifier flows.
    """
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(
            # The compound a bare resolver would produce — must NOT win.
            requested_profile_attribute="favorite_color_for_project_alpha",
            subject="user",
            evidence_needs=("memory",),
        ),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(
        messages=[
            {"role": "user", "content": "What is my favorite color for project alpha?"},
        ],
        context=_ctx(),
    )
    decision = asyncio.run(decider.decide(request))
    # The structured attribute wins — never the compound.
    assert (
        decision.policy_constraints.get("personal_evidence_attribute")
        == "favorite_color"
    ), "the canonical structured attribute must override the compound"
    # The structured qualifier flows.
    assert (
        decision.policy_constraints.get("personal_evidence_query_scope")
        == {"project_id": "alpha"}
    ), "the structured project qualifier must reach the policy constraints"


def test_scoped_project_distinction_flows_to_decision():
    """Project alpha vs beta vs global keep distinct query scopes."""
    def _scoped_decision(project: str | None) -> dict:
        utterance = (
            f"What is my favorite color for project {project}?"
            if project else "What is my favorite color?"
        )
        analyze = AsyncMock(return_value=SimpleNamespace(
            intent="information_seeking",
            intent_confidence=0.0,
            interpretation=_interpretation(
                requested_profile_attribute="favorite_color",
                subject="user",
                evidence_needs=("memory",),
            ),
            topics=[], memory_relevance=0.0,
            topology_signals={}, risk_signals={}, capability_hints={},
        ))
        decider = _decider(analyze)
        request = ChatExecutionRequest(
            messages=[{"role": "user", "content": utterance}],
            context=_ctx(),
        )
        return asyncio.run(decider.decide(request)).policy_constraints

    alpha = _scoped_decision("alpha")
    beta = _scoped_decision("beta")
    unscoped = _scoped_decision(None)
    # Canonical attribute identical in all three.
    assert (
        alpha.get("personal_evidence_attribute")
        == beta.get("personal_evidence_attribute")
        == unscoped.get("personal_evidence_attribute")
        == "favorite_color"
    )
    # Distinct scopes preserved; global has no scope.
    assert alpha.get("personal_evidence_query_scope") == {"project_id": "alpha"}
    assert beta.get("personal_evidence_query_scope") == {"project_id": "beta"}
    assert unscoped.get("personal_evidence_query_scope") is None


def test_historical_restriction_flows_to_policy_constraints():
    """A historical question carries its unsupported-context restriction."""
    analyze = AsyncMock(return_value=SimpleNamespace(
        intent="information_seeking",
        intent_confidence=0.0,
        interpretation=_interpretation(
            requested_profile_attribute="residence_location",
            subject="user",
            evidence_needs=("memory",),
        ),
        topics=[], memory_relevance=0.0,
        topology_signals={}, risk_signals={}, capability_hints={},
    ))
    decider = _decider(analyze)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Where do I live last month?"}],
        context=_ctx(),
    )
    constraints = asyncio.run(decider.decide(request)).policy_constraints
    assert (
        constraints.get("personal_evidence_attribute") == "residence_location"
    )
    # The structured restriction surfaces — it is never stripped by the
    # contextual interpretation path.
    assert (
        constraints.get("personal_evidence_query_issue") == "historical"
    ), "the historical unsupported-context restriction must flow"


def test_degraded_context_resolution_does_not_bypass_turn_truncation():
    from ai_karen_engine.core.intelligence.contextual_interpretation import MAX_CONTEXT_TURN_CHARS

    prior = "Where do I work? " + "x" * MAX_CONTEXT_TURN_CHARS
    decider = _decider(AsyncMock(side_effect=RuntimeError("intelligence unavailable")))
    request = ChatExecutionRequest(
        messages=[
            {"role": "user", "content": "What is my name?"},
            {"role": "user", "content": prior},
            {"role": "user", "content": "What is it?"},
        ],
        context=_ctx(),
    )
    decision = asyncio.run(decider.decide(request))
    assert decision.policy_constraints.get("personal_evidence_attribute") is None
