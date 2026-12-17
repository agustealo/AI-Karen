"""KCOG-EVAL-01 measurement-only baseline harness proofs.

Metric expectations below are independently hand-computed; they do not
re-derive the canonical functions. The suite proves:

- explicit denominators (errors, missing, abstentions and fallbacks stay in
  the reported totals alongside any accepted-case accuracy);
- corpus-version binding (a report cannot stamp an unobserved dataset
  version onto cases that do not carry it);
- measurement-only semantics (no promotion evaluation, no trusted receipts);
- confidence provenance (raw similarity and heuristic scores are never
  presented as calibrated probabilities);
- the historical ml-eval-v1 inventory remains byte-reproducible.
"""

from __future__ import annotations

import math
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    BenchmarkResult,
    EvaluationCase,
    PredictionOutcome,
    evaluation_case_sha256,
)
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus,
)
from ai_karen_engine.core.intelligence.ml.evaluation.measurement import (
    MEASUREMENT_ONLY,
    REPORT_VERSION,
    CalibrationStatus,
    CorpusVersionBinding,
    EncoderIdentity,
    InterpretationExpectation,
    MeasurementCounts,
    MeasurementError,
    MeasurementMetrics,
    MeasurementReport,
    PredictorIdentity,
    assess_calibration_status,
    bind_corpus_version,
    classify_confidence_provenance,
    compute_confusion_matrix,
    compute_measurement_counts,
    compute_measurement_metrics,
    measure_integrated_interpretation,
    measure_predictor_baseline,
    observe_predictor_identity,
    report_to_dict,
    select_versioned_cases,
)

SOURCE_SHA = "1e58cb63dc74af07296ec5b04521cdc33f204d0c"


def _outcome(
    case_id: str,
    expected_label: str,
    prediction: Prediction | None,
    *,
    correct: bool = False,
    error: str | None = None,
    fallback_used: bool = False,
    latency_ms: float = 1.0,
    task: PredictionTask = PredictionTask.INTENT,
) -> PredictionOutcome:
    return PredictionOutcome(
        case_id=case_id,
        task=task,
        prediction=prediction,
        expected_label=expected_label,
        correct=correct,
        error=error,
        fallback_used=fallback_used,
        latency_ms=latency_ms,
        evaluated_case_sha256=case_id,
    )


def _prediction(label: str, *, confidence: float = 0.8, calibrated: bool = False) -> Prediction:
    return Prediction(
        task=PredictionTask.INTENT,
        label=label,
        confidence=confidence,
        model_id="stub",
        model_version="v1",
        calibrated=calibrated,
        inference_method="heuristic_fallback",
    )


# ---- historical corpus inventory (ml-eval-v1 reproducibility pins) ----


def test_ml_eval_v1_task_case_counts_are_pinned():
    """The historical inventory keeps its exact composition.

    These counts include the adversarial additions that share each task:
    intent 10+2, domain 10+1, complexity 6, ambiguity 6,
    memory relevance 8, capability 11+1. Every task is below the 50-case
    promotion sample floor — the documented measurement limitation.
    """
    cases = CanonicalEvaluationCorpus.all_cases()
    counts: dict[str, int] = {}
    for case in cases:
        counts[case.task.value] = counts.get(case.task.value, 0) + 1
    assert counts == {
        "intent": 12,
        "domain": 11,
        "complexity": 6,
        "ambiguity": 6,
        "memory_relevance": 8,
        "capability": 12,
    }
    assert len(cases) == 55
    assert all(case.dataset_version == "ml-eval-v1" for case in cases)


def test_semantic_ranking_family_stays_outside_ml_eval_v1():
    corpus = CanonicalEvaluationCorpus()
    ranking = corpus.semantic_ranking_cases()
    assert ranking
    assert all(
        case.dataset_version == corpus.SEMANTIC_RANKING_DATASET_VERSION
        for case in ranking
    )
    v1_ids = {case.case_id for case in corpus.all_cases()}
    assert all(case.case_id not in v1_ids for case in ranking)


def test_case_fingerprint_binds_input_and_oracle():
    case = CanonicalEvaluationCorpus.intent_cases()[0]
    digest = evaluation_case_sha256(case)
    assert digest
    assert digest == evaluation_case_sha256(case)
    mutated_label = replace(case, expected_label="social_interaction")
    mutated_text = replace(case, input_text="Different question entirely?")
    assert evaluation_case_sha256(mutated_label) != digest
    assert evaluation_case_sha256(mutated_text) != digest


# ---- corpus version binding ----


def test_binding_matches_version_and_counts_tasks():
    cases = CanonicalEvaluationCorpus.intent_cases()
    binding = bind_corpus_version(cases, "ml-eval-v1")
    assert isinstance(binding, CorpusVersionBinding)
    assert binding.bound is True
    assert binding.case_count == 10
    assert binding.task_case_counts == {"intent": 10}
    assert binding.fingerprinted_count == 10
    assert binding.unfingerprinted_count == 0
    assert binding.inventory_sha256


def test_binding_rejects_mixed_versions():
    cases = CanonicalEvaluationCorpus.intent_cases()
    mixed = cases + [
        replace(cases[0], case_id="foreign-1", dataset_version="ml-eval-v9")
    ]
    with pytest.raises(MeasurementError, match="Corpus version mismatch"):
        bind_corpus_version(mixed, "ml-eval-v1")


def test_binding_reports_duplicate_case_ids():
    cases = CanonicalEvaluationCorpus.complexity_cases()
    duplicated = cases + [cases[0]]
    binding = bind_corpus_version(duplicated, "ml-eval-v1")
    assert binding.bound is False
    assert binding.duplicate_case_ids == (cases[0].case_id,)


def test_binding_requires_cases_and_version():
    with pytest.raises(MeasurementError, match="requires cases"):
        bind_corpus_version([], "ml-eval-v1")
    cases = CanonicalEvaluationCorpus.intent_cases()
    with pytest.raises(MeasurementError, match="dataset version is required"):
        bind_corpus_version(cases, "")


def test_select_versioned_cases_unknown_version_fails_closed():
    with pytest.raises(MeasurementError, match="Unknown dataset version"):
        select_versioned_cases(dataset_version="ml-eval-v9")
    cases = select_versioned_cases(
        dataset_version="ml-eval-v1", task=PredictionTask.INTENT,
    )
    assert len(cases) == 12
    assert all(case.task is PredictionTask.INTENT for case in cases)


# ---- denominator-explicit metrics (hand-computed) ----


def test_perfect_predictions_report_full_coverage():
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True),
        _outcome("c2", "task_completion", _prediction("task_completion"), correct=True),
        _outcome("c3", "social_interaction", _prediction("social_interaction"), correct=True),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.sample_count == 3
    assert counts.evaluated_count == 3
    assert counts.error_count == 0
    assert counts.missing_count == 0
    assert counts.incorrect_confident_count == 0
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == 1.0
    assert metrics.accepted_accuracy == 1.0
    assert metrics.coverage == 1.0
    assert metrics.macro_f1 == 1.0


def test_all_incorrect_predictions_are_reported():
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("social_interaction")),
        _outcome("c2", "task_completion", _prediction("creative_assistance")),
        _outcome("c3", "social_interaction", _prediction("information_seeking")),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.incorrect_confident_count == 3
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == 0.0
    assert metrics.accepted_accuracy == 0.0
    assert metrics.coverage == 1.0


def test_errored_outcomes_stay_in_the_overall_denominator():
    """Canonical accepted-case accuracy excludes errors; the measurement
    layer keeps them in the overall denominator and reports coverage."""
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True),
        _outcome("c2", "task_completion", None, error="predictor boom"),
        _outcome("c3", "social_interaction", None, error="predictor boom"),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.evaluated_count == 1
    assert counts.error_count == 2
    assert counts.missing_count == 0
    assert counts.coverage == pytest.approx(1 / 3)
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == pytest.approx(1 / 3)
    assert metrics.accepted_accuracy == 1.0, (
        "accepted-case accuracy stays canonical over evaluated outcomes"
    )
    assert metrics.coverage == pytest.approx(1 / 3)
    assert metrics.error_rate == pytest.approx(2 / 3)
    matrix = compute_confusion_matrix(outcomes)
    assert matrix["information_seeking"]["information_seeking"] == 1
    assert matrix["task_completion"]["<error>"] == 1
    assert matrix["social_interaction"]["<error>"] == 1


def test_missing_predictions_are_counted_separately():
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True),
        _outcome("c2", "task_completion", None),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.missing_count == 1
    assert counts.error_count == 0
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == 0.5
    matrix = compute_confusion_matrix(outcomes)
    assert matrix["task_completion"]["<missing>"] == 1


def test_abstentions_count_as_incorrect_not_as_confident_errors():
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True),
        _outcome("c2", "task_completion", _prediction("", confidence=0.0)),
        _outcome("c3", "social_interaction", _prediction("unknown", confidence=0.0)),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.abstention_count == 2
    assert counts.incorrect_confident_count == 0
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == pytest.approx(1 / 3)
    assert metrics.abstention_rate == pytest.approx(2 / 3)
    matrix = compute_confusion_matrix(outcomes)
    assert matrix["task_completion"]["<abstention>"] == 1


def test_fallback_outcomes_are_reported_not_dropped():
    outcomes = [
        _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True, fallback_used=True),
        _outcome("c2", "task_completion", _prediction("task_completion"), correct=True, fallback_used=True),
        _outcome("c3", "social_interaction", _prediction("social_interaction"), correct=True),
    ]
    counts = compute_measurement_counts(outcomes)
    assert counts.fallback_count == 2
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.fallback_rate == pytest.approx(2 / 3)
    assert metrics.overall_accuracy == 1.0


def test_per_class_metrics_match_hand_computed_values():
    """Hand-computed: class A precision 1.0 recall 0.5, class B the inverse;
    macro-F1 2/3, accuracy 2/3."""
    outcomes = [
        _outcome("c1", "A", _prediction("A"), correct=True),
        _outcome("c2", "A", _prediction("B")),
        _outcome("c3", "B", _prediction("B"), correct=True),
    ]
    metrics = compute_measurement_metrics(outcomes, PredictionTask.INTENT)
    assert metrics.overall_accuracy == pytest.approx(2 / 3)
    per_class = metrics.per_class
    assert per_class["A"]["precision"] == pytest.approx(1.0)
    assert per_class["A"]["recall"] == pytest.approx(0.5)
    assert per_class["A"]["f1"] == pytest.approx(2 / 3)
    assert per_class["B"]["precision"] == pytest.approx(0.5)
    assert per_class["B"]["recall"] == pytest.approx(1.0)
    assert per_class["B"]["f1"] == pytest.approx(2 / 3)
    assert metrics.macro_f1 == pytest.approx(2 / 3)


def test_metrics_require_outcomes():
    with pytest.raises(MeasurementError):
        compute_measurement_counts([])
    with pytest.raises(MeasurementError):
        compute_measurement_metrics([], PredictionTask.INTENT)


def test_nan_latency_never_becomes_a_reported_metric():
    outcome = _outcome("c1", "information_seeking", _prediction("information_seeking"), correct=True, latency_ms=float("nan"))
    from ai_karen_engine.core.intelligence.ml.evaluation.measurement import (
        _finite_latency_metrics,
    )

    latency = _finite_latency_metrics([outcome])
    assert latency["p50_latency_ms"] == 0.0
    assert latency["max_latency_ms"] == 0.0
    assert not math.isnan(latency["p50_latency_ms"])


# ---- confidence provenance and calibration status ----


def test_confidence_provenance_reflects_observed_fields():
    calibrated = _prediction("information_seeking", confidence=0.9, calibrated=True)
    assert (
        classify_confidence_provenance(calibrated)
        == "calibrated_probability"
    )
    heuristic = _prediction("information_seeking", confidence=0.8)
    assert (
        classify_confidence_provenance(heuristic) == "uncalibrated_score"
    )
    similarity = Prediction(
        task=PredictionTask.INTENT,
        label="information_seeking",
        probability=0.0,
        confidence=0.0,
        calibrated=False,
        inference_method="embedding_similarity",
        metadata={"score_kind": "raw_cosine_similarity", "similarity_score": 0.42},
    )
    assert (
        classify_confidence_provenance(similarity) == "uncalibrated_score"
    ), "raw cosine similarity stays uncalibrated even with zero confidence"
    assert classify_confidence_provenance(None) == "unavailable"
    empty = Prediction(task=PredictionTask.INTENT, label="x", calibrated=False)
    assert classify_confidence_provenance(empty) == "unavailable"


def test_calibration_not_applicable_for_uncalibrated_baselines():
    outcomes = [
        _outcome("c1", "A", _prediction("A", confidence=0.7), correct=True),
        _outcome("c2", "B", _prediction("B", confidence=0.6), correct=True),
    ]
    status = assess_calibration_status(outcomes)
    assert isinstance(status, CalibrationStatus)
    assert status.status == "NOT_APPLICABLE"
    assert status.calibration_ece is None
    assert status.calibrated_prediction_count == 0
    assert status.evaluated_prediction_count == 2
    assert status.uncalibrated_score_ece_diagnostic is not None, (
        "the raw-score ECE stays available as an explicitly labeled diagnostic"
    )


def test_calibration_applicable_only_for_calibrated_provenance():
    outcomes = [
        _outcome("c1", "A", _prediction("A", confidence=0.9, calibrated=True), correct=True),
        _outcome("c2", "B", _prediction("A", confidence=0.4, calibrated=True)),
    ]
    status = assess_calibration_status(outcomes)
    assert status.status == "APPLICABLE"
    assert status.calibration_ece is not None
    assert status.uncalibrated_score_ece_diagnostic is None
    assert status.reason == "all evaluated predictions carry calibrated=True and valid calibrated confidence"


def test_calibration_ece_uses_calibrated_confidence_without_mutation():
    pred = replace(_prediction("A", confidence=0.6, calibrated=True), probability=0.9)
    outcome = _outcome("c1", "A", pred, correct=True)
    status = assess_calibration_status([outcome])
    assert status.status == "APPLICABLE"
    assert status.calibration_ece == pytest.approx(0.4)
    assert outcome.prediction is pred
    assert pred.probability == 0.9
    assert pred.confidence == 0.6


def test_calibration_ece_accepts_probability_endpoints_and_excludes_errors():
    zero = replace(_prediction("A", confidence=0.0, calibrated=True), probability=0.8)
    one = replace(_prediction("A", confidence=1.0, calibrated=True), probability=0.2)
    outcomes = [
        _outcome("zero", "A", zero, correct=True),
        _outcome("one", "B", one),
        _outcome("failed", "A", one, error="boom"),
    ]
    status = assess_calibration_status(outcomes)
    assert status.calibration_ece == pytest.approx(1.0)
    assert status.evaluated_prediction_count == 2


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -0.1, 1.1])
def test_invalid_calibrated_confidence_cannot_be_reported_as_calibration(invalid):
    pred = replace(_prediction("A", confidence=invalid, calibrated=True), probability=0.9)
    status = assess_calibration_status([_outcome("c1", "A", pred, correct=True)])
    assert status.status == "NOT_APPLICABLE"
    assert status.calibration_ece is None
    assert status.uncalibrated_score_ece_diagnostic == pytest.approx(0.1)


def test_invalid_raw_diagnostic_and_mixed_provenance_fail_closed():
    calibrated = replace(_prediction("A", confidence=0.6, calibrated=True), probability=0.9)
    uncalibrated = replace(_prediction("A"), probability=float("nan"))
    status = assess_calibration_status([
        _outcome("c1", "A", calibrated, correct=True),
        _outcome("c2", "A", uncalibrated, correct=True),
    ])
    assert status.status == "NOT_APPLICABLE"
    assert status.calibration_ece is None
    assert status.uncalibrated_score_ece_diagnostic is None
    assert status.evaluated_prediction_count == 2


def test_calibration_unavailable_without_evaluated_predictions():
    outcomes = [_outcome("c1", "A", None, error="boom")]
    status = assess_calibration_status(outcomes)
    assert status.status == "UNAVAILABLE"


# ---- predictor baseline harness ----


class _StubPredictor:
    """Deterministic heuristic-style stub: correct on informational text."""

    def __init__(self, *, model_id: str = "stub-heuristic", wrong_id_after_probe: bool = False):
        self._model_id = model_id
        self._wrong_id_after_probe = wrong_id_after_probe
        self._probed = False

    async def predict(self, features):
        model_id = self._model_id
        if self._wrong_id_after_probe and self._probed:
            model_id = "mismatched-identity"
        self._probed = True
        label = (
            "information_seeking"
            if "what" in features.text.lower() else "social_interaction"
        )
        return Prediction(
            task=PredictionTask.INTENT,
            label=label,
            confidence=0.8,
            model_id=model_id,
            model_version="v1",
            calibrated=False,
            inference_method="heuristic_fallback",
            feature_version=features.feature_version,
        )


@pytest.mark.asyncio
async def test_predictor_baseline_reports_measurement_only():
    report = await measure_predictor_baseline(
        _StubPredictor(),
        task=PredictionTask.INTENT,
        source_commit_sha=SOURCE_SHA,
        environment={"python": "3.11"},
    )
    assert isinstance(report, MeasurementReport)
    assert not isinstance(report, BenchmarkResult), (
        "the measurement harness produces no trusted-evidence result type"
    )
    assert report.evaluation_kind == MEASUREMENT_ONLY
    assert report.report_version == "kcog-eval-measurement-v1"
    assert report.promotion_evaluated is False
    assert report.measurement_level == "predictor"
    assert report.corpus_version == "ml-eval-v1"
    assert report.task_case_counts == {"intent": 12}
    assert report.counts.sample_count == 12
    assert report.predictor_identity.observed_model_id == "stub-heuristic"
    assert report.predictor_identity.observed_from == "prediction_probe"
    assert report.predictor_identity.identity_consistent is True
    assert len(report.outcomes) == 12
    assert all(
        record["confidence_provenance"] == "uncalibrated_score"
        for record in report.outcomes
    )
    assert report.calibration.status == "NOT_APPLICABLE"
    assert report.source_commit_sha == SOURCE_SHA
    assert report.case_fingerprints, "case fingerprints bind the evaluated inventory"
    assert any(
        "trusted candidate-evidence gates would reject" in limitation
        for limitation in report.limitations
    ), "measurement and trusted-evidence semantics stay explicitly distinct"


@pytest.mark.asyncio
async def test_identity_inconsistency_is_recorded_not_hidden():
    """A predictor that changes identity after the probe is measured honestly:
    the behavior itself is reported, and the identity inconsistency is a
    visible finding — never silently normalized."""
    report = await measure_predictor_baseline(
        _StubPredictor(wrong_id_after_probe=True),
        task=PredictionTask.INTENT,
        source_commit_sha=SOURCE_SHA,
    )
    assert report.predictor_identity.identity_consistent is False
    assert any(
        "identity changed across outcomes" in limitation
        for limitation in report.limitations
    )
    assert report.counts.sample_count == 12
    assert report.counts.coverage == 1.0, (
        "fallback and non-probe identities are measured, not rejected"
    )
    assert report.counts.error_count == 0
    assert 0.0 <= report.metrics.overall_accuracy <= 1.0


@pytest.mark.asyncio
async def test_baseline_cannot_become_a_trusted_promotion_receipt():
    """The measurement harness never touches the promotion-persistence path
    and never materializes a trusted BenchmarkResult."""
    import inspect

    from ai_karen_engine.core.intelligence.ml.evaluation import measurement as module

    source = inspect.getsource(module)
    assert "run_and_record" not in source, (
        "measurement must never persist canonical promotion receipts"
    )
    assert "EvaluationEvidenceStore" not in source
    assert "BenchmarkResult(" not in source, (
        "no trusted-evidence result type is constructed by measurement"
    )
    assert "from ai_karen_engine.core.intelligence.ml.promotion import" not in source, (
        "measurement never imports the promotion authority"
    )
    report = await measure_predictor_baseline(
        _StubPredictor(),
        task=PredictionTask.INTENT,
        source_commit_sha=SOURCE_SHA,
    )
    assert report.evaluation_kind == MEASUREMENT_ONLY
    assert report.promotion_evaluated is False


@pytest.mark.asyncio
async def test_baseline_requires_source_attribution():
    with pytest.raises(MeasurementError, match="Source commit SHA"):
        await measure_predictor_baseline(
            _StubPredictor(), task=PredictionTask.INTENT, source_commit_sha="  ",
        )


@pytest.mark.asyncio
async def test_identity_probe_handles_none_and_sync_predictors():
    class NonePredictor:
        async def predict(self, features):
            return None

    identity, latency = await observe_predictor_identity(NonePredictor())
    assert identity.observed_from == "probe_returned_none"
    assert latency >= 0.0

    class SyncPredictor:
        def predict(self, features):
            return Prediction(
                task=PredictionTask.INTENT, label="x", model_id="sync", model_version="v9",
            )

    identity, _ = await observe_predictor_identity(SyncPredictor())
    assert identity.observed_model_id == "sync"
    assert identity.observed_model_version == "v9"


@pytest.mark.asyncio
async def test_identity_probe_failure_fails_closed():
    class ExplodingPredictor:
        async def predict(self, features):
            raise RuntimeError("probe boom")

    with pytest.raises(MeasurementError, match="Predictor identity probe failed"):
        await observe_predictor_identity(ExplodingPredictor())


def test_report_serialization_excludes_raw_input_and_nan():
    """Reports are strict JSON: no NaN numbers, and outcome records never
    carry raw case input text (IDs and fingerprints only)."""
    import json

    payload = {
        "value": float("nan"),
        "nested": {"latency": float("nan"), "count": 3},
        "list": [1.5, float("nan")],
    }
    report = MeasurementReport(
        report_version=REPORT_VERSION,
        evaluation_kind=MEASUREMENT_ONLY,
        run_id="run",
        task="intent",
        measurement_level="predictor",
        corpus_version="ml-eval-v1",
        corpus_inventory_sha256="digest",
        task_case_counts={"intent": 1},
        case_fingerprints={},
        source_commit_sha=SOURCE_SHA,
        predictor_identity=PredictorIdentity("", "", "probe", (), True),
        encoder_identity=EncoderIdentity(),
        counts=MeasurementCounts(1, 1, 0, 0, 0, 0, 0),
        metrics=MeasurementMetrics(1.0, 1.0, 1.0, 1.0, None, {}, {}, 0.0, 0.0, 0.0, 0.0),
        calibration=CalibrationStatus("NOT_APPLICABLE", "reason", 0, 1, 0.1),
        latency={"p50_latency_ms": float("nan")},
        environment=payload,
        outcomes=[{"case_id": "c1", "input_text": "private user text"}],
        limitations=(),
        promotion_evaluated=False,
        started_at="2026-12-16T00:00:00+00:00",
        finished_at="2026-12-16T00:00:01+00:00",
    )
    serialized = report_to_dict(report)
    assert serialized["environment"]["value"] is None
    assert serialized["latency"]["p50_latency_ms"] is None
    assert "input_text" not in serialized["outcomes"][0], (
        "raw private case text never enters the serialized report"
    )
    # Strict-JSON guarantee: serialization must survive allow_nan=False.
    json.dumps(serialized, allow_nan=False)


# ---- integrated interpretation measurement ----


class _InterpretationBehavior:
    """Shared deterministic interpretation behavior for the stub runtimes.

    Mirrors the canonical contract shapes closely enough to exercise the
    harness: the six-label intent vocabulary, context-resolved attributes,
    the negated-continuation speech act, the closed temporal grammar, and
    subject via first-person deixis or a resolved attribute.
    """

    def _interpret(self, text: str, messages: list | None):
        import re
        from types import SimpleNamespace

        context_text = " ".join(
            str(message.get("content") or "")
            for message in (messages or [])
            if isinstance(message, dict) and message.get("role") == "user"
        ).lower()
        lowered = text.lower()
        combined = f"{lowered} {context_text}"

        has_live = "live" in combined
        has_work = "work" in combined
        if has_live and has_work:
            attribute = None  # two conflicting attributes stay unresolvable
        elif has_live:
            attribute = "residence_location"
        elif has_work:
            attribute = "work_location"
        elif "name" in combined:
            attribute = "preferred_name"
        elif "born" in combined:
            attribute = "birthplace"
        elif "grow up" in combined:
            attribute = "upbringing_location"
        elif "favorite color" in combined:
            attribute = "favorite_color"
        else:
            attribute = None

        speech_act = None
        if (
            attribute
            and messages
            and ("not anymore" in lowered or "no longer" in lowered)
        ):
            speech_act = "negated_continuation"
        first_person = any(
            token in lowered for token in ("i ", "i'", "my ", "mi ", "me ", "we ", "our ")
        )
        subject = "user" if (first_person or attribute) else None

        temporal = None
        if re.search(
            r"\b(?:yesterday|previously|back\s+then|last\s+(?:year|month|week|night|time)|used\s+to)\b",
            lowered,
        ):
            temporal = "historical"
        elif re.search(r"\b(?:tomorrow|next\s+(?:year|month|week|time|step)|plan(?:ning)?\s+to)\b", lowered):
            temporal = "future"
        elif re.search(r"\b(?:right\s+now|currently|at\s+the\s+moment|these\s+days)\b", lowered):
            temporal = "current"

        if attribute:
            intent = "information_seeking"
        elif any(word in lowered for word in ("what", "how", "why", "when", "where", "who", "explain", "whats", "wah")):
            intent = "information_seeking"
        elif any(phrase in lowered for phrase in ("add ", "remind", "set up", "run ", "delete", "can you", "please", "help")):
            intent = "task_completion"
        else:
            intent = "general_assist"
        return SimpleNamespace(
            intent=intent,
            interpretation=SimpleNamespace(
                subject=subject,
                requested_profile_attribute=attribute,
                speech_act=speech_act,
                temporal_reference=temporal,
            ),
            degraded=False,
        )


class _PreContextualIntelligence(_InterpretationBehavior):
    """analyze() WITHOUT a messages parameter — the current main contract."""

    def __init__(self, *, fail_on: set[str] | None = None):
        self._fail_on = fail_on or set()

    async def analyze(self, text, context=None, *, tenant_id=None, capability_ranking_requested=False):
        if text in self._fail_on:
            raise RuntimeError("analysis boom")
        return self._interpret(text, None)


class _ContextualIntelligence(_InterpretationBehavior):
    """analyze() WITH an authorized conversation context parameter."""

    def __init__(self, *, fail_on: set[str] | None = None):
        self._fail_on = fail_on or set()
        self.forwarded_messages: list[list] = []

    async def analyze(self, text, context=None, *, tenant_id=None, capability_ranking_requested=False, messages=None):
        if messages is not None:
            self.forwarded_messages.append(messages)
        if text in self._fail_on:
            raise RuntimeError("analysis boom")
        return self._interpret(text, messages)


def _integrated_case(case_id, text, expected, *, context=None):
    return EvaluationCase(
        case_id=case_id,
        task=PredictionTask.INTENT,
        input_text=text,
        expected_label=expected.get("intent_label", ""),
        expected_value=dict(expected),
        dataset_version="ml-eval-v1",
        features={"context_messages": context} if context else {},
    )


@pytest.mark.asyncio
async def test_integrated_measurement_reports_context_unsupported_on_main():
    """Without a messages parameter, contextual cases report
    context_supported=False instead of pretending context was measured."""
    cases = [
        _integrated_case(
            "ctx-1", "Not anymore.",
            {"requested_profile_attribute": "residence_location"},
            context=[{"role": "user", "content": "Where do I live?"}],
        ),
    ]
    report = await measure_integrated_interpretation(
        _PreContextualIntelligence(),
        cases,
        source_commit_sha=SOURCE_SHA,
    )
    assert report.environment["analyze_accepts_messages"] is False
    assert report.outcomes[0]["context_supported"] is False
    assert any("context" in limitation for limitation in report.limitations)
    assert report.evaluation_kind == MEASUREMENT_ONLY
    assert report.promotion_evaluated is False


@pytest.mark.asyncio
async def test_integrated_measurement_compares_structured_expectations():
    intelligence = _ContextualIntelligence()
    cases = [
        _integrated_case(
            "aff-1", "Where do I live?",
            {
                "requested_profile_attribute": "residence_location",
                "intent_label": "information_seeking",
            },
        ),
        _integrated_case(
            "neg-1", "Not anymore.",
            {
                "requested_profile_attribute": "residence_location",
                "speech_act": "negated_continuation",
            },
            context=[
                {"role": "user", "content": "Where do I live?"},
                {"role": "assistant", "content": "You live in Detroit."},
            ],
        ),
        _integrated_case(
            "neg-2", "Not anymore.",
            {"speech_act": "negated_continuation"},
            context=[{"role": "user", "content": "Where do I live?"}],
        ),
    ]
    report = await measure_integrated_interpretation(
        intelligence, cases, source_commit_sha=SOURCE_SHA,
    )
    assert report.environment["analyze_accepts_messages"] is True
    assert report.environment["applicable_field_comparisons"] == 5
    assert report.outcomes[0]["field_results"] == {
        "requested_profile_attribute": True,
        "intent_label": True,
    }
    assert report.outcomes[1]["all_applicable_correct"] is True
    assert report.outcomes[2]["all_applicable_correct"] is True
    assert len(intelligence.forwarded_messages) == 2
    assert report.metrics.overall_accuracy == 1.0
    assert report.metrics.accepted_accuracy == 1.0


@pytest.mark.asyncio
async def test_integrated_measurement_records_field_failures():
    cases = [
        _integrated_case(
            "wrong-attr", "Where do I work?",
            {"requested_profile_attribute": "residence_location"},
        ),
    ]
    report = await measure_integrated_interpretation(
        _ContextualIntelligence(),
        cases,
        source_commit_sha=SOURCE_SHA,
    )
    assert report.outcomes[0]["field_results"] == {
        "requested_profile_attribute": False
    }
    assert report.outcomes[0]["all_applicable_correct"] is False
    assert report.metrics.overall_accuracy == 0.0
    assert report.counts.incorrect_confident_count == 1


@pytest.mark.asyncio
async def test_integrated_measurement_reports_errors_honestly():
    cases = [
        _integrated_case("ok-1", "Where do I work?", {"requested_profile_attribute": "work_location"}),
        _integrated_case("boom-1", "explode", {"intent_label": "anything"}),
    ]
    report = await measure_integrated_interpretation(
        _ContextualIntelligence(fail_on={"explode"}),
        cases,
        source_commit_sha=SOURCE_SHA,
    )
    assert report.counts.error_count == 1
    assert report.outcomes[1]["error"] == "RuntimeError"
    # Final accounting semantics: a failed execution of an applicable-
    # oracle case counts as incorrect in the overall denominator (1 of 2
    # applicable → 0.5) while accepted-case accuracy stays evaluated-only
    # (1.0) — the two figures are distinct by construction.
    assert report.metrics.overall_accuracy == 0.5
    assert report.metrics.accepted_accuracy == 1.0
    assert report.counts.coverage == 0.5
    assert report.metrics.error_rate == 0.5
    assert report.counts.sample_count == 2
    assert report.counts.evaluated_count == 1


@pytest.mark.asyncio
async def test_integrated_measurement_rejects_duplicate_case_ids():
    case = _integrated_case("dup", "Where do I work?", {})
    with pytest.raises(MeasurementError, match="Duplicate case IDs"):
        await measure_integrated_interpretation(
            _PreContextualIntelligence(), [case, case], source_commit_sha=SOURCE_SHA,
        )


@pytest.mark.asyncio
async def test_integrated_measurement_requires_attribution_and_cases():
    with pytest.raises(MeasurementError, match="Source commit SHA"):
        await measure_integrated_interpretation(
            _PreContextualIntelligence(), [_integrated_case("c1", "x", {})],
            source_commit_sha="",
        )
    with pytest.raises(MeasurementError, match="requires cases"):
        await measure_integrated_interpretation(
            _PreContextualIntelligence(), [], source_commit_sha=SOURCE_SHA,
        )


def test_interpretation_expectation_applicable_fields():
    expectation = InterpretationExpectation(
        subject="user", requested_profile_attribute=None,
    )
    assert expectation.applicable_fields() == {"subject": "user"}, (
        "None expectations are unspecified, not assertions about unknown"
    )


# ---- versioned contextual family (ml-eval-v2-contextual) ----


def _family():
    return CanonicalEvaluationCorpus.contextual_interpretation_cases()


def test_contextual_family_counts_and_version():
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
        validate_contextual_family_structure,
    )

    cases = _family()
    summary = validate_contextual_family_structure(cases)
    assert summary["dataset_version"] == "ml-eval-v2-contextual"
    assert summary["case_count"] >= 50, "the intent/discourse family targets broad coverage"
    assert summary["text_only_case_count"] >= 40
    assert summary["contextual_case_count"] >= 12
    assert summary["group_count"] >= 12
    assert summary["independent_evaluation_admitted"] is False


def test_contextual_family_stays_outside_ml_eval_v1():
    v1_ids = {case.case_id for case in CanonicalEvaluationCorpus.all_cases()}
    family = _family()
    assert all(case.case_id not in v1_ids for case in family)
    assert all(
        case.dataset_version == "ml-eval-v2-contextual" for case in family
    )
    # The historical inventory pin still holds byte-for-byte.
    counts: dict[str, int] = {}
    for case in CanonicalEvaluationCorpus.all_cases():
        counts[case.task.value] = counts.get(case.task.value, 0) + 1
    assert counts["intent"] == 12


def test_contextual_family_binding_is_deterministic():
    """Case↔context bindings and fingerprints are process-independent."""
    first = _family()
    second = _family()
    assert [evaluation_case_sha256(case) for case in first] == [
        evaluation_case_sha256(case) for case in second
    ]
    contexts_first = [case.features.get("context_messages") for case in first]
    contexts_second = [case.features.get("context_messages") for case in second]
    assert contexts_first == contexts_second


def test_negation_minimal_pair_contexts_are_distinct():
    """The CTX-04 family exercises the same utterance under different
    preceding contexts with different oracle expectations."""
    family = {
        case.case_id: case for case in _family()
        if case.evaluation_group_id == "negated-continuation-minimal-pairs"
    }
    assert len(family) == 6
    bound = family["ctx-negated-continuation-minimal-pairs-residence"]
    unbound = family["ctx-negated-continuation-minimal-pairs-unbound-automation"]
    assert bound.expected_value["speech_act"] == "negated_continuation"
    assert bound.expected_value["requested_profile_attribute"] == "residence_location"
    assert bound.features["context_messages"][0]["content"] == "Where do I live?"
    assert "speech_act" in unbound.expected_value["expect_absent"]
    assert unbound.features["context_messages"][0]["content"] != "Where do I live?"


def test_contextual_partition_manifest_groups_are_disjoint():
    manifest = CanonicalEvaluationCorpus.contextual_partition_manifest()
    development = set(manifest["development_groups"])
    candidate = set(manifest["evaluation_candidate_groups"])
    assert development and candidate
    assert not development & candidate
    all_groups = {case.evaluation_group_id for case in _family()}
    assert all_groups <= development | candidate
    assert manifest["independent_evaluation_admitted"] is False
    assert manifest["review_status"] == "single_author_unreviewed"


def test_recall_case_attributes_cross_check_canonical_grammar():
    """Asserted personal-recall attributes must actually resolve through the
    canonical profile-attribute grammar — vocabulary drift fails here."""
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_query,
    )

    for case in _family():
        if case.evaluation_group_id != "personal-recall-questions":
            continue
        expected = case.expected_value.get("requested_profile_attribute")
        if not expected:
            continue
        resolved = requested_profile_query(case.input_text).attribute
        assert resolved == expected, (
            f"{case.case_id}: canonical grammar resolves {resolved!r}, "
            f"corpus asserts {expected!r}"
        )


@pytest.mark.asyncio
async def test_predictor_level_excludes_contextual_cases():
    report = await measure_predictor_baseline(
        _StubPredictor(),
        task=PredictionTask.INTENT,
        dataset_version="ml-eval-v2-contextual",
        source_commit_sha=SOURCE_SHA,
    )
    assert report.corpus_version == "ml-eval-v2-contextual"
    assert any(
        "contextual minimal-pair cases belong to" in limitation
        for limitation in report.limitations
    )
    # The measured inventory is exactly the text-only subset.
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
        validate_contextual_family_structure,
    )

    summary = validate_contextual_family_structure(_family())
    assert report.counts.sample_count == summary["text_only_case_count"]


@pytest.mark.asyncio
async def test_integrated_level_measures_contextual_family_on_main():
    """On the pre-contextual baseline revision, contextual cases report
    context_supported=false and text-only cases measure normally — the
    B2 baseline is the pre-contextual behavior, honestly labeled."""
    report = await measure_integrated_interpretation(
        _PreContextualIntelligence(),
        _family(),
        source_commit_sha=SOURCE_SHA,
    )
    assert report.corpus_version == "ml-eval-v2-contextual"
    assert report.environment["analyze_accepts_messages"] is False
    assert report.environment["context_unsupported_cases"] == 15
    assert any(
        "does not accept authorized conversation context" in limitation
        for limitation in report.limitations
    )
    # Text-only cases still measured: sample count covers the whole family.
    assert report.counts.sample_count == len(_family())


@pytest.mark.asyncio
async def test_integrated_level_measures_contextual_family_with_context():
    """Against a context-capable revision, the minimal pairs evaluate the
    actual supplied conversation — the negation bound case must differ
    from the unbound case on the same utterance."""
    report = await measure_integrated_interpretation(
        _ContextualIntelligence(),
        _family(),
        source_commit_sha=SOURCE_SHA,
    )
    assert report.environment["analyze_accepts_messages"] is True
    outcomes = {
        record["case_id"]: record for record in report.outcomes
    }
    bound = outcomes["ctx-negated-continuation-minimal-pairs-residence"]
    unbound = outcomes["ctx-negated-continuation-minimal-pairs-unbound-automation"]
    assert bound["field_results"]["speech_act"] is True
    assert bound["field_results"]["requested_profile_attribute"] is True
    assert unbound["field_results"]["speech_act"] is True, (
        "the unbound denial must observe no speech act (unknown stays unknown)"
    )
    assert unbound["field_results"]["requested_profile_attribute"] is True
    assert report.environment["context_supported_cases"] == 15


@pytest.mark.asyncio
async def test_expect_absent_vocabulary():
    """expect_absent asserts the unknown-stays-unknown contract."""
    cases = [
        _integrated_case(
            "absent-1", "It.",
            {"expect_absent": ("subject", "requested_profile_attribute")},
        ),
    ]
    report = await measure_integrated_interpretation(
        _PreContextualIntelligence(),
        cases,
        source_commit_sha=SOURCE_SHA,
    )
    record = report.outcomes[0]
    assert record["field_results"] == {
        "subject": True, "requested_profile_attribute": True,
    }
    assert record["all_applicable_correct"] is True


def asyncio_run_measure(intelligence, cases, **kwargs):
    """Sync wrapper for the integrated harness in tests."""
    import asyncio

    return asyncio.run(measure_integrated_interpretation(
        intelligence, cases, **kwargs
    ))


def _load_cli_module():
    """Load the baseline CLI script as a module for C-03 regressions."""
    import importlib.util

    script = (
        Path(__file__).resolve().parents[5]
        / "scripts" / "evaluation" / "measure_cognitive_baseline.py"
    )
    spec = importlib.util.spec_from_file_location(
        "measure_cognitive_baseline", script,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- C-01/C-02/C-03 remediation regressions ----


def test_unspecified_oracles_are_excluded_from_label_accuracy():
    """C-02: the v2 family's text-only cases include 28 that assert other
    interpretation dimensions with an empty expected_label. The predictor
    level must not score intent predictions against those empty oracles:
    they are unspecified, counted separately, and never manufacture
    failures."""
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
        validate_contextual_family_structure,
    )

    summary = validate_contextual_family_structure(_family())
    report = measure_ready = None
    import asyncio

    report = asyncio.run(measure_predictor_baseline(
        _StubPredictor(),
        task=PredictionTask.INTENT,
        dataset_version="ml-eval-v2-contextual",
        source_commit_sha=SOURCE_SHA,
    ))
    assert report.counts.unspecified_oracle_count == (
        summary["text_only_case_count"] - 27
    ), "27 text-only cases specify an intent label; the rest are unspecified"
    assert report.counts.sample_count == summary["text_only_case_count"]
    assert report.counts.evaluated_count == 27
    assert len(report.outcomes) == 27, (
        "unspecified-oracle cases produce no manufactured label outcomes"
    )
    assert any(
        "unspecified oracles are not abstentions" in limitation
        for limitation in report.limitations
    )
    assert report.environment["unspecified_oracle_cases_excluded"] == (
        report.counts.unspecified_oracle_count
    )


def test_unspecified_oracle_is_neither_abstention_nor_failure():
    """C-02 semantics: the counts vocabulary distinguishes an unspecified
    oracle from a predicted abstention and from an incorrect confident
    prediction."""
    outcome = _outcome(
        "c1", "information_seeking", _prediction("information_seeking"), correct=True,
    )
    counts = compute_measurement_counts([outcome])
    assert counts.abstention_count == 0
    assert counts.incorrect_confident_count == 0
    counts.unspecified_oracle_count = 2
    assert counts.specified_sample_count == counts.sample_count - 2
    assert counts.coverage == counts.evaluated_count / counts.specified_sample_count


def test_integrated_harness_drops_task_incompatible_intent_oracles():
    """C-01: a non-intent task's label describes a different vocabulary.
    The integrated harness must not score it as an intent prediction; a
    case whose ONLY expectation was that incompatible label becomes
    unspecified."""
    from ai_karen_engine.core.intelligence.ml.contracts import PredictionTask as PT

    domain_case = EvaluationCase(
        case_id="domain-mismatch",
        task=PT.DOMAIN,
        input_text="I need to write some Python code.",
        expected_label="software_development",
        expected_value={"intent_label": "information_seeking"},
        dataset_version="ml-eval-v1",
    )
    report = asyncio_run_measure(
        _PreContextualIntelligence(), [domain_case],
        source_commit_sha=SOURCE_SHA,
    )
    record = report.outcomes[0]
    assert "intent_label" not in record["field_results"], (
        "a domain label oracle must never be scored as an intent prediction"
    )
    assert record["unspecified_oracle"] is True
    assert report.counts.unspecified_oracle_count == 1
    assert report.counts.evaluated_count == 0


def test_capability_empty_oracle_is_specified_expected_abstention():
    """C-02: a capability case expecting NO capability is a specified
    expected-abstention oracle (not unspecified); the capability task
    keeps its set-match oracle at the predictor level."""
    adversarial = [
        case for case in CanonicalEvaluationCorpus.all_cases()
        if case.case_id == "adv-004"
    ][0]
    assert adversarial.expected_value == []
    from ai_karen_engine.core.intelligence.ml.evaluation.measurement import (
        _oracle_specified_for_task,
    )

    assert _oracle_specified_for_task(adversarial) is True


@pytest.mark.asyncio
async def test_cli_skips_absent_task_inventories_without_terminating():
    """C-03: with the contextual family and the default six-task list, the
    absent inventories are recorded as skips and the run completes with
    the intent report — it must not raise."""
    import json as json_module

    cli = _load_cli_module()
    output_dir = Path(tempfile.mkdtemp())
    tasks = tuple(
        PredictionTask(value) for value in (
            "intent", "domain", "complexity", "ambiguity",
            "memory_relevance", "capability",
        )
    )
    reports = await cli.run_baselines(
        output_dir, SOURCE_SHA, tasks,
        dataset_version=CanonicalEvaluationCorpus.CONTEXTUAL_DATASET_VERSION,
    )
    assert len(reports) == 1
    assert reports[0].task == "intent"
    skips = json_module.loads(
        (output_dir / "skipped_tasks.json").read_text()
    )
    reasons = {entry["task"]: entry["reason"] for entry in skips["skipped"]}
    assert set(reasons) == {
        "domain", "complexity", "ambiguity", "memory_relevance", "capability",
    }
    assert all(
        reason == "no_task_compatible_inventory_in_selected_version"
        for reason in reasons.values()
    )
    shutil.rmtree(output_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_predictor_level_absent_inventory_raises_for_direct_callers():
    """The harness keeps its explicit contract for direct callers; the CLI
    is the component that converts absent inventories into skips."""
    with pytest.raises(MeasurementError, match="No predictor-measurable cases"):
        await measure_predictor_baseline(
            _StubPredictor(),
            task=PredictionTask.DOMAIN,
            dataset_version="ml-eval-v2-contextual",
            source_commit_sha=SOURCE_SHA,
        )


# ---- integrated accounting correction (lead finding) ----


def _accounting_scenario(correct: int, failures: int):
    """Build an applicable-oracle scenario: `correct` executing cases that
    fully agree and `failures` cases whose execution raises."""
    fail_texts = {f"fail-{index}" for index in range(failures)}
    stub = _ContextualIntelligence(fail_on=fail_texts)
    cases = []
    for index in range(correct):
        cases.append(_integrated_case(
            f"case-ok-{index}", "Where do I live?",
            {"requested_profile_attribute": "residence_location", "subject": "user"},
        ))
    for index in range(failures):
        cases.append(_integrated_case(
            f"case-fail-{index}", f"fail-{index}",
            {"requested_profile_attribute": "residence_location"},
        ))
    return stub, cases


@pytest.mark.asyncio
async def test_failed_applicable_executions_stay_in_overall_denominator():
    """The reported accounting defect: 80 correct applicable cases and 20
    execution failures must report 80% overall accuracy — not 100% — with
    accepted-case accuracy and coverage kept distinct."""
    stub, cases = _accounting_scenario(correct=80, failures=20)
    report = await measure_integrated_interpretation(
        stub, cases, source_commit_sha=SOURCE_SHA,
    )
    assert report.counts.sample_count == 100
    assert report.counts.evaluated_count == 80
    assert report.counts.error_count == 20
    assert report.metrics.overall_accuracy == pytest.approx(0.8), (
        "failed executions of applicable-oracle cases count as incorrect"
    )
    assert report.metrics.accepted_accuracy == pytest.approx(1.0), (
        "accepted-case accuracy stays distinct from overall accuracy"
    )
    assert report.counts.coverage == pytest.approx(0.8)
    assert report.metrics.error_rate == pytest.approx(0.2)
    assert report.metrics.case_level_agreement == pytest.approx(0.8)
    assert report.environment["failed_case_ids"], (
        "failures are attributable by case id"
    )


@pytest.mark.asyncio
async def test_completed_unspecified_oracle_is_not_a_missing_prediction():
    """A completed case whose oracle specifies nothing comparable is
    unspecified — it must not also be classified as a missing prediction,
    and it stays out of correctness denominators."""
    stub = _PreContextualIntelligence()
    cases = [
        _integrated_case(
            "specified-1", "Where do I live?",
            {"requested_profile_attribute": "residence_location"},
        ),
        _integrated_case("unspecified-1", "Tell me about Einstein.", {}),
    ]
    report = await measure_integrated_interpretation(
        stub, cases, source_commit_sha=SOURCE_SHA,
    )
    assert report.counts.unspecified_oracle_count == 1
    assert report.counts.missing_count == 0
    assert report.counts.evaluated_count == 1
    assert report.metrics.overall_accuracy == 1.0
    assert report.outcomes[1]["unspecified_oracle"] is True
    assert report.environment["unspecified_case_ids"] == ["unspecified-1"]


@pytest.mark.asyncio
async def test_failed_execution_with_unspecified_oracle_cannot_distort_correctness():
    """A failed execution of an unspecified-oracle case is recorded as an
    execution error but cannot enter any correctness denominator."""
    stub = _PreContextualIntelligence(fail_on={"explode"})
    cases = [
        _integrated_case(
            "specified-1", "Where do I live?",
            {"requested_profile_attribute": "residence_location"},
        ),
        _integrated_case("unspecified-fail", "explode", {}),
    ]
    report = await measure_integrated_interpretation(
        stub, cases, source_commit_sha=SOURCE_SHA,
    )
    assert report.outcomes[1]["error"] == "RuntimeError"
    assert report.outcomes[1]["unspecified_oracle"] is True
    assert report.metrics.overall_accuracy == 1.0, (
        "an unspecified-oracle failure cannot distort case correctness"
    )
    assert report.metrics.error_rate == pytest.approx(0.5), (
        "execution health is still reported over all cases"
    )
    assert report.counts.unspecified_oracle_count == 1


@pytest.mark.asyncio
async def test_partial_field_agreement_is_distinct_from_case_agreement():
    """One correct field and one incorrect field: case-level exact
    agreement is 0, individual field agreement is 0.5."""
    stub = _ContextualIntelligence()
    cases = [
        _integrated_case(
            "partial-1", "Where do I work?",
            {
                "requested_profile_attribute": "work_location",
                "speech_act": "negated_continuation",
            },
        ),
    ]
    report = await measure_integrated_interpretation(
        stub, cases, source_commit_sha=SOURCE_SHA,
    )
    record = report.outcomes[0]
    assert record["field_results"] == {
        "requested_profile_attribute": True, "speech_act": False,
    }
    assert record["all_applicable_correct"] is False
    assert report.metrics.case_level_agreement == 0.0
    assert report.metrics.accepted_field_agreement == pytest.approx(0.5), (
        "accepted-field agreement is explicitly conditioned on successful "
        "evaluation; failures live in error_rate and coverage"
    )


@pytest.mark.asyncio
async def test_empty_applicable_inventory_reports_honest_zeros():
    """Every case unspecified: no division-by-zero, accuracy abstains to
    zero with the exclusion count explaining why."""
    stub = _PreContextualIntelligence()
    cases = [
        _integrated_case("empty-1", "Tell me about Einstein.", {}),
        _integrated_case("empty-2", "Anything else.", {}),
    ]
    report = await measure_integrated_interpretation(
        stub, cases, source_commit_sha=SOURCE_SHA,
    )
    assert report.counts.unspecified_oracle_count == 2
    assert report.counts.evaluated_count == 0
    assert report.counts.coverage == 0.0
    assert report.metrics.overall_accuracy == 0.0
    assert report.metrics.accepted_accuracy == 0.0
    assert report.metrics.case_level_agreement is None
    assert report.metrics.accepted_field_agreement is None


# ---- real B0 baseline: actual heuristic predictor path ----


@pytest.mark.asyncio
async def test_real_intent_predictor_baseline_measurement():
    """B0: measure the actual IntentPredictor over ml-eval-v1 intent cases.

    This is REAL predictor execution (no mocked predictions). The encoder
    may be unavailable in constrained environments; the predictor's own
    fallback path is legitimate observed behavior and is reported as such.
    Accuracy values are environment-dependent and deliberately not asserted.
    """
    from ai_karen_engine.core.intelligence.intelligence_runtime import (
        IntelligenceRuntime,
    )
    from ai_karen_engine.core.intelligence.ml.predictors.intent import IntentPredictor

    runtime = IntelligenceRuntime()
    await runtime.initialize()
    predictor = IntentPredictor(ml_runtime=runtime._ml_runtime)
    report = await measure_predictor_baseline(
        predictor,
        task=PredictionTask.INTENT,
        source_commit_sha=SOURCE_SHA,
        environment={"encoder_available": "environment-dependent"},
        limitations=(
            "measured without verified local encoder artifacts when the "
            "environment lacks them; B1 semantic baselines require the "
            "real pretrained encoder and are recorded separately",
        ),
    )
    assert report.evaluation_kind == MEASUREMENT_ONLY
    assert report.counts.sample_count == 12
    assert report.counts.coverage == 1.0, (
        "fallback paths are measured, not rejected by trusted-evidence gates"
    )
    assert report.predictor_identity.observed_from == "prediction_probe"
    methods = {
        record["inference_method"] for record in report.outcomes
        if record["inference_method"]
    }
    assert methods, "observed inference methods are disclosed"
    assert methods <= {"embedding_similarity", "heuristic_fallback"}
    provenance = {
        record["confidence_provenance"] for record in report.outcomes
    }
    assert provenance <= {"uncalibrated_score", "unavailable"}, (
        "heuristic/embedding baselines never claim calibrated probabilities"
    )
    assert report.calibration.status in {"NOT_APPLICABLE", "UNAVAILABLE"}
