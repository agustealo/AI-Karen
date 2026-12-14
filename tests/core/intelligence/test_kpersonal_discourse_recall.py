"""Regression tests for P0-F001/P0-F002 contextual personal recall & subject attribution."""

from __future__ import annotations

from types import SimpleNamespace

from ai_karen_engine.core.intelligence.preference_relation import (
    requested_favorite_attribute,
)
from ai_karen_engine.core.intelligence.profile_attribute import (
    referenced_profile_attribute,
    requested_profile_attribute,
)
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime


def test_requested_favorite_attribute_handles_fave_and_compound_turns() -> None:
    assert requested_favorite_attribute("What's my favorite color?") == "favorite_color"
    assert requested_favorite_attribute("Is that all? What's my fave color?") == "favorite_color"
    assert (
        requested_favorite_attribute(
            "Who's fave color? Not yours mine, what is my fave color?"
        )
        == "favorite_color"
    )
    assert requested_favorite_attribute("What about my favorite food?") == "favorite_food"
    assert requested_favorite_attribute("And my favorite music?") == "favorite_music"


def test_requested_favorite_attribute_rejects_assistant_or_quoted_queries() -> None:
    assert requested_favorite_attribute("What's your favorite color?") is None
    assert requested_favorite_attribute("What is his favorite color?") is None
    assert requested_favorite_attribute('"What is my favorite color?"') is None


def test_referenced_profile_attribute_resolves_subject_correction_and_compound_summary() -> None:
    assert (
        requested_profile_attribute("What do you know about me? What's my fave color?")
        == "favorite_color"
    )
    messages = [
        {"role": "user", "content": "What's my fave color?"},
        {"role": "assistant", "content": "My favorite color is orange."},
        {"role": "user", "content": "Not yours, mine."},
    ]
    assert referenced_profile_attribute("Not yours, mine.", messages) == "favorite_color"


def test_grounded_personal_response_abstains_honestly_for_missing_favorite_color() -> None:
    cognitive_context = SimpleNamespace(
        tenant_id="tenant-1",
        user_id="user-1",
        authorized_sources={"memory", "conversation"},
        denied_sources=set(),
        unresolved_sources=set(),
        evidence=[],
        metadata={},
    )
    decision = SimpleNamespace(
        intent="memory.recall",
        cognitive_context=cognitive_context,
        reason_codes=["explicit_personal_memory_recall"],
        policy_constraints={"personal_evidence_attribute": "favorite_color"},
    )
    result = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant-1", user_id="user-1"
    )
    assert result is not None
    text, meta = result
    assert "orange" not in text.lower()
    assert "don't have" in text.lower() or "haven't" in text.lower() or "no " in text.lower()
    assert meta["evidence_sufficiency"] == "missing"
