from __future__ import annotations

import hashlib
import json
from datetime import datetime
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from ai_karen_engine.core.intelligence.features import IntelligenceFeatures
from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask


@dataclass(frozen=True)
class EvaluationCase:
    case_id: str
    task: PredictionTask
    input_text: str
    expected_label: str
    expected_value: Any = None
    tags: list[str] = field(default_factory=list)
    difficulty: str = "normal"
    source: str = "curated"
    dataset_version: str = "ml-eval-v1"
    features: dict[str, Any] = field(default_factory=dict)
    # Optional curator-declared grouping. No independence claim follows from
    # this string alone; independent grouping requires separately reviewed proof.
    evaluation_group_id: str | None = None


def evaluation_case_sha256(case: EvaluationCase) -> str | None:
    """Fingerprint the EXACT evaluated input and oracle contract in one owner.

    Return no attestation for unserializable/malformed cases; the benchmark
    runner still evaluates them but cannot claim curated-oracle provenance.
    """
    if (
        not isinstance(case, EvaluationCase)
        or not isinstance(case.task, PredictionTask)
        or not isinstance(case.case_id, str)
        or not case.case_id
    ):
        return None
    try:
        canonical = json.dumps(
            {
                "case_id": case.case_id,
                "task": case.task.value,
                "input_text": case.input_text,
                "expected_label": case.expected_label,
                "expected_value": case.expected_value,
                "tags": case.tags,
                "difficulty": case.difficulty,
                "source": case.source,
                "dataset_version": case.dataset_version,
                "features": case.features,
                "evaluation_group_id": case.evaluation_group_id,
            },
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
        return None
    return hashlib.sha256(canonical).hexdigest()


@dataclass
class PredictionOutcome:
    case_id: str
    task: PredictionTask
    prediction: Prediction | None
    expected_label: str
    expected_value: Any = None
    correct: bool = False
    raw_probability: float = 0.0
    calibrated_probability: float = 0.0
    latency_ms: float = 0.0
    fallback_used: bool = False
    error: str | None = None
    # Hash of the *actual* EvaluationCase passed to the canonical runner;
    # never a claim of independent oracle approval.
    evaluated_case_sha256: str = ""


@dataclass
class MetricResult:
    metric_name: str
    value: float
    sample_count: int
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CalibrationBin:
    bin_start: float
    bin_end: float
    count: int
    avg_confidence: float
    avg_accuracy: float
    gap: float


@dataclass
class BenchmarkConfig:
    model_id: str
    model_version: str
    task: PredictionTask
    dataset_version: str = "ml-eval-v1"
    difficulty: str | None = None
    tags: list[str] | None = None
    case_ids: list[str] | None = None


@dataclass
class BenchmarkResult:
    model_id: str
    model_version: str
    task: PredictionTask
    dataset_version: str
    sample_count: int
    metrics: dict[str, MetricResult]
    latency_p50_ms: float
    latency_p95_ms: float
    error_count: int
    fallback_count: int
    abstention_count: int
    outcomes: list[PredictionOutcome] = field(default_factory=list)
    # Observed by the canonical runner; these are not off-host signed attestations.
    evaluation_run_id: str = ""
    evaluation_started_at: datetime | None = None
    evaluation_finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class GovernedConfidenceEvaluation:
    """Shadow-only confidence calibration from principal-scoped evaluated labels.

    Scores describe observed, independently labelled predictor correctness,
    not global model accuracy, causal certainty or a RuntimePolicy grant.
    A missing/undersized corpus has absent scores, never numeric zeros.
    """

    task: PredictionTask
    model_id: str
    model_version: str
    feature_version: str
    status: Literal["insufficient_evidence", "evaluated_shadow"]
    sample_count: int
    minimum_samples: int
    window_limit: int
    evidence_version: str
    brier_score: MetricResult | None = None
    expected_calibration_error: MetricResult | None = None
    scope: str = field(default="principal_scoped_bounded_window", init=False)
    runtime_authorized: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticRankingEvaluation:
    """Diagnostic report; deliberately not a promotable BenchmarkResult."""

    dataset_version: str
    encoder_model_id: str
    encoder_model_version: str
    sample_count: int
    metrics: dict[str, MetricResult]
    outcomes: tuple[PredictionOutcome, ...]
    evaluation_run_id: str
    evaluation_started_at: datetime
    evaluation_finished_at: datetime
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)
    revision_immutable: bool = field(default=False, init=False)
    catalog_sha256: str = ""


@dataclass(frozen=True, slots=True)
class SelectiveRankingThreshold:
    minimum_similarity: float
    minimum_margin: float


SelectiveAbstentionReason = Literal[
    "ranking_unavailable", "margin_unavailable", "no_calibrated_rule",
    "below_similarity", "below_margin",
]


@dataclass(frozen=True, slots=True)
class SelectiveRankingCase:
    case_id: str
    evaluated_case_sha256: str
    oracle_kind: Literal["single", "multi", "empty"]
    expected_ids: tuple[str, ...]
    shortlist: tuple[str, ...]
    shortlist_complete: bool | None
    top_score: float | None
    margin: float | None
    selected_id: str | None
    selection_correct: bool | None
    abstention_reason: SelectiveAbstentionReason | None


@dataclass(frozen=True, slots=True)
class SelectiveRankingSummary:
    sample_count: int
    accepted_count: int
    correct_count: int
    incorrect_count: int
    abstained_count: int
    coverage: float
    accepted_risk: float | None
    empty_oracle_count: int
    empty_oracle_admissions: int
    multi_oracle_count: int
    multi_oracle_admissions: int
    multi_shortlist_complete_count: int
    cases: tuple[SelectiveRankingCase, ...]


@dataclass(frozen=True, slots=True)
class SelectiveRiskPoint:
    threshold: SelectiveRankingThreshold | None
    accepted_count: int
    incorrect_count: int
    coverage: float
    accepted_risk: float | None


@dataclass(frozen=True, slots=True)
class SelectiveRankingEvaluation:
    """Exploratory, single-selection diagnostic; no independent admission."""

    encoder_model_id: str
    encoder_model_version: str
    calibration_run_id: str
    evaluation_run_id: str
    calibration_dataset_version: str
    evaluation_dataset_version: str
    threshold: SelectiveRankingThreshold | None
    calibration_curve: tuple[SelectiveRiskPoint, ...]
    calibration: SelectiveRankingSummary
    evaluation: SelectiveRankingSummary
    independent_evaluation_admitted: bool = field(default=False, init=False)
    independent_admission_reason: str = field(
        default="provisional_exposed_corpus_no_independent_group_review", init=False,
    )
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)


def diagnostic_sha256(value: Any) -> str:
    """Deterministic local integrity digest, not a signature or timestamp."""
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SemanticCalibrationFreeze:
    """Immutable local projection created before evaluation inference.

    The hash detects drift against the originally observed seal, not a
    malicious caller who can regenerate the seal. Never a review receipt.
    """

    encoder_model_id: str
    encoder_model_version: str
    artifact_sha256: str
    config_sha256: str
    source_revision: str
    catalog_sha256: str
    calibration_run_id: str
    calibration_dataset_version: str
    calibration_case_sha256: tuple[str, ...]
    calibration_ranking_sha256: str
    calibration_finished_at: str
    frozen_at: str
    threshold: SelectiveRankingThreshold | None
    calibration_curve: tuple[SelectiveRiskPoint, ...]
    calibration: SelectiveRankingSummary
    algorithm_version: str = field(default="semantic_single_selection_v1", init=False)

    def sha256(self) -> str:
        return diagnostic_sha256(asdict(self))


@dataclass(frozen=True, slots=True)
class SemanticCorpusIntegrity:
    """Structural evidence only; group independence is NOT established."""

    development_sha256: str
    holdout_sha256: str
    development_case_count: int
    holdout_case_count: int
    development_group_count: int
    holdout_group_count: int
    independent_evaluation_admitted: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticQualificationCriteria:
    """Explicit proposed numerical targets, never default production policy.

    Failure ceilings apply to conservative group-level events. Each endpoint
    must have at least minimum_groups eligible declared groups.
    """

    minimum_groups: int
    family_alpha: float
    maximum_accepted_group_error: float
    maximum_singleton_coverage_failure: float
    maximum_negative_admission: float
    maximum_multi_admission: float
    maximum_shortlist_failure: float
    maximum_multi_shortlist_failure: float
    maximum_per_capability_shortlist_failure: float

    def __post_init__(self) -> None:
        if type(self.minimum_groups) is not int or not 1 <= self.minimum_groups <= 1000:
            raise ValueError("Invalid qualification group minimum")
        if (
            type(self.family_alpha) not in (int, float)
            or not 0 < self.family_alpha < 1
        ):
            raise ValueError("Invalid qualification family alpha")
        ceilings = (
            self.maximum_accepted_group_error, self.maximum_singleton_coverage_failure,
            self.maximum_negative_admission, self.maximum_multi_admission,
            self.maximum_shortlist_failure, self.maximum_multi_shortlist_failure,
            self.maximum_per_capability_shortlist_failure,
        )
        if any(type(value) not in (int, float) or not 0 < value < 1 for value in ceilings):
            raise ValueError("Invalid qualification failure ceiling")


@dataclass(frozen=True, slots=True)
class SemanticQualificationPlan:
    """Local preregistration projection, not an approved qualification policy."""

    calibration_freeze_sha256: str
    development_sha256: str
    holdout_sha256: str
    criteria: SemanticQualificationCriteria
    frozen_at: str
    method_version: str = field(default="group_failure_exact_bonferroni_v1", init=False)

    def sha256(self) -> str:
        return diagnostic_sha256(asdict(self))


@dataclass(frozen=True, slots=True)
class SemanticGroupEndpoint:
    name: str
    group_count: int
    failure_count: int
    observed_failure_rate: float | None
    conditional_upper_bound: float | None
    endpoint_alpha: float
    maximum_failure_rate: float
    minimum_groups: int
    numerical_target_met: bool


@dataclass(frozen=True, slots=True)
class SemanticQualificationDiagnostic:
    """Conditional statistics; never an independent qualification receipt."""

    plan_sha256: str
    evaluation_run_id: str
    corpus_integrity: SemanticCorpusIntegrity
    evidence_complete: bool
    endpoints: tuple[SemanticGroupEndpoint, ...]
    shortlist_numerical_targets_met: bool
    selection_numerical_targets_met: bool
    independent_evaluation_admitted: bool = field(default=False, init=False)
    independent_groups_verified: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticCorpusArtifactRef:
    """Opaque existing owner-scoped artifact reference and exact byte digest."""

    artifact_id: str
    sha256: str


@dataclass(frozen=True, slots=True)
class SemanticCustodyObservation:
    """Redacted live artifact observation, not a durable custody receipt."""

    tenant_id: str
    custodian_user_id: str
    evaluator_user_id: str
    plan_sha256: str
    development_artifacts: tuple[SemanticCorpusArtifactRef, ...]
    holdout_artifacts: tuple[SemanticCorpusArtifactRef, ...]
    corpus_integrity: SemanticCorpusIntegrity
    observed_at: str
    independent_evaluation_admitted: bool = field(default=False, init=False)
    independent_groups_verified: bool = field(default=False, init=False)
    author_verified: bool = field(default=False, init=False)
    pre_exposure_verified: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)

    def sha256(self) -> str:
        return diagnostic_sha256(asdict(self))

    def source_sha256(self) -> str:
        """Stable source commitment, excluding the observation clock."""
        payload = asdict(self)
        del payload["observed_at"]
        return diagnostic_sha256(payload)


@dataclass(frozen=True, slots=True)
class SemanticCustodyProposal:
    """Read-back of a historical, non-authorizing preregistration proposal."""

    outcome_id: str
    tenant_id: str
    custodian_user_id: str
    evaluator_user_id: str
    plan_sha256: str
    calibration_freeze_sha256: str
    development_sha256: str
    holdout_sha256: str
    source_snapshot_sha256: str
    recorded_at: str
    reviewer_confirmed: bool = field(default=False, init=False)
    independent_evaluation_admitted: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticCustodyReviewObservation:
    """Acknowledgment of exact current sources, not a qualification grant."""

    proposal_outcome_id: str
    confirmation_outcome_id: str
    tenant_id: str
    custodian_user_id: str
    evaluator_user_id: str
    reviewer_user_id: str
    proposal_sha256: str
    reviewed_at: str
    exact_proposal_acknowledged: bool = field(default=True, init=False)
    independent_evaluation_admitted: bool = field(default=False, init=False)
    independent_groups_verified: bool = field(default=False, init=False)
    author_verified: bool = field(default=False, init=False)
    pre_exposure_verified: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticEvaluationReservation:
    """Historical single-use ledger reservation, deliberately not a lease."""

    outcome_id: str
    proposal_outcome_id: str
    confirmation_outcome_id: str
    plan_sha256: str
    recorded_at: str
    independent_evaluation_admitted: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class SemanticReservationRecovery:
    """Exact ledger observation after an uncertain reservation response.

    No execution or terminal outcome is inferred from a spent slot.
    """

    reservation_outcome_id: str
    proposal_outcome_id: str
    plan_sha256: str
    recorded_at: str
    review_withdrawn: bool
    reservation_spent: bool = field(default=True, init=False)
    execution_outcome: str = field(default="unknown", init=False)
    retry_authorized: bool = field(default=False, init=False)
    runtime_authorized: bool = field(default=False, init=False)
    promotion_eligible: bool = field(default=False, init=False)
