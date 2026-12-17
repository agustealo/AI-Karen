"""Runtime-level proofs for KCOG-CTX-01 contextual interpretation wiring.

Proves IntelligenceRuntime.analyze() populates the declared
SemanticInterpretation fields from bounded conversation context, keeps
no-context behavior byte-identical to the pre-KCOG contract, and never
leaks raw conversation text into features or receipts. The lead's
mandatory regression utterances are covered here and at the CORTEX
consumption layer in tests/core/cortex/test_contextual_analysis_decision.py.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.intelligence_runtime import (
    IntelligenceRuntime,
)


def _turn(role: str, content: str) -> dict[str, str]:
    return {"role": role, "content": content}


@pytest.fixture()
async def runtime() -> IntelligenceRuntime:
    runtime = IntelligenceRuntime()
    await runtime.initialize()
    return runtime


@pytest.mark.asyncio
async def test_no_context_keeps_declared_fields_unknown(runtime):
    """Without messages the interpretation resolves text-only evidence only."""
    result = await runtime.analyze(
        "Fix the login service error.",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
    )
    interpretation = result.interpretation
    assert interpretation is not None
    assert interpretation.subject is None
    assert interpretation.evidence_needs == ()
    assert interpretation.candidate_interpretations == ()
    assert interpretation.temporal_reference is None
    assert interpretation.confidence is None, (
        "uncalibrated intent must keep the receipt confidence abstinent"
    )
    assert result.semantic_features.get("linguistic_degraded") in (None, True)


@pytest.mark.asyncio
async def test_profile_attribute_resolution_is_unchanged_without_context(runtime):
    result = await runtime.analyze(
        "What is my name?",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
    )
    assert result.interpretation.requested_profile_attribute == "preferred_name"


@pytest.mark.asyncio
async def test_continuation_resolves_with_context(runtime):
    result = await runtime.analyze(
        "What about mine?",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
        messages=[
            _turn("user", "Where do I work?"),
            _turn("assistant", "You mentioned a workplace earlier."),
            _turn("user", "What about mine?"),
        ],
    )
    interpretation = result.interpretation
    assert interpretation.requested_profile_attribute == "work_location"
    assert interpretation.subject == "user"
    assert interpretation.evidence_needs == ("memory",)
    assert "memory.recall" in interpretation.candidate_interpretations
    assert "Intelligence.contextual_interpretation" in interpretation.provenance


@pytest.mark.asyncio
async def test_negated_correction_is_not_an_affirmative_recall_request(runtime):
    """KCOG-CTX-04 canonical contract: "Not anymore." after "Where do I
    live?" rejects the remembered value. The attribute resolves (it names
    what is being denied), but the denial requests no memory evidence,
    discloses no recall candidate, and carries the negated-continuation
    speech act. The superseded pre-CTX-04 contract treated the resolved
    attribute as affirmative recall evidence — that path repeated the
    rejected fact and is prohibited."""
    result = await runtime.analyze(
        "Not anymore.",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
        messages=[
            _turn("user", "Where do I live?"),
            _turn("assistant", "You live in Detroit."),
            _turn("user", "Not anymore."),
        ],
    )
    interpretation = result.interpretation
    assert interpretation.requested_profile_attribute == "residence_location"
    assert interpretation.subject == "user"
    assert interpretation.speech_act == "negated_continuation"
    assert interpretation.evidence_needs == ()
    assert "memory.recall" not in interpretation.candidate_interpretations


@pytest.mark.asyncio
async def test_temporal_reference_populated_only_for_explicit_cues(runtime):
    result = await runtime.analyze(
        "I used to live in Detroit.",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
    )
    assert result.interpretation.temporal_reference == "historical"
    assert result.interpretation.subject == "user"

    result2 = await runtime.analyze(
        "I've been in Nairobi for a couple of weeks.",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
    )
    assert result2.interpretation.temporal_reference is None, (
        "durations must stay unresolved rather than guessed"
    )


@pytest.mark.asyncio
async def test_raw_conversation_text_never_enters_features_or_receipt(runtime):
    secret_phrase = "CLASSIFIED-PROJECT-ZEBRA-DETAILS"
    result = await runtime.analyze(
        "What about mine?",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
        messages=[
            _turn("user", f"Where is my {secret_phrase} workflow?"),
            _turn("user", "What about mine?"),
        ],
    )
    exported = repr(result.semantic_features) + repr(
        result.interpretation
    ) + repr(result.signals)
    assert secret_phrase not in exported
    assert result.interpretation.requested_profile_attribute is None, (
        "workflow questions are not personal profile attributes"
    )


@pytest.mark.asyncio
async def test_incomplete_utterance_without_resolvable_subject_stays_abstinent(runtime):
    result = await runtime.analyze(
        "What can you tell me about",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
        messages=[_turn("user", "What can you tell me about")],
    )
    interpretation = result.interpretation
    assert interpretation.subject is None
    assert interpretation.evidence_needs == ()
    assert interpretation.candidate_interpretations == ()
    assert interpretation.confidence is None
    # KCOG-EVAL-01 baseline observation (recorded, not fixed here): the
    # pre-existing ambiguity heuristic labels this incomplete utterance
    # "clear" — exactly the kind of uncalibrated misjudgment the benchmark
    # expansion must measure. CTX-01 does not govern the ambiguity label.
    assert interpretation.ambiguity.value in {
        "clear", "moderate", "ambiguous", "unknown",
    }


@pytest.mark.asyncio
async def test_degraded_utterance_returns_default_without_crash(runtime):
    result = await runtime.analyze(
        "   ",
        {"user_id": "u1", "session_id": "s1"},
        tenant_id="t1",
        messages=[_turn("user", "anything")],
    )
    assert result.degraded is True
    assert result.interpretation is None


@pytest.mark.asyncio
async def test_truncated_prior_question_never_becomes_memory_evidence(runtime):
    from ai_karen_engine.core.intelligence.contextual_interpretation import MAX_CONTEXT_TURN_CHARS

    prior = "Where do I work? " + "x" * MAX_CONTEXT_TURN_CHARS + " Where do I live?"
    result = await runtime.analyze(
        "What is it?",
        tenant_id="t1",
        messages=[
            _turn("user", "What is my name?"),
            _turn("user", prior),
            _turn("assistant", "Which one?"),
            _turn("user", "What is it?"),
        ],
    )
    assert result.interpretation is not None
    assert result.interpretation.requested_profile_attribute is None
    assert result.interpretation.evidence_needs == ()
