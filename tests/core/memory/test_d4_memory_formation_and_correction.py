"""Regression tests for D4: Memory Formation, Clause Isolation, and Profile Supersession."""

from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.personal_relation import extract_personal_relation
from ai_karen_engine.core.memory.formation.evaluator import MemoryFormationEvaluator
from ai_karen_engine.core.memory.signals.semantic_classifier import (
    classify_explicit_user_memory,
    is_explicit_memory_save_request,
)
from ai_karen_engine.core.memory.signals.signal_models import ExtractionResult
from ai_karen_engine.services.privacy_compliance import PIIDetector


class _ClassifierPipeline:
    async def process_text(self, *, text: str, tenant_id: str, user_id: str):
        del tenant_id, user_id
        return ExtractionResult(signals=classify_explicit_user_memory(text))


class _NeverSalience:
    async def evaluate(self, *_args):
        return {"is_worthy": False, "score": 0.0}


async def _eval_with_real_pii(text: str):
    evaluator = MemoryFormationEvaluator(
        signal_pipeline=_ClassifierPipeline(),
        worthiness_scorer=_NeverSalience(),
        privacy_classifier=PIIDetector(),
    )
    return await evaluator.evaluate(
        text=text,
        tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
        user_id="189b2e9f-0eaf-463c-8acc-913cac38fe0a",
    )


@pytest.mark.asyncio
async def test_d4_explicit_remember_project_codename_admitted_without_weakening_pii():
    prompt = "Please remember for future conversations that my project codename is Cobalt Owl."
    assert is_explicit_memory_save_request(prompt) is True
    rel = extract_personal_relation(prompt)
    assert rel is not None
    assert rel.attribute == "personal_relation.project_codename"
    assert rel.value == "Cobalt Owl"
    assert rel.durable_hint is True

    # Real PIIDetector flags "Cobalt Owl" as conservative proper-name PII, yet
    # canonical explicit profile_fact governance admits it safely while still
    # blocking secrets/SSNs/credentials.
    res = await _eval_with_real_pii(prompt)
    assert res.status == "success"
    assert res.admitted_count == 1
    sig = res.admitted[0].signal
    assert sig.metadata["attribute"] == "personal_relation.project_codename"
    assert sig.metadata["normalized_value"] == "Cobalt Owl"
    assert sig.metadata["retention_scope"] == "user_profile"

    # Secrets and real sensitive PII MUST still be rejected even with "Please remember..."
    for forbidden in (
        "Please remember for future conversations that my password is super-secret-pw.",
        "Please remember for future conversations that my api key is sk-live-secret.",
        "Please remember for future conversations that my email is alice@example.invalid.",
        "Please remember for future conversations that my phone is 555-123-4567.",
    ):
        denied = await _eval_with_real_pii(forbidden)
        assert denied.admitted_count == 0, forbidden


@pytest.mark.asyncio
async def test_d4_multi_fact_extraction_does_not_greedily_capture_across_and():
    # Case 1: Name + residence
    res1 = await _eval_with_real_pii("My name is Aria Vance and I live in Seattle.")
    attrs1 = {
        s.signal.metadata.get("attribute"): s.signal.metadata.get("normalized_value")
        for s in res1.admitted
    }
    assert attrs1["preferred_name"] == "Aria Vance"
    assert attrs1["residence_location"] == "Seattle"

    # Case 2: Employer + favorite editor
    res2 = await _eval_with_real_pii(
        "I work at Northstar Labs and my favorite editor is Neovim."
    )
    attrs2 = {
        s.signal.metadata.get("attribute"): s.signal.metadata.get("normalized_value")
        for s in res2.admitted
    }
    assert attrs2["employer"] == "Northstar Labs"
    assert attrs2["favorite_editor"] == "Neovim"


def test_d4_profile_correction_and_relocation_framing():
    for correction_text, expected_val in (
        ("Actually, I live in Portland.", "Portland"),
        ("Update: I live in Portland.", "Portland"),
        ("I moved to Portland.", "Portland"),
        ("I relocated to Portland.", "Portland"),
        ("I now live in Portland.", "Portland"),
    ):
        signals = [
            s
            for s in classify_explicit_user_memory(correction_text)
            if s.metadata.get("attribute") == "residence_location"
        ]
        assert len(signals) == 1, correction_text
        assert signals[0].metadata["normalized_value"] == expected_val
        assert signals[0].metadata.get("explicit_correction") is True, correction_text

    # Plain unframed assertion remains non-correction so contradictions quarantine
    plain = [
        s
        for s in classify_explicit_user_memory("I live in Portland.")
        if s.metadata.get("attribute") == "residence_location"
    ]
    assert len(plain) == 1
    assert plain[0].metadata.get("explicit_correction") is not True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "utterance",
    [
        # Third-party statements
        "She said my name is Bob.",
        "My friend's favorite editor is Emacs.",
        "He told me I live in Chicago.",
        # Hypotheticals
        "Suppose I lived in Tokyo and worked at Sony.",
        "Hypothetically my name is Captain Nemo.",
        "Imagine if I moved to Mars.",
        "What if I worked at Acme?",
        # Uncertainty & temporary
        "I think my favorite editor is Helix.",
        "My favorite language this week is Rust.",
        "My reading ritual is maybe tea.",
        # Opt-out / do not remember
        "Please don't remember that I live in Austin.",
        "Do not save that my project codename is Secret Hawk.",
        "Never store my favorite color is purple.",
    ],
)
async def test_d4_non_durable_third_party_hypothetical_uncertain_and_optout_not_admitted(
    utterance: str,
):
    res = await _eval_with_real_pii(utterance)
    assert res.admitted_count == 0, f"Should not admit durable memory for: {utterance}"
