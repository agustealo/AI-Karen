"""KBOOT-02B: worthiness decisions proven through the canonical formation path.

``MemoryFormationEvaluator`` is the only admission authority, so admission has to
be exercised there and not only on the scorer in isolation.

What the retired model path did on this machine (DistilBERT unavailable):
the stage fell back to a flat ``0.5`` for every text, so the gate admitted short
preferences (0.5 >= the 0.4 preference threshold) and rejected every ordinary
candidate (0.5 < the 0.6 default threshold). Consent then floors persistence at
``min_confidence_for_persistence = 0.6``, so under degradation no non-explicit
candidate could ever be written at all. The only admission outcome that actually
changed is the ordinary-candidate one: text that genuinely scores above 0.6 is
now admitted deterministically instead of being dropped whenever the optional
model was unhealthy.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.core.memory.formation.evaluator import MemoryFormationEvaluator
from ai_karen_engine.core.memory.signals.signal_models import ExtractionResult, MemorySignal

SHORT_PREFERENCE = "I like tea"
LONG_FACT = " ".join(["pallet"] * 25)
LONG_FACT_SCORE = 0.2 + 25 / 60
GATE_ONLY_PREFERENCE = " ".join(["pallet"] * 15)
GATE_ONLY_PREFERENCE_SCORE = 0.2 + 15 / 60


class _Pipeline:
    def __init__(self, *signals: MemorySignal):
        self.signals = list(signals)

    async def process_text(self, **kwargs) -> ExtractionResult:
        return ExtractionResult(signals=list(self.signals), status="success")


class _NoPII:
    def extract_safe_metadata(self, value: str) -> dict:
        return {"contains_pii": False, "pii_types": []}


def _evaluator(*signals: MemorySignal) -> MemoryFormationEvaluator:
    return MemoryFormationEvaluator(
        signal_pipeline=_Pipeline(*signals),
        privacy_classifier=_NoPII(),
    )


async def _admitted(*signals: MemorySignal) -> tuple[int, list[float]]:
    evaluation = await _evaluator(*signals).evaluate(
        text=" ".join(signal.text for signal in signals),
        tenant_id="tenant-1",
        user_id="user-1",
    )
    return evaluation.admitted_count, [item.score for item in evaluation.admitted]


@pytest.mark.asyncio
async def test_long_fact_is_admitted_at_the_worthiness_gate() -> None:
    """The one decision that changed: 0.6167 clears 0.6 without a model.

    Against the pre-change scorer this candidate is dropped, because the
    unavailable-model fallback scored every text 0.5.
    """

    signal = MemorySignal(
        text=LONG_FACT,
        signal_type="profile_fact",
        confidence=0.5,
        metadata={"attribute": "depot_load"},
    )

    admitted, scores = await _admitted(signal)

    assert admitted == 1
    assert scores == [pytest.approx(LONG_FACT_SCORE)]


@pytest.mark.asyncio
async def test_short_preference_is_rejected_at_the_worthiness_gate() -> None:
    """0.25 < 0.4. The old gate passed it at 0.5, but consent already floored it."""

    signal = MemorySignal(
        text=SHORT_PREFERENCE,
        signal_type="preference",
        confidence=0.5,
        metadata={"preference_domain": "beverage"},
    )

    admitted, scores = await _admitted(signal)

    assert admitted == 0
    assert scores == []


@pytest.mark.asyncio
async def test_preference_threshold_is_not_a_write_permission() -> None:
    """A gate-only pass (0.4 <= score < 0.6) still cannot persist.

    ``MemoryConsentPolicy.min_confidence_for_persistence`` is 0.6, so the lower
    preference threshold never by itself produces a durable write. Removing the
    model does not change that; it only stops the flat 0.5 fallback from
    pretending otherwise.
    """

    signal = MemorySignal(
        text=GATE_ONLY_PREFERENCE,
        signal_type="preference",
        confidence=0.5,
        metadata={"preference_domain": "beverage"},
    )

    admitted, _scores = await _admitted(signal)

    assert GATE_ONLY_PREFERENCE_SCORE >= 0.4
    assert admitted == 0


@pytest.mark.asyncio
async def test_explicit_high_confidence_claim_keeps_its_own_path() -> None:
    """An explicit claim is admitted on classifier confidence, not on salience."""

    signal = MemorySignal(
        text=SHORT_PREFERENCE,
        signal_type="preference",
        confidence=0.95,
        metadata={
            "explicit_user_statement": True,
            "preference_domain": "beverage",
            "normalized_value": "tea",
        },
    )

    admitted, scores = await _admitted(signal)

    assert admitted == 1
    assert scores == [pytest.approx(0.95)]


@pytest.mark.asyncio
async def test_worthiness_admitted_candidate_is_still_refused_by_consent() -> None:
    """Consent runs after admission: a prohibited credential domain never persists."""

    signal = MemorySignal(
        text=LONG_FACT,
        signal_type="preference",
        confidence=0.5,
        metadata={"preference_domain": "password"},
    )

    admitted, _scores = await _admitted(signal)

    assert admitted == 0


@pytest.mark.asyncio
async def test_explicit_claim_cannot_bypass_consent_with_its_confidence() -> None:
    """The explicit-claim path skips salience only; a prohibited domain still fails."""

    signal = MemorySignal(
        text=LONG_FACT,
        signal_type="preference",
        confidence=0.99,
        metadata={
            "explicit_user_statement": True,
            "preference_domain": "password",
            "normalized_value": "hunter2",
        },
    )

    admitted, _scores = await _admitted(signal)

    assert admitted == 0
