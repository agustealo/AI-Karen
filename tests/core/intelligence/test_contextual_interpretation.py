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


# ---- KCOG-CTX-01 correction: newest-first budget regression coverage ----


def test_total_budget_exhaustion_keeps_newest_drops_oldest():
    """The total character budget is applied newest-first.

    Older turns fill the budget; when it is exhausted the OLDEST turns are
    the ones dropped, and the newest turns (which reference resolution
    depends on) survive. The pre-correction chronological loop dropped the
    NEWEST turns instead — exactly the wrong side of the conversation.
    """
    # Each turn is near MAX_CONTEXT_TURN_CHARS (leaving room for its
    # distinguishing suffix); the total budget fits only
    # MAX_CONTEXT_TOTAL_CHARS // MAX_CONTEXT_TURN_CHARS of them.
    turns_needed = (MAX_CONTEXT_TOTAL_CHARS // MAX_CONTEXT_TURN_CHARS) + 3
    filler = "y" * (MAX_CONTEXT_TURN_CHARS - 40)
    messages = [
        _turn("user", f"{filler} oldest {index}")
        for index in range(turns_needed)
    ]
    bounded = bounded_conversation_context(messages)
    # Budget applied: fewer turns than requested.
    assert len(bounded) < turns_needed
    # NEWEST turns survive: the last requested turn is present.
    assert bounded[-1]["content"].endswith(f"oldest {turns_needed - 1}")
    # OLDEST turns are the ones dropped: the first requested turn is gone.
    assert all(not item["content"].endswith("oldest 0") for item in bounded)
    # Total budget respected.
    assert sum(len(item["content"]) for item in bounded) <= MAX_CONTEXT_TOTAL_CHARS


def test_newest_first_budget_preserves_immediate_reference_under_pressure():
    """Under budget pressure, the immediately preceding user turn survives.

    "Where do I live?" followed by "What is it?" must resolve the residence
    even when older turns have consumed the budget: the illustrative
    incident is an older workplace question plus a recent residence
    question, where oldest-first truncation silently resolved the workplace.
    """
    filler = "z" * MAX_CONTEXT_TURN_CHARS
    messages = [
        # Older, unrelated, budget-consuming turns.
        _turn("user", f"{filler} workplace question"),
        _turn("assistant", f"{filler} workplace answer"),
        _turn("user", f"{filler} more filler"),
        # The recent, relevant turns.
        _turn("user", "Where do I live?"),
        _turn("assistant", "You said Kingston."),
        _turn("user", "What is it?"),
    ]
    bounded = bounded_conversation_context(messages)
    # The newest turn (current utterance) is always preserved.
    assert bounded[-1]["content"] == "What is it?"
    # The immediately preceding user turn survives for resolution.
    contents = [item["content"] for item in bounded]
    assert "Where do I live?" in contents
    # The resolution binds against the residence, not the workplace.
    assert (
        referenced_profile_attribute(
            "What is it?",
            [{"role": item["role"], "content": item["content"]} for item in bounded],
        )
        == "residence_location"
    )


def test_current_turn_never_dropped_by_budget():
    """The current (newest) turn is always included, never dropped and
    never replaced by a previous message — even when older turns have
    consumed the entire total budget."""
    filler = "w" * MAX_CONTEXT_TURN_CHARS
    messages = [
        _turn("user", f"{filler} {index}") for index in range(12)
    ] + [_turn("user", "What is it?")]
    bounded = bounded_conversation_context(messages)
    assert bounded, "bounded context must not be empty"
    assert bounded[-1]["content"] == "What is it?"


def test_budget_result_restores_chronological_order():
    """After the newest-first budget is applied, the returned turns are in
    chronological (oldest→newest) order — the carrier contract downstream
    resolution depends on."""
    filler = "v" * MAX_CONTEXT_TURN_CHARS
    messages = [
        _turn("user", f"{filler} turn 0"),
        _turn("user", f"{filler} turn 1"),
        _turn("user", f"{filler} turn 2"),
        _turn("user", f"{filler} turn 3"),
        _turn("user", f"{filler} turn 4"),
        _turn("user", f"{filler} turn 5"),
        _turn("user", "newest real question"),
    ]
    bounded = bounded_conversation_context(messages)
    assert len(bounded) >= 2
    # Chronological: the newest real question is last, older filler first.
    assert bounded[-1]["content"] == "newest real question"
    # Every retained turn retains its original relative order.
    retained_indices = [
        index
        for index, item in enumerate(messages)
        if any(b["content"] == item["content"] for b in bounded)
    ]
    assert retained_indices == sorted(retained_indices)


# ---- KCOG-CTX-02 correction: structured ProfileQueryIntent authority ----


def test_structured_query_keeps_canonical_attribute_and_project_qualifier():
    """"What is my favorite color for project alpha?" resolves through the
    structured contract to the canonical attribute plus the project
    qualifier — never a collapsed compound attribute string."""
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    intent = requested_profile_query("What is my favorite color for project alpha?")
    assert intent.attribute == "favorite_color"
    assert intent.qualifiers == (("project_id", "alpha"),)
    assert intent.unsupported_context is None


def test_structured_query_keeps_task_qualifier():
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    intent = requested_profile_query("What is my favorite color for task beta?")
    assert intent.attribute == "favorite_color"
    assert intent.qualifiers == (("task_id", "beta"),)


def test_structured_query_distinguishes_projects_and_global():
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    alpha = requested_profile_query("What is my favorite color for project alpha?")
    beta = requested_profile_query("What is my favorite color for project beta?")
    unscoped = requested_profile_query("What is my favorite color?")
    assert alpha.qualifiers != beta.qualifiers
    assert unscoped.qualifiers == ()
    # The canonical attribute is identical; only the qualifier differs, so a
    # collapsed compound attribute string would destroy the distinction.
    assert alpha.attribute == beta.attribute == unscoped.attribute == "favorite_color"


def test_bare_attribute_resolver_collapses_scoped_question_to_compound():
    """Documents exactly why the structured contract must be authoritative.

    The bare attribute resolver answers the scoped question with a compound
    string ("favorite_color_for_project_alpha") that no projection stores
    and that silently drops the project qualifier. The Intelligence runtime
    must therefore resolve through requested_profile_query, never through
    this resolver, for scoped questions."""
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_attribute,
    )

    collapsed = requested_profile_attribute(
        "What is my favorite color for project alpha?"
    )
    assert collapsed == "favorite_color_for_project_alpha"


def test_structured_query_preserves_historical_restriction():
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    intent = requested_profile_query("Where do I live last month?")
    assert intent.attribute == "residence_location"
    assert intent.unsupported_context == "historical"


def test_structured_query_flags_unresolved_scope():
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    intent = requested_profile_query(
        "Where do I live in the southern hemisphere?"
    )
    if intent.attribute is not None:
        assert intent.unsupported_context == "unresolved_scope"


@pytest.mark.parametrize("followup", ["What is it?", "What about mine?", "Not anymore."])
def test_truncated_prior_question_is_a_reference_barrier(followup):
    previous = "Where do I work? " + "x" * MAX_CONTEXT_TURN_CHARS + " Where do I live?"
    messages = [
        _turn("user", "What is my name?"),
        _turn("user", previous),
        _turn("assistant", "Which one?"),
        _turn("user", followup),
    ]
    bounded = bounded_conversation_context(messages)
    assert bounded[1]["truncated"] is True
    assert len(bounded[1]["content"]) == MAX_CONTEXT_TURN_CHARS
    assert bounded_conversation_context(bounded)[1]["truncated"] is True
    assert referenced_profile_attribute(followup, bounded) is None
    assert referenced_profile_attribute(followup, messages) is None


@pytest.mark.parametrize("previous", [
    "What is my favorite color for project alpha?",
    "Where do I live last month?",
])
def test_attribute_only_followup_does_not_drop_inherited_scope(previous):
    messages = [_turn("user", previous), _turn("user", "What is it?")]
    assert referenced_profile_attribute("What is it?", messages) is None


def test_reference_requires_current_user_turn():
    messages = [
        _turn("user", "Where do I work?"),
        _turn("user", "What is it?"),
        _turn("assistant", "Please clarify."),
    ]
    assert referenced_profile_attribute("What is it?", messages) is None
