"""Measurement-only cognitive baseline evaluation (KCOG-EVAL-01).

This module is an additive measurement layer over the canonical evaluation
authorities. It never replaces, reinterprets or weakens them:

- ``BenchmarkRunner`` remains the sole canonical evaluation engine; the
  measurement harness invokes its canonical per-case execution unchanged
  and applies no measurement-specific correctness logic.
- ``evaluate_promotion()`` remains the sole promotion authority; this module
  never evaluates promotion eligibility, never invokes the governed
  receipt-persistence path and never constructs trusted-candidate types.
- ``compute_classification_metrics`` / ``compute_capability_metrics`` /
  ``compute_ece`` remain the canonical metric functions; this module reports
  their results with explicit denominators and provenance instead of
  redefining them.

Distinct from trusted promotion semantics, a measurement report:

- is explicitly ``MEASUREMENT_ONLY``;
- never claims runtime authorization, promotion eligibility, independent
  model attestation, immutable model revision or successful deployment;
- never invokes the governed benchmark receipt-persistence path;
- reports heuristic and raw-similarity confidence sources under their actual
  provenance (uncalibrated), never as calibrated probabilities;
- keeps failed, abstained and missing cases inside the reported denominators
  alongside any accepted-case accuracy, so selective coverage cannot inflate
  apparent performance.

Real pretrained-model baselines require verified local artifacts. Where the
execution environment cannot run them, the report records the measurement
as ``NOT_RUN`` with the exact missing dependency instead of substituting
mocked embeddings, random vectors or fabricated identities.
"""

from __future__ import annotations

import inspect
import math
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any, Iterable
from uuid import uuid4

from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    EvaluationCase,
    PredictionOutcome,
    diagnostic_sha256,
    evaluation_case_sha256,
)
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus,
)
from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
    compute_capability_metrics,
    compute_classification_metrics,
    compute_ece,
    compute_latency_metrics,
)

MEASUREMENT_ONLY = "MEASUREMENT_ONLY"
REPORT_VERSION = "kcog-eval-measurement-v1"

# Confidence provenance vocabulary. Derived only from observed prediction
# fields; never inferred from model names, directory names or wishful labels.
_CONFIDENCE_PROVENANCE_UNCALIBRATED = "uncalibrated_score"
_CONFIDENCE_PROVENANCE_CALIBRATED = "calibrated_probability"
_CONFIDENCE_PROVENANCE_UNAVAILABLE = "unavailable"


class MeasurementError(Exception):
    """Raised for invalid measurement invocations; never for model failures."""


# ---------------------------------------------------------------------------
# Corpus identity binding
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorpusVersionBinding:
    """Binds the reported dataset version to the exact evaluated inventory.

    The canonical ``BenchmarkConfig.dataset_version`` field is declarative;
    the canonical corpus query selects cases by task, difficulty, tags and
    case IDs. This check makes a measurement report unable to stamp an
    unobserved version onto cases that do not carry it.
    """

    dataset_version: str
    case_count: int
    inventory_sha256: str
    task_case_counts: dict[str, int]
    fingerprinted_count: int
    unfingerprinted_count: int
    duplicate_case_ids: tuple[str, ...] = ()

    @property
    def bound(self) -> bool:
        return not self.duplicate_case_ids


def bind_corpus_version(
    cases: Iterable[EvaluationCase],
    expected_dataset_version: str,
) -> CorpusVersionBinding:
    """Verify every case carries the expected dataset version.

    Mixed-version inventories fail closed: a measurement that silently
    evaluated unrelated versions could be reported under any single label.
    Duplicate case IDs are reported and fail the binding — they make
    per-case attribution and metric denominators untrustworthy.
    """
    cases = list(cases)
    if not expected_dataset_version or not isinstance(expected_dataset_version, str):
        raise MeasurementError("Expected dataset version is required")
    if not cases:
        raise MeasurementError("Corpus version binding requires cases")
    seen_ids: dict[str, int] = {}
    fingerprints: list[str | None] = []
    task_counts: dict[str, int] = {}
    for case in cases:
        if not isinstance(case, EvaluationCase):
            raise MeasurementError("Corpus binding requires EvaluationCase entries")
        if case.dataset_version != expected_dataset_version:
            raise MeasurementError(
                "Corpus version mismatch: case "
                f"{case.case_id!r} carries {case.dataset_version!r}, "
                f"expected {expected_dataset_version!r}"
            )
        seen_ids[case.case_id] = seen_ids.get(case.case_id, 0) + 1
        task_counts[case.task.value] = task_counts.get(case.task.value, 0) + 1
        fingerprints.append(evaluation_case_sha256(case))
    duplicates = tuple(
        sorted(case_id for case_id, count in seen_ids.items() if count > 1)
    )
    digests = [digest for digest in fingerprints if digest]
    return CorpusVersionBinding(
        dataset_version=expected_dataset_version,
        case_count=len(cases),
        inventory_sha256=diagnostic_sha256(sorted(digests)),
        task_case_counts=dict(sorted(task_counts.items())),
        fingerprinted_count=len(digests),
        unfingerprinted_count=len(cases) - len(digests),
        duplicate_case_ids=duplicates,
    )


def select_versioned_cases(
    *,
    dataset_version: str,
    task: PredictionTask | None = None,
    corpus: CanonicalEvaluationCorpus | None = None,
) -> list[EvaluationCase]:
    """Select cases by explicit dataset version across canonical families.

    ``ml-eval-v1`` is the historical baseline inventory and keeps its exact
    existing contents. Later versioned families are separate canonical
    corpus families that intentionally stay outside ``all_cases()`` so the
    historical inventory remains byte-reproducible. Families declare
    themselves through ``MEASUREMENT_FAMILY_ACCESSORS`` on the corpus.
    """
    corpus = corpus or CanonicalEvaluationCorpus()
    if dataset_version == CanonicalEvaluationCorpus.DATASET_VERSION:
        cases = list(corpus.all_cases())
    elif dataset_version == CanonicalEvaluationCorpus.SEMANTIC_RANKING_DATASET_VERSION:
        cases = list(corpus.semantic_ranking_cases())
    else:
        families: dict[str, list[EvaluationCase]] = {}
        for name in getattr(corpus, "MEASUREMENT_FAMILY_ACCESSORS", ()):
            accessor = getattr(corpus, name, None)
            if not callable(accessor):
                raise MeasurementError(
                    f"Registered measurement family {name!r} is not callable"
                )
            family_cases = list(accessor())
            if not family_cases:
                continue
            version = family_cases[0].dataset_version
            if version in families:
                raise MeasurementError(
                    f"Multiple families claim dataset version {version!r}"
                )
            families[version] = family_cases
        if dataset_version not in families:
            raise MeasurementError(
                f"Unknown dataset version {dataset_version!r}; "
                "measurement requires an explicit canonical family"
            )
        cases = list(families[dataset_version])
    if task is not None:
        cases = [case for case in cases if case.task is task]
    return cases


# ---------------------------------------------------------------------------
# Denominator-explicit measurement metrics
# ---------------------------------------------------------------------------


@dataclass
class MeasurementCounts:
    sample_count: int
    evaluated_count: int
    error_count: int
    missing_count: int
    abstention_count: int
    fallback_count: int
    incorrect_confident_count: int
    # KCOG-EVAL-01 C-02: cases whose oracle does not specify the compared
    # field are neither correct nor abstentions — they are unspecified and
    # are excluded from correctness denominators while remaining counted.
    unspecified_oracle_count: int = 0

    @property
    def specified_sample_count(self) -> int:
        return self.sample_count - self.unspecified_oracle_count

    @property
    def coverage(self) -> float:
        specified = self.specified_sample_count
        return (
            self.evaluated_count / specified
            if specified else 0.0
        )


@dataclass
class MeasurementMetrics:
    """Explicit-denominator metrics over the complete outcome set.

    ``overall_accuracy`` counts every case: failed, missing, abstained and
    fallback outcomes are incorrect, never silently dropped.
    ``accepted_accuracy`` is the canonical accepted-case accuracy and is
    always reported together with ``coverage`` so a selective predictor
    cannot appear superior by shedding hard cases from its denominator.
    ``macro_f1`` and per-class detail reuse the canonical classification
    metric functions unchanged.
    """

    overall_accuracy: float
    accepted_accuracy: float
    coverage: float
    macro_f1: float
    micro_f1: float | None
    per_class: dict[str, dict[str, float]]
    confusion_matrix: dict[str, dict[str, int]]
    abstention_rate: float
    fallback_rate: float
    error_rate: float
    unknown_rate: float
    # KCOG-EVAL-01 C-02/lead accounting correction: case-level exact
    # agreement (every applicable field correct) is distinct from
    # individual field agreement. Populated at the integrated level.
    case_level_agreement: float | None = None
    # Accepted-field agreement: the field-level rate is computed over
    # fields of SUCCESSFULLY EVALUATED applicable cases only — failed
    # executions contribute no fields and cannot inflate it. Execution
    # failures remain visible in error_rate and reduced coverage; never
    # present this value as whole-inventory field accuracy.
    accepted_field_agreement: float | None = None


def compute_measurement_counts(
    outcomes: list[PredictionOutcome],
) -> MeasurementCounts:
    if not outcomes:
        raise MeasurementError("Measurement counts require outcomes")
    evaluated = 0
    errors = 0
    missing = 0
    abstentions = 0
    fallbacks = 0
    incorrect_confident = 0
    for outcome in outcomes:
        prediction = outcome.prediction
        if outcome.error is not None:
            errors += 1
            continue
        if prediction is None:
            missing += 1
            continue
        evaluated += 1
        if outcome.fallback_used:
            fallbacks += 1
        label = str(getattr(prediction, "label", "") or "")
        if label in ("", "unknown"):
            abstentions += 1
        elif not outcome.correct:
            incorrect_confident += 1
    return MeasurementCounts(
        sample_count=len(outcomes),
        evaluated_count=evaluated,
        error_count=errors,
        missing_count=missing,
        abstention_count=abstentions,
        fallback_count=fallbacks,
        incorrect_confident_count=incorrect_confident,
    )


def _finite_or_none(value: Any) -> float | None:
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def compute_confusion_matrix(
    outcomes: list[PredictionOutcome],
) -> dict[str, dict[str, int]]:
    """Observed expected→predicted label counts over evaluated outcomes.

    Missing predictions count under the reserved ``"<missing>"`` row;
    empty/unknown abstentions under ``"<abstention>"``. Error rows carry
    ``"<error>"``. No case disappears from the confusion inventory.
    """
    matrix: dict[str, dict[str, int]] = {}
    for outcome in outcomes:
        prediction = outcome.prediction
        if outcome.error is not None:
            predicted = "<error>"
        elif prediction is None:
            predicted = "<missing>"
        else:
            predicted = str(getattr(prediction, "label", "") or "") or "<abstention>"
        expected = outcome.expected_label or "<abstention>"
        row = matrix.setdefault(expected, {})
        row[predicted] = row.get(predicted, 0) + 1
    return matrix


def compute_measurement_metrics(
    outcomes: list[PredictionOutcome],
    task: PredictionTask,
) -> MeasurementMetrics:
    """Explicit-denominator metrics; canonical functions remain unchanged."""
    if not outcomes:
        raise MeasurementError("Measurement metrics require outcomes")
    counts = compute_measurement_counts(outcomes)
    total = counts.sample_count
    correct = sum(1 for outcome in outcomes if outcome.correct)
    overall_accuracy = correct / total

    evaluated = [
        outcome for outcome in outcomes
        if outcome.prediction is not None and outcome.error is None
    ]
    # Accepted-case accuracy over the canonical evaluated subset: identical
    # to compute_classification_metrics' accuracy for classification tasks
    # and the exact-set-match rate for the capability task, which exposes
    # micro/macro F1 instead of an accuracy key.
    accepted_accuracy = (
        sum(1 for outcome in evaluated if outcome.correct) / len(evaluated)
    ) if evaluated else 0.0

    if task is PredictionTask.CAPABILITY:
        canonical = compute_capability_metrics(outcomes)
        micro = _finite_or_none(canonical["micro_f1"].value)
        per_class = dict(canonical["macro_f1"].metadata.get("per_capability", {}))
    else:
        canonical = compute_classification_metrics(outcomes)
        micro = None
        per_class = dict(canonical["macro_f1"].metadata.get("per_class", {}))
    matrix = compute_confusion_matrix(outcomes)
    return MeasurementMetrics(
        overall_accuracy=overall_accuracy,
        accepted_accuracy=accepted_accuracy,
        coverage=counts.coverage,
        macro_f1=_finite_or_none(canonical["macro_f1"].value) or 0.0,
        micro_f1=micro,
        per_class=per_class,
        confusion_matrix=matrix,
        abstention_rate=counts.abstention_count / total,
        fallback_rate=counts.fallback_count / total,
        error_rate=(counts.error_count + counts.missing_count) / total,
        unknown_rate=counts.abstention_count / total,
    )


# ---------------------------------------------------------------------------
# Confidence provenance and calibration status
# ---------------------------------------------------------------------------


def classify_confidence_provenance(prediction: Prediction | None) -> str:
    """Report the actual confidence source for one prediction.

    Only the prediction's own observed fields are consulted. A prediction
    with ``calibrated=True`` reports calibrated provenance; everything else
    reports an uncalibrated score (heuristic, cosine similarity or similar)
    or unavailable when no score exists. Nothing here upgrades a similarity
    score into a probability.
    """
    if prediction is None:
        return _CONFIDENCE_PROVENANCE_UNAVAILABLE
    if bool(getattr(prediction, "calibrated", False)) is True:
        return _CONFIDENCE_PROVENANCE_CALIBRATED
    probability = float(getattr(prediction, "probability", 0.0) or 0.0)
    confidence = float(getattr(prediction, "confidence", 0.0) or 0.0)
    if probability > 0 or confidence > 0:
        return _CONFIDENCE_PROVENANCE_UNCALIBRATED
    metadata = getattr(prediction, "metadata", {}) or {}
    score_kind = str(
        metadata.get("score_kind") or metadata.get("inference_method") or ""
    ) if isinstance(metadata, dict) else ""
    if score_kind:
        return _CONFIDENCE_PROVENANCE_UNCALIBRATED
    return _CONFIDENCE_PROVENANCE_UNAVAILABLE


@dataclass
class CalibrationStatus:
    """Honest calibration applicability for one measurement run.

    ``NOT_APPLICABLE`` — no evaluated prediction claimed a calibrated
    probability contract (heuristic/embedding-template baselines). The
    canonical ECE computed over raw scores is exposed only as an
    ``uncalibrated_score_ece_diagnostic`` and is never a calibration metric.

    ``APPLICABLE`` — every evaluated prediction carried ``calibrated=True``
    and valid calibrated confidence; canonical ECE scores that confidence,
    not the original raw probability.
    """

    status: str
    reason: str
    calibrated_prediction_count: int
    evaluated_prediction_count: int
    # Diagnostic over raw scores; explicitly NOT a calibration metric.
    uncalibrated_score_ece_diagnostic: float | None = None
    calibration_ece: float | None = None
    brier_score_diagnostic: float | None = None


def _valid_probability(value: Any) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and 0.0 <= value <= 1.0
    )


def assess_calibration_status(
    outcomes: list[PredictionOutcome],
) -> CalibrationStatus:
    evaluated = [
        outcome for outcome in outcomes
        if outcome.prediction is not None and outcome.error is None
    ]
    calibrated_count = sum(
        1 for outcome in evaluated
        if classify_confidence_provenance(outcome.prediction)
        == _CONFIDENCE_PROVENANCE_CALIBRATED
    )
    if evaluated and calibrated_count == len(evaluated) and all(
        _valid_probability(outcome.prediction.confidence) for outcome in evaluated
    ):
        # RegistryBackedClassifier retains the raw probability in probability
        # and the calibrated score in confidence. Reuse canonical ECE on an
        # immutable scoring view, without rewriting the original receipts.
        scored = [
            replace(
                outcome,
                prediction=replace(
                    outcome.prediction, probability=outcome.prediction.confidence,
                ),
            )
            for outcome in evaluated
        ]
        ece, _ = compute_ece(scored)
        return CalibrationStatus(
            status="APPLICABLE",
            reason="all evaluated predictions carry calibrated=True and valid calibrated confidence",
            calibrated_prediction_count=calibrated_count,
            evaluated_prediction_count=len(evaluated),
            calibration_ece=_finite_or_none(ece.value),
        )
    if not evaluated:
        reason = "no evaluated predictions; nothing to calibrate"
    elif calibrated_count == len(evaluated):
        reason = "calibrated confidence is invalid; calibration ECE unavailable"
    elif calibrated_count:
        reason = "mixed calibrated and uncalibrated provenance; calibration ECE unavailable"
    else:
        reason = "no evaluated prediction carries a calibrated probability contract"
    # Canonical ECE selects probability when positive, otherwise confidence.
    # Do not invoke it on malformed or out-of-range scores or report a subset
    # as if it represented the full evaluated inventory.
    diagnostic = None
    if evaluated and all(
        _valid_probability(outcome.prediction.probability)
        and (
            outcome.prediction.probability > 0
            or _valid_probability(outcome.prediction.confidence)
        )
        for outcome in evaluated
    ):
        ece, _ = compute_ece(evaluated)
        diagnostic = _finite_or_none(ece.value)
    return CalibrationStatus(
        status="NOT_APPLICABLE" if evaluated else "UNAVAILABLE",
        reason=reason,
        calibrated_prediction_count=calibrated_count,
        evaluated_prediction_count=len(evaluated),
        uncalibrated_score_ece_diagnostic=diagnostic,
    )


# ---------------------------------------------------------------------------
# Measurement report
# ---------------------------------------------------------------------------


@dataclass
class PredictorIdentity:
    """Observed predictor identity, never fabricated.

    ``observed_from`` records where each value came from. Missing identity
    stays explicitly missing.
    """

    observed_model_id: str
    observed_model_version: str
    observed_from: str
    inference_methods: tuple[str, ...]
    identity_consistent: bool


@dataclass
class EncoderIdentity:
    """KCOG-QUAL-01 feature-identity fields as observed (provisional).

    Team B's encoder identity contract is unmerged; on main-based baselines
    most artifact-level fields are genuinely unavailable and are reported
    as ``None``/``"unresolved"`` rather than derived from directory names.
    """

    model_id: str | None = None
    model_version: str | None = None
    checkpoint_provenance: str = "unresolved"
    repository_id: str | None = None
    artifact_sha256: str | None = None
    artifact_digest_verified: bool | None = None
    config_sha256: str | None = None
    embedding_dimension: int | None = None
    pooling_strategy: str | None = None
    normalization: str | None = None
    feature_version: str | None = None


@dataclass
class MeasurementReport:
    """Machine-readable MEASUREMENT_ONLY evaluation report."""

    report_version: str
    evaluation_kind: str
    run_id: str
    task: str
    measurement_level: str
    corpus_version: str
    corpus_inventory_sha256: str
    task_case_counts: dict[str, int]
    case_fingerprints: dict[str, str]
    source_commit_sha: str
    predictor_identity: PredictorIdentity
    encoder_identity: EncoderIdentity
    counts: MeasurementCounts
    metrics: MeasurementMetrics
    calibration: CalibrationStatus
    latency: dict[str, float]
    environment: dict[str, Any]
    outcomes: list[dict[str, Any]]
    limitations: tuple[str, ...]
    promotion_evaluated: bool
    started_at: str
    finished_at: str

    def sha256(self) -> str:
        return diagnostic_sha256(asdict(self))


def _finite_latency_metrics(outcomes: list[PredictionOutcome]) -> dict[str, float]:
    canonical = compute_latency_metrics(outcomes)
    positive = sorted(
        outcome.latency_ms for outcome in outcomes if outcome.latency_ms > 0
    )
    maximum = positive[-1] if positive else 0.0
    return {
        "p50_latency_ms": _finite_or_none(canonical["p50_latency_ms"].value) or 0.0,
        "p95_latency_ms": _finite_or_none(canonical["p95_latency_ms"].value) or 0.0,
        "max_latency_ms": maximum,
    }


def _outcome_record(outcome: PredictionOutcome) -> dict[str, Any]:
    prediction = outcome.prediction
    return {
        "case_id": outcome.case_id,
        "expected_label": outcome.expected_label,
        "expected_value": outcome.expected_value,
        "predicted_label": (
            str(getattr(prediction, "label", "") or "") if prediction else None
        ),
        "correct": outcome.correct,
        "inference_method": (
            str(getattr(prediction, "inference_method", "") or "") if prediction else None
        ),
        "fallback_used": outcome.fallback_used,
        "error": outcome.error,
        "latency_ms": outcome.latency_ms,
        "confidence_provenance": classify_confidence_provenance(prediction),
        "evaluated_case_sha256": outcome.evaluated_case_sha256,
    }


async def observe_predictor_identity(
    predictor: Any,
) -> tuple[PredictorIdentity, float]:
    """Probe the predictor once outside the corpus to observe its identity.

    The canonical runner rejects predictions whose identity differs from the
    benchmark configuration. The measurement harness therefore observes the
    predictor's own reported identity first and configures the canonical run
    with exactly what was observed — never with a fabricated identity.
    Handles both async (canonical BasePredictor.predict) and sync predictors.
    Returns the observed identity and the probe latency in milliseconds.
    """
    from ai_karen_engine.core.intelligence.features import IntelligenceFeatures

    probe = IntelligenceFeatures(text="identity observation probe")
    started = time.perf_counter()
    try:
        result = predictor.predict(probe)
        if hasattr(result, "__await__"):
            prediction = await result
        else:
            prediction = result
    except Exception as exc:
        raise MeasurementError(
            f"Predictor identity probe failed: {type(exc).__name__}"
        ) from exc
    latency_ms = (time.perf_counter() - started) * 1000.0
    if prediction is None:
        return PredictorIdentity(
            observed_model_id="",
            observed_model_version="",
            observed_from="probe_returned_none",
            inference_methods=(),
            identity_consistent=True,
        ), latency_ms
    return PredictorIdentity(
        observed_model_id=str(getattr(prediction, "model_id", "") or ""),
        observed_model_version=str(getattr(prediction, "model_version", "") or ""),
        observed_from="prediction_probe",
        inference_methods=(
            str(getattr(prediction, "inference_method", "") or ""),
        ),
        identity_consistent=True,
    ), latency_ms


def _oracle_specified_for_task(case: EvaluationCase) -> bool:
    """KCOG-EVAL-01 C-02: task-compatible oracle specification.

    Classification tasks specify through a non-empty expected_label;
    the capability task specifies through its expected_value list, where
    an intentionally empty list is a specified expected-abstention oracle
    rather than an unspecified one.
    """
    if case.task is PredictionTask.CAPABILITY:
        return isinstance(case.expected_value, list)
    return bool(case.expected_label)


async def measure_predictor_baseline(
    predictor: Any,
    *,
    task: PredictionTask,
    dataset_version: str = CanonicalEvaluationCorpus.DATASET_VERSION,
    source_commit_sha: str,
    difficulty: str | None = None,
    tags: list[str] | None = None,
    case_ids: list[str] | None = None,
    environment: dict[str, Any] | None = None,
    limitations: Iterable[str] = (),
) -> MeasurementReport:
    """Measure one predictor over an explicit versioned corpus inventory.

    Executes the canonical per-case path (``BenchmarkRunner._run_case``:
    identical feature construction, timing, correctness attribution and
    outcome shape) for every selected case, then wraps the observed
    outcomes in a denominator-explicit ``MEASUREMENT_ONLY`` report.

    Trusted-candidate gates are deliberately NOT applied here: the canonical
    ``BenchmarkRunner.run()`` rejects fallback predictions as candidate
    evidence, which is correct for promotion but would make the deterministic
    and heuristic baselines unmeasurable. This harness therefore measures
    fallback outcomes honestly (count, per-case method and confidence
    provenance) and separately records how many outcomes the trusted path
    would reject — keeping measurement and promotion semantics explicitly
    distinct. No promotion evaluation, no evidence persistence, no trusted
    receipts, and no ``BenchmarkResult`` is produced at all.
    """
    if not isinstance(source_commit_sha, str) or not source_commit_sha.strip():
        raise MeasurementError("Source commit SHA is required for attribution")
    corpus = CanonicalEvaluationCorpus()
    cases = select_versioned_cases(
        dataset_version=dataset_version, task=task, corpus=corpus,
    )
    if difficulty is not None:
        cases = [case for case in cases if case.difficulty == difficulty]
    if tags:
        cases = [case for case in cases if any(t in case.tags for t in tags)]
    if case_ids:
        cases = [case for case in cases if case.case_id in case_ids]
    # Contextual cases (context-bearing minimal pairs) are integrated-level
    # only: their text alone is not the semantic unit under test, and the
    # canonical per-case feature construction does not accept context keys.
    contextual_excluded = sum(
        1 for case in cases if case.features.get("context_messages")
    )
    if contextual_excluded:
        cases = [
            case for case in cases
            if not case.features.get("context_messages")
        ]
    # KCOG-EVAL-01 C-02: oracle compatibility. A classification case with
    # an empty expected_label asserts other dimensions (subject, speech
    # act, temporal reference) and specifies nothing about the predicted
    # label — scoring the label prediction against "" manufactures
    # failures. Capability oracles are specified by their expected_value
    # list, including an intentionally empty one (expected no-capability).
    def _oracle_specified(case: EvaluationCase) -> bool:
        return _oracle_specified_for_task(case)

    oracle_specified = [case for case in cases if _oracle_specified(case)]
    unspecified_oracle_count = len(cases) - len(oracle_specified)
    cases = oracle_specified
    if not cases:
        raise MeasurementError(
            "No predictor-measurable cases in the selected inventory: "
            f"{contextual_excluded} contextual cases belong to the "
            f"integrated level and {unspecified_oracle_count} cases carry "
            "no task-compatible label oracle"
        )
    binding = bind_corpus_version(cases, dataset_version)
    if not binding.bound:
        raise MeasurementError(
            f"Duplicate case IDs in evaluation inventory: {binding.duplicate_case_ids}"
        )

    identity, probe_latency_ms = await observe_predictor_identity(predictor)
    from ai_karen_engine.core.intelligence.ml.evaluation.runner import BenchmarkRunner

    runner = BenchmarkRunner(corpus)
    started_at = datetime.now(timezone.utc)
    outcomes: list[PredictionOutcome] = []
    for case in cases:
        outcomes.append(await runner._run_case(predictor, case))
    finished_at = datetime.now(timezone.utc)
    if len(outcomes) != binding.case_count:
        raise MeasurementError(
            f"Measured {len(outcomes)} of {binding.case_count} selected "
            "cases; measurement requires the complete selected inventory"
        )

    # Observed per-case identity consistency: a predictor that changes its
    # reported identity across cases is recorded, never silently normalized.
    observed_ids = {
        (
            str(getattr(outcome.prediction, "model_id", "") or ""),
            str(getattr(outcome.prediction, "model_version", "") or ""),
        )
        for outcome in outcomes if outcome.prediction is not None
    }
    methods = tuple(
        sorted({
            str(getattr(outcome.prediction, "inference_method", "") or "")
            for outcome in outcomes if outcome.prediction is not None
        } - {""})
    )
    identity_consistent = len(observed_ids) <= 1 and bool(
        not observed_ids or observed_ids == {
            (identity.observed_model_id, identity.observed_model_version)
        }
    )
    trusted_rejected = sum(
        1 for outcome in outcomes
        if outcome.fallback_used and outcome.error is None
        and outcome.prediction is not None
    )
    limitations = tuple(limitations) + (
        f"trusted candidate-evidence gates would reject {trusted_rejected} "
        f"of {len(outcomes)} measured outcomes as fallback evidence; these "
        "are measurement-only observations",
    )
    if contextual_excluded:
        limitations = limitations + (
            f"{contextual_excluded} contextual minimal-pair cases belong to "
            "the integrated interpretation level and were excluded from "
            "this predictor-level run",
        )
    if unspecified_oracle_count:
        limitations = limitations + (
            f"{unspecified_oracle_count} selected cases specify no "
            "task-compatible label oracle (they assert other interpretation "
            "dimensions) and were excluded from label-accuracy "
            "denominators — unspecified oracles are not abstentions",
        )
    if not identity_consistent:
        limitations = limitations + (
            "predictor identity changed across outcomes or differs from the "
            "probe observation",
        )

    counts = compute_measurement_counts(outcomes)
    counts.unspecified_oracle_count = unspecified_oracle_count
    counts.sample_count += unspecified_oracle_count
    metrics = compute_measurement_metrics(outcomes, task)
    calibration = assess_calibration_status(outcomes)
    fingerprints = {
        outcome.case_id: outcome.evaluated_case_sha256
        for outcome in outcomes
        if outcome.evaluated_case_sha256
    }
    report = MeasurementReport(
        report_version=REPORT_VERSION,
        evaluation_kind=MEASUREMENT_ONLY,
        run_id=uuid4().hex,
        task=task.value,
        measurement_level="predictor",
        corpus_version=binding.dataset_version,
        corpus_inventory_sha256=binding.inventory_sha256,
        task_case_counts=binding.task_case_counts,
        case_fingerprints=fingerprints,
        source_commit_sha=source_commit_sha,
        predictor_identity=PredictorIdentity(
            observed_model_id=identity.observed_model_id,
            observed_model_version=identity.observed_model_version,
            observed_from=identity.observed_from,
            inference_methods=methods,
            identity_consistent=identity_consistent,
        ),
        encoder_identity=EncoderIdentity(
            model_id=identity.observed_model_id or None,
            model_version=identity.observed_model_version or None,
            feature_version=None,
        ),
        counts=counts,
        metrics=metrics,
        calibration=calibration,
        latency={
            **_finite_latency_metrics(outcomes),
            "identity_probe_latency_ms": probe_latency_ms,
        },
        environment={
            **(environment or {}),
            "contextual_cases_excluded": contextual_excluded,
            "unspecified_oracle_cases_excluded": unspecified_oracle_count,
        },
        outcomes=[_outcome_record(outcome) for outcome in outcomes],
        limitations=limitations,
        promotion_evaluated=False,
        started_at=started_at.isoformat(),
        finished_at=finished_at.isoformat(),
    )
    return report


# ---------------------------------------------------------------------------
# Integrated interpretation measurement (real IntelligenceRuntime path)
# ---------------------------------------------------------------------------


def _analyze_supports_messages(analyze: Any) -> bool:
    try:
        parameters = inspect.signature(analyze).parameters
    except (TypeError, ValueError):
        return False
    return "messages" in parameters


@dataclass
class InterpretationExpectation:
    """Structured semantic expectations for one integrated case.

    Only fields the canonical ``SemanticInterpretation`` contract declares
    are compared. An expectation field set to ``None`` is not evaluated
    (unspecified), so a case can assert exactly what its oracle supports.
    ``expect_absent`` asserts the observed value IS None for those fields —
    the "unknown stays unknown" contract is itself testable.
    """

    intent_label: str | None = None
    subject: str | None = None
    requested_profile_attribute: str | None = None
    speech_act: str | None = None
    temporal_reference: str | None = None
    expect_absent: tuple[str, ...] = ()

    def applicable_fields(self) -> dict[str, Any]:
        return {
            key: value for key, value in (
                ("intent_label", self.intent_label),
                ("subject", self.subject),
                ("requested_profile_attribute", self.requested_profile_attribute),
                ("speech_act", self.speech_act),
                ("temporal_reference", self.temporal_reference),
            ) if value is not None
        }


@dataclass
class InterpretationOutcome:
    case_id: str
    context_supported: bool | None
    degraded: bool
    field_results: dict[str, bool]
    observed: dict[str, Any]
    all_applicable_correct: bool
    error: str | None
    latency_ms: float
    expect_absent: tuple[str, ...] = ()
    specified_oracle: bool = True
    produced_interpretation: bool = False


async def measure_integrated_interpretation(
    intelligence: Any,
    cases: Iterable[EvaluationCase],
    *,
    source_commit_sha: str,
    tenant_id: str | None = None,
    environment: dict[str, Any] | None = None,
    limitations: Iterable[str] = (),
    corpus_version: str | None = None,
) -> MeasurementReport:
    """Measure the real ``IntelligenceRuntime.analyze()`` interpretation path.

    Each case's structured expectations are compared against the actual
    ``SemanticInterpretation`` the runtime produces. Context turns supplied
    in ``case.features["context_messages"]`` are forwarded when this
    revision's ``analyze()`` accepts an authorized conversation context;
    otherwise the case reports ``context_supported=False`` instead of
    pretending the contextual behavior was measured. This diagnostic never
    authorizes memory access, executes capabilities or persists anything.
    """
    if not isinstance(source_commit_sha, str) or not source_commit_sha.strip():
        raise MeasurementError("Source commit SHA is required for attribution")
    cases = list(cases)
    if not cases:
        raise MeasurementError("Integrated measurement requires cases")
    duplicates = {
        case.case_id for case in cases
        if sum(1 for item in cases if item.case_id == case.case_id) > 1
    }
    if duplicates:
        raise MeasurementError(f"Duplicate case IDs: {sorted(duplicates)}")
    binding_version = corpus_version or cases[0].dataset_version
    binding = bind_corpus_version(cases, binding_version)
    if not binding.bound:
        raise MeasurementError(
            f"Duplicate case IDs in evaluation inventory: {binding.duplicate_case_ids}"
        )

    analyze = getattr(intelligence, "analyze", None)
    if not callable(analyze):
        raise MeasurementError("Integrated measurement requires an analyze() path")
    supports_messages = _analyze_supports_messages(analyze)

    # KCOG-CTX accounting correction (lead finding): oracle applicability is
    # determined BEFORE execution, per case, from the case's own declared
    # expectations and task compatibility. A failed execution of an
    # applicable-oracle case is an execution failure of a specified case —
    # it stays inside the overall correctness denominator — while a failed
    # execution of an unspecified-oracle case cannot distort correctness.
    case_plans: list[dict[str, Any]] = []
    for case in cases:
        raw_expectations = (
            dict(case.expected_value) if isinstance(case.expected_value, dict) else {}
        )
        expectation = InterpretationExpectation(
            **{
                key: value
                for key, value in raw_expectations.items()
                if key != "expect_absent"
            }
        )
        expect_absent = tuple(
            str(field) for field in (raw_expectations.get("expect_absent") or ())
        )
        # KCOG-EVAL-01 C-01: an intent_label oracle is task-compatible only
        # for intent-task cases. Other tasks' labels describe different
        # vocabularies and must not be scored as intent predictions.
        if case.task is not PredictionTask.INTENT:
            expectation.intent_label = None
        applicable = expectation.applicable_fields()
        case_plans.append({
            "case": case,
            "expectation": expectation,
            "expect_absent": expect_absent,
            "applicable": applicable,
            "specified": bool(applicable) or bool(expect_absent),
        })

    started_at = datetime.now(timezone.utc)
    outcomes: list[InterpretationOutcome] = []
    for plan in case_plans:
        case = plan["case"]
        context_messages = case.features.get("context_messages")
        expectation = plan["expectation"]
        expect_absent = plan["expect_absent"]
        applicable = plan["applicable"]
        observed: dict[str, Any] = {}
        field_results: dict[str, bool] = {}
        error: str | None = None
        degraded = False
        context_supported: bool | None = None
        produced_interpretation = False
        start = time.perf_counter()
        try:
            kwargs: dict[str, Any] = {}
            if context_messages:
                if supports_messages:
                    context_supported = True
                    kwargs["messages"] = list(context_messages)
                else:
                    context_supported = False
            if tenant_id:
                kwargs["tenant_id"] = tenant_id
            analysis = await analyze(case.input_text, **kwargs)
            latency = (time.perf_counter() - start) * 1000.0
            degraded = bool(getattr(analysis, "degraded", False))
            interpretation = getattr(analysis, "interpretation", None)
            produced_interpretation = interpretation is not None
            observed["intent_label"] = getattr(analysis, "intent", None)
            if interpretation is not None:
                observed["subject"] = getattr(interpretation, "subject", None)
                observed["requested_profile_attribute"] = getattr(
                    interpretation, "requested_profile_attribute", None
                )
                observed["speech_act"] = getattr(interpretation, "speech_act", None)
                observed["temporal_reference"] = getattr(
                    interpretation, "temporal_reference", None
                )
            for field_name, expected in applicable.items():
                field_results[field_name] = observed.get(field_name) == expected
            for field_name in expect_absent:
                field_results[field_name] = observed.get(field_name) is None
        except Exception as exc:
            latency = (time.perf_counter() - start) * 1000.0
            error = f"{type(exc).__name__}"
        outcomes.append(InterpretationOutcome(
            case_id=case.case_id,
            context_supported=context_supported,
            degraded=degraded,
            field_results=field_results,
            observed=observed,
            all_applicable_correct=(
                bool(field_results) and all(field_results.values())
            ) if error is None else False,
            error=error,
            latency_ms=latency,
            expect_absent=expect_absent,
            specified_oracle=plan["specified"],
            produced_interpretation=produced_interpretation,
        ))
    finished_at = datetime.now(timezone.utc)

    # KCOG-CTX accounting correction: oracle applicability was determined
    # pre-execution. Denominators are explicit:
    # - applicable = specified-oracle cases; overall accuracy divides by
    #   ALL of them — failed executions of applicable cases count as
    #   incorrect and are never silently dropped;
    # - evaluated = applicable cases that executed successfully and
    #   produced an interpretation (accepted-case denominator);
    # - unspecified = no applicable oracle; excluded from correctness,
    #   never classified as missing predictions;
    # - case-level exact agreement is reported separately from individual
    #   field agreement.
    applicable_outcomes = [o for o in outcomes if o.specified_oracle]
    unspecified_outcomes = [o for o in outcomes if not o.specified_oracle]
    unspecified_oracle_count = len(unspecified_outcomes)
    evaluated_outcomes = [
        o for o in applicable_outcomes
        if o.error is None and o.produced_interpretation
    ]
    correct_cases = sum(
        1 for outcome in evaluated_outcomes if outcome.all_applicable_correct
    )
    overall_accuracy = (
        correct_cases / len(applicable_outcomes) if applicable_outcomes else 0.0
    )
    accepted_accuracy = (
        correct_cases / len(evaluated_outcomes) if evaluated_outcomes else 0.0
    )
    applicable_total = sum(
        len(outcome.field_results) for outcome in evaluated_outcomes
    )
    applicable_correct = sum(
        sum(1 for correct in outcome.field_results.values() if correct)
        for outcome in evaluated_outcomes
    )
    # Accepted-field agreement: evaluated cases only. Failed executions of
    # applicable cases contribute no fields, so this rate is explicitly
    # conditioned on successful evaluation — the overall denominator lives
    # in overall_accuracy/case_level_agreement instead.
    accepted_field_agreement = (
        applicable_correct / applicable_total if applicable_total else None
    )
    missing_count = sum(
        1 for outcome in applicable_outcomes
        if outcome.error is None and not outcome.produced_interpretation
    )
    context_cases = [outcome for outcome in outcomes if outcome.context_supported is not None]
    latencies = sorted(
        outcome.latency_ms for outcome in outcomes if outcome.latency_ms > 0
    )
    latency_summary = {
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "max_latency_ms": latencies[-1] if latencies else 0.0,
    }
    fingerprints = {
        case.case_id: evaluation_case_sha256(case) or ""
        for case in cases
    }
    limitations = tuple(limitations)
    if not supports_messages and any(
        case.features.get("context_messages") for case in cases
    ):
        limitations = limitations + (
            "this revision's analyze() does not accept authorized conversation "
            "context; contextual cases reported context_supported=false and "
            "measure the pre-contextual behavior only",
        )
    counts = MeasurementCounts(
        sample_count=len(cases),
        evaluated_count=len(evaluated_outcomes),
        error_count=sum(1 for outcome in outcomes if outcome.error is not None),
        missing_count=missing_count,
        # C-02: a field-comparison level has no predicted-label abstention
        # concept; unspecified oracles are counted separately, never as
        # abstentions and never as failures.
        abstention_count=0,
        fallback_count=0,
        incorrect_confident_count=len(evaluated_outcomes) - correct_cases,
        unspecified_oracle_count=unspecified_oracle_count,
    )
    report = MeasurementReport(
        report_version=REPORT_VERSION,
        evaluation_kind=MEASUREMENT_ONLY,
        run_id=uuid4().hex,
        task="integrated_interpretation",
        measurement_level="integrated_interpretation",
        corpus_version=binding.dataset_version,
        corpus_inventory_sha256=binding.inventory_sha256,
        task_case_counts=binding.task_case_counts,
        case_fingerprints=fingerprints,
        source_commit_sha=source_commit_sha,
        predictor_identity=PredictorIdentity(
            observed_model_id="",
            observed_model_version="",
            observed_from="integrated_runtime",
            inference_methods=(),
            identity_consistent=True,
        ),
        encoder_identity=EncoderIdentity(),
        counts=counts,
        metrics=MeasurementMetrics(
            overall_accuracy=overall_accuracy,
            accepted_accuracy=accepted_accuracy,
            coverage=counts.coverage,
            macro_f1=0.0,
            micro_f1=None,
            per_class={},
            confusion_matrix={},
            abstention_rate=0.0,
            fallback_rate=0.0,
            error_rate=counts.error_count / len(cases) if cases else 0.0,
            unknown_rate=0.0,
            case_level_agreement=overall_accuracy if applicable_outcomes else None,
            accepted_field_agreement=accepted_field_agreement,
        ),
        calibration=CalibrationStatus(
            status="UNAVAILABLE",
            reason=(
                "interpretation fields are deterministic signals without a "
                "probability contract; no calibration metric applies"
            ),
            calibrated_prediction_count=0,
            evaluated_prediction_count=len(evaluated_outcomes),
        ),
        latency=latency_summary,
        environment={
            **(environment or {}),
            "analyze_accepts_messages": supports_messages,
            "applicable_case_count": len(applicable_outcomes),
            "unspecified_case_ids": [
                outcome.case_id for outcome in unspecified_outcomes
            ],
            "failed_case_ids": [
                outcome.case_id for outcome in outcomes if outcome.error
            ],
            "missing_interpretation_case_ids": [
                outcome.case_id for outcome in applicable_outcomes
                if outcome.error is None and not outcome.produced_interpretation
            ],
            "applicable_field_comparisons": applicable_total,
            "applicable_field_correct": applicable_correct,
            "context_supported_cases": sum(
                1 for outcome in context_cases if outcome.context_supported
            ),
            "context_unsupported_cases": sum(
                1 for outcome in context_cases if outcome.context_supported is False
            ),
        },
        outcomes=[
            {
                "case_id": outcome.case_id,
                "context_supported": outcome.context_supported,
                "degraded": outcome.degraded,
                "field_results": outcome.field_results,
                "observed": outcome.observed,
                "all_applicable_correct": outcome.all_applicable_correct,
                "specified_oracle": outcome.specified_oracle,
                "produced_interpretation": outcome.produced_interpretation,
                "unspecified_oracle": not outcome.specified_oracle,
                "error": outcome.error,
                "latency_ms": outcome.latency_ms,
            }
            for outcome in outcomes
        ],
        limitations=limitations,
        promotion_evaluated=False,
        started_at=started_at.isoformat(),
        finished_at=finished_at.isoformat(),
    )
    return report


def _percentile(sorted_data: list[float], p: float) -> float:
    if not sorted_data:
        return 0.0
    k = (len(sorted_data) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_data[int(k)]
    return sorted_data[f] * (c - k) + sorted_data[c] * (k - f)


def report_to_dict(report: MeasurementReport) -> dict[str, Any]:
    """Serialize the report without NaN values and without private context.

    Case input text is intentionally excluded: outcomes carry case IDs and
    fingerprints, never raw conversation content.
    """
    payload = asdict(report)
    outcomes = payload.get("outcomes", [])
    for record in outcomes:
        record.pop("input_text", None)

    def clean(value: Any) -> Any:
        if isinstance(value, float) and math.isnan(value):
            return None
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(item) for item in value]
        return value

    return clean(payload)


__all__ = [
    "MEASUREMENT_ONLY",
    "REPORT_VERSION",
    "CalibrationStatus",
    "CorpusVersionBinding",
    "EncoderIdentity",
    "InterpretationExpectation",
    "InterpretationOutcome",
    "MeasurementCounts",
    "MeasurementError",
    "MeasurementMetrics",
    "MeasurementReport",
    "PredictorIdentity",
    "_oracle_specified_for_task",
    "assess_calibration_status",
    "bind_corpus_version",
    "classify_confidence_provenance",
    "compute_confusion_matrix",
    "compute_measurement_counts",
    "compute_measurement_metrics",
    "measure_integrated_interpretation",
    "measure_predictor_baseline",
    "observe_predictor_identity",
    "report_to_dict",
    "select_versioned_cases",
]
