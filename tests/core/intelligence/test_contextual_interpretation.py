"""Unit proofs for KCOG-CTX-01 deterministic contextual interpretation.

Covers the bounded-context carrier, temporal/subject inference, candidate
disclosure, and the extended possessive-continuation resolution. All rules
are deterministic and fail-closed: unknown stays unknown, assistant claims
never establish user facts, and no field is populated merely because the
contract declares it.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.contextual_interpretation import (
    MAX_CONTEXT_TOTAL_CHARS,
    MAX_CONTEXT_TURNS,
    MAX_CONTEXT_TURN_CHARS,
    bounded_conversation_context,
    candidate_interpretations_for,
    conversation_context_summary,
    infer_interpretation_subject,
    infer_temporal_reference,
)
from ai_karen_engine.core.intelligence.profile_attribute import (
    referenced_profile_attribute,
)


def _turn(role: str, content: str) -> dict[str, str]:
    return {"role": role, "content": content}


# ---- bounded context ----


def test_bounded_context_keeps_roles_and_caps_turn_count():
    messages = [
        _turn("user", f"question {index}")
        for index in range(MAX_CONTEXT_TURNS + 8)
    ]
    bounded = bounded_conversation_context(messages)
    assert len(bounded) == MAX_CONTEXT_TURNS
    # Most recent turns are retained.
    assert bounded[-1]["content"] == f"question {MAX_CONTEXT_TURNS + 7}"


def test_bounded_context_drops_non_dict_unknown_roles_and_empty():
    messages = [
        "not a dict",
        {"content": "no role"},
        {"role": "tool", "content": "tool output"},
        _turn("user", "   "),
        _turn("assistant", "  \n "),
        _turn("user", "real question"),
    ]
    bounded = bounded_conversation_context(messages)
    assert bounded == [{"role": "user", "content": "real question"}]


def test_bounded_context_truncates_turns_and_total():
    long_text = "x" * (MAX_CONTEXT_TURN_CHARS + 200)
    messages = [
        _turn("user", long_text),
        _turn("assistant", "tail"),
    ]
    bounded = bounded_conversation_context(messages)
    assert len(bounded[0]["content"]) == MAX_CONTEXT_TURN_CHARS
    assert sum(len(item["content"]) for item in bounded) <= MAX_CONTEXT_TOTAL_CHARS


def test_bounded_context_strips_control_characters():
    messages = [_turn("user", "what\tabout mine\n\x00\x1b")]
    bounded = bounded_conversation_context(messages)
    assert bounded[0]["content"] == "what\tabout mine"


def test_context_summary_carries_counts_not_text():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("assistant", "You said Detroit."),
        _turn("user", "What about mine?"),
    ]
    summary = conversation_context_summary(bounded_conversation_context(messages))
    assert summary == {
        "context_turns": 3,
        "context_user_turns": 2,
        "has_prior_context": True,
    }
    assert "Where" not in str(summary)
    assert "Detroit" not in str(summary)


# ---- temporal reference (closed vocabulary, explicit cues only) ----


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I used to live in Detroit.", "historical"),
        ("I was there last week.", "historical"),
        ("I'm moving to Nairobi tomorrow.", "future"),
        ("I plan to start next month.", "future"),
        ("I live in Kingston right now.", "current"),
        ("These days I work remotely.", "current"),
        # Duration phrases are not resolvable temporality here.
        ("I've been in Nairobi for a couple of weeks.", None),
        ("Do it.", None),
        ("Yesterday I said I will move tomorrow.", None),  # conflicting cues
    ],
)
def test_temporal_reference_explicit_cues_only(text, expected):
    assert infer_temporal_reference(text) == expected


# ---- subject inference ----


def test_subject_user_requires_deixis_or_resolved_attribute():
    assert infer_interpretation_subject("what about mine", resolved_attribute="work_location") == "user"
    assert infer_interpretation_subject("I live in Kingston.", resolved_attribute=None) == "user"
    assert infer_interpretation_subject("Fix the login service.", resolved_attribute=None) is None
    # Dative "me" addresses the user without making them the topic.
    assert infer_interpretation_subject("What can you tell me about", resolved_attribute=None) is None
    assert infer_interpretation_subject("Show me the deploy logs.", resolved_attribute=None) is None
    assert infer_interpretation_subject("", resolved_attribute=None) is None


# ---- candidate disclosure ----


def test_candidate_memory_recall_only_for_uncalibrated_personal_cues():
    assert candidate_interpretations_for(
        resolved_attribute="work_location",
        intent_label="information_seeking",
        intent_calibrated=False,
        intent_confidence=0.0,
    ) == ("memory.recall",)
    # A calibrated confident intent is not overridden by disclosure.
    assert candidate_interpretations_for(
        resolved_attribute="work_location",
        intent_label="information_seeking",
        intent_calibrated=True,
        intent_confidence=0.93,
    ) == ()
    # No attribute, no candidate.
    assert candidate_interpretations_for(
        resolved_attribute=None,
        intent_label="information_seeking",
        intent_calibrated=False,
        intent_confidence=0.0,
    ) == ()
    # Already the recall intent — nothing to disclose.
    assert candidate_interpretations_for(
        resolved_attribute="work_location",
        intent_label="memory.recall",
        intent_calibrated=False,
        intent_confidence=0.0,
    ) == ()


# ---- possessive continuations ----


def _color_conversation() -> list[dict[str, str]]:
    return [
        _turn("user", "What is my favorite color?"),
        _turn("assistant", "You have mentioned conflicting favorites."),
        _turn("user", "What about mine?"),
    ]


def test_what_about_mine_resolves_previous_user_attribute():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("assistant", "You mentioned a workplace earlier."),
        _turn("user", "What about mine?"),
    ]
    assert referenced_profile_attribute("What about mine?", messages) == "work_location"


def test_what_about_mine_does_not_inherit_assistant_or_stale_claims():
    # The preceding user turn did not ask about a personal attribute.
    messages = [
        _turn("user", "Tell me about Einstein."),
        _turn("assistant", "He developed relativity."),
        _turn("user", "What about mine?"),
    ]
    assert referenced_profile_attribute("What about mine?", messages) is None
    # No preceding user turn at all.
    assert referenced_profile_attribute("What about mine?", []) is None


def test_and_mine_and_mine_too_resolve_continuity():
    messages = [
        _turn("user", "What is my birthplace?"),
        _turn("assistant", "Answering from your profile."),
        _turn("user", "And mine?"),
    ]
    assert referenced_profile_attribute("And mine?", messages) == "birthplace"
    messages[-1]["content"] = "Mine too."
    assert referenced_profile_attribute("Mine too.", messages) == "birthplace"


def test_what_about_my_name_resolves_explicitly_without_inheritance():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("assistant", "Answering."),
        _turn("user", "What about my name?"),
    ]
    assert referenced_profile_attribute("What about my name?", messages) == "preferred_name"


def test_unrecognized_possessive_phrase_stays_unresolved():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("assistant", "Answering."),
        _turn("user", "What about my thingamajig?"),
    ]
    assert referenced_profile_attribute("What about my thingamajig?", messages) is None


def test_intervening_user_turn_breaks_continuity():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("assistant", "Answering."),
        _turn("user", "Actually, let's talk about the deploy pipeline."),
        _turn("user", "What about mine?"),
    ]
    # The most recent preceding user turn is unrelated; continuity is broken.
    assert referenced_profile_attribute("What about mine?", messages) is None


def test_assistant_claims_never_establish_context():
    messages = [
        _turn("assistant", "What is my favorite color?"),  # quoted/assistant text
        _turn("user", "What about mine?"),
    ]
    assert referenced_profile_attribute("What about mine?", messages) is None


# ---- negated-state continuations (mandatory regression: "Not anymore.") ----


def test_not_anymore_resolves_previous_user_attribute():
    messages = [
        _turn("user", "Where do I live?"),
        _turn("assistant", "You live in Detroit."),
        _turn("user", "Not anymore."),
    ]
    assert referenced_profile_attribute("Not anymore.", messages) == "residence_location"


def test_negation_continuation_bound_to_preceding_user_turn():
    messages = [
        _turn("user", "Tell me about Einstein."),
        _turn("assistant", "He developed relativity."),
        _turn("user", "Not anymore."),
    ]
    assert referenced_profile_attribute("Not anymore.", messages) is None
    assert referenced_profile_attribute("Not anymore.", []) is None
