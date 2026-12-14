"""KPERSONAL-01C/01D: natural presence, location/residence separation, and candidate review."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from ai_karen_engine.core.intelligence.intelligence_runtime import IntelligenceRuntime
from ai_karen_engine.core.intelligence.model_memory_candidates import PROMPT_ID, PROMPT_VERSION
from ai_karen_engine.core.memory.signals.semantic_classifier import classify_explicit_user_memory


@pytest.mark.parametrize(
    ("utterance", "expected_attr", "expected_value", "expected_stability", "expected_correction"),
    [
        ("I'm currently in Nairobi.", "current_location", "Nairobi", "short_term", False),
        (
            "I'm not in Detroit currently. I've been in Nairobi for a couple of weeks.",
            "current_location",
            "Nairobi",
            "short_term",
            True,
        ),
        (
            "Nairobi's been home for the past two weeks.",
            "current_location",
            "Nairobi",
            "short_term",
            False,
        ),
        ("Just landed in Kenya yesterday.", "current_location", "Kenya", "short_term", False),
        ("Nah, twin, I'm over in Nairobi.", "current_location", "Nairobi", "short_term", True),
        ("I moved to Nairobi permanently.", "residence_location", "Nairobi", "long_term", True),
    ],
)
def test_natural_location_presence_and_residence_distinction(
    utterance: str,
    expected_attr: str,
    expected_value: str,
    expected_stability: str,
    expected_correction: bool,
) -> None:
    signals = classify_explicit_user_memory(utterance)
    matched = [s for s in signals if s.metadata.get("attribute") == expected_attr]
    assert len(matched) == 1
    meta = matched[0].metadata
    assert meta["normalized_value"] == expected_value
    assert meta["stability"] == expected_stability
    assert bool(meta.get("explicit_correction", False)) is expected_correction


@pytest.mark.parametrize(
    "utterance",
    [
        "My brother lives in Nairobi.",
        "Imagine I lived in Nairobi.",
        "I'll be in Nairobi next month.",
        "I've been in Nairobi before.",
        "I've been in Nairobi three times.",
        "I'm in trouble.",
        "I'm in software development.",
        "Nairobi is where I'll spend Christmas.",
        "Detroit is still home, but I'm abroad.",
        "Actually, my brother moved to Nairobi.",
        "Where am I right now, and where do I normally live?",
    ],
)
def test_third_party_hypothetical_and_future_travel_do_not_create_location_facts(
    utterance: str,
) -> None:
    signals = classify_explicit_user_memory(utterance)
    loc = [
        s for s in signals
        if s.metadata.get("attribute") in {"current_location", "residence_location", "routine.live"}
    ]
    assert loc == []
    if utterance.endswith("?"):
        assert signals == []


def test_model_candidate_review_accepts_contractions_and_conversational_vocatives() -> None:
    source = "Nah, twin, I'm working with PostgreSQL on this backend."
    quote = "I'm working with PostgreSQL on this backend"
    start = source.index(quote)
    end = start + len(quote)
    output = IntelligenceRuntime.review_model_memory_candidate_output(
        raw_output=json.dumps(
            {
                "candidates": [
                    {
                        "evidence_text": quote,
                        "span_start": start,
                        "span_end": end,
                        "relation": "working with",
                        "value": "PostgreSQL",
                    }
                ]
            }
        ),
        source_text=source,
        tenant_id="tenant-A",
        user_id="user-A",
        source_event_id="evt-1",
        source_message_id="msg-1",
        observed_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        prompt_id=PROMPT_ID,
        prompt_version=PROMPT_VERSION,
    )
    assert output.rejected == ()
    assert len(output.candidates) == 1
    assert output.candidates[0].assertion.object.canonical_value == "PostgreSQL"
    assert output.eligible_for_auto_persistence is False
