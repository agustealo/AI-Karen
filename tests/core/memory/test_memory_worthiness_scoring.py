"""KBOOT-02B: memory-worthiness admission is deterministic and model-free.

The admission gate used to run a DistilBERT feature-extraction pass whose output
was discarded, so the only effects it could have were latency and routing the
gate to a bespoke ``0.5`` fallback when the model was unavailable. These tests
pin the surviving heuristic, the unchanged thresholds, and the two decision
changes that removing the model dependency makes relative to that degraded mode.
"""

from __future__ import annotations

import importlib
import io
from pathlib import Path
import tokenize

import pytest

from ai_karen_engine.core.memory.scoring import memory_worthiness
from ai_karen_engine.core.memory.scoring.memory_worthiness import (
    DEFAULT_THRESHOLD,
    EXPLICIT_SIGNAL_THRESHOLD,
    EXPLICIT_SIGNAL_TYPES,
    MemoryWorthinessScorer,
    compute_salience,
    threshold_for_signal_type,
)

SCORING_DIR = Path(memory_worthiness.__file__).resolve().parent

#: Three tokens, one capitalized word, no emphasis characters: the audit's
#: "short preference" case.
SHORT_PREFERENCE = "I like tea"

#: 25 tokens, no capitalization and no emphasis: the audit's "25-word fact".
LONG_FACT = " ".join(["pallet"] * 25)


def test_short_preference_scores_exactly_the_heuristic_value() -> None:
    assert compute_salience(SHORT_PREFERENCE) == pytest.approx(0.25)


def test_long_fact_scores_exactly_the_heuristic_value() -> None:
    assert compute_salience(LONG_FACT) == pytest.approx(0.2 + 25 / 60)


@pytest.mark.asyncio
async def test_degraded_mode_admitted_a_short_preference_and_now_it_is_rejected() -> None:
    """Decision change 1: the 0.5 fallback cleared 0.4; the real score does not."""

    decision = await MemoryWorthinessScorer().evaluate(SHORT_PREFERENCE, "preference")

    assert decision["score"] == pytest.approx(0.25)
    assert decision["threshold"] == pytest.approx(EXPLICIT_SIGNAL_THRESHOLD)
    assert decision["is_worthy"] is False


@pytest.mark.asyncio
async def test_degraded_mode_rejected_a_long_fact_and_now_it_is_admitted() -> None:
    """Decision change 2: the 0.5 fallback missed 0.6; the real score clears it."""

    decision = await MemoryWorthinessScorer().evaluate(LONG_FACT, "profile_fact")

    assert decision["score"] == pytest.approx(0.2 + 25 / 60)
    assert decision["threshold"] == pytest.approx(DEFAULT_THRESHOLD)
    assert decision["is_worthy"] is True


def test_thresholds_and_their_signal_mapping_are_unchanged() -> None:
    assert DEFAULT_THRESHOLD == pytest.approx(0.6)
    assert EXPLICIT_SIGNAL_THRESHOLD == pytest.approx(0.4)
    assert EXPLICIT_SIGNAL_TYPES == frozenset({"preference", "directive"})
    assert threshold_for_signal_type("preference") == pytest.approx(0.4)
    assert threshold_for_signal_type("directive") == pytest.approx(0.4)
    assert threshold_for_signal_type("profile_fact") == pytest.approx(0.6)
    assert threshold_for_signal_type("") == pytest.approx(0.6)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [SHORT_PREFERENCE, LONG_FACT, "", "   ", "What is my plan?"])
async def test_the_decision_is_repeatable_for_every_candidate(text: str) -> None:
    scorer = MemoryWorthinessScorer()

    assert await scorer.evaluate(text, "profile_fact") == await scorer.evaluate(
        text, "profile_fact"
    )


def test_worthiness_source_has_no_model_or_stage_runner_dependency() -> None:
    """Only executable code counts: the module docstring explains the removal."""

    source = (SCORING_DIR / "memory_worthiness.py").read_text(encoding="utf-8")
    executable = " ".join(
        token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type not in (tokenize.COMMENT, tokenize.STRING, tokenize.NL)
    ).lower()

    for forbidden in (
        "transformers",
        "pipeline",
        "torch",
        "distilbert",
        "run_stage",
        "stage_runner",
    ):
        assert forbidden not in executable


def test_retired_semantic_signal_scorer_module_and_exports_are_gone() -> None:
    assert not (SCORING_DIR / "semantic_signal_scorer.py").exists()

    scoring_package = importlib.import_module("ai_karen_engine.core.memory.scoring")
    for retired in ("SemanticSignalScorer", "get_semantic_scorer"):
        with pytest.raises(AttributeError):
            getattr(scoring_package, retired)


def test_retired_distilbert_scoring_stage_is_not_registered() -> None:
    from ai_karen_engine.core.runtime.resilience.circuit_breaker import get_breaker_registry
    from ai_karen_engine.core.runtime.resilience.fallback_manager import get_fallback_manager
    from ai_karen_engine.core.runtime.resilience.feature_flags import FeatureFlags
    from ai_karen_engine.core.runtime.resilience.pipeline_policy import get_pipeline_policy

    assert "distilbert" not in get_fallback_manager()._fallbacks  # noqa: SLF001
    assert "distilbert" not in get_pipeline_policy()._policies  # noqa: SLF001
    assert "distilbert" not in get_breaker_registry().get_all_states()
    assert "distilbert_enabled" not in FeatureFlags()._global_defaults  # noqa: SLF001
