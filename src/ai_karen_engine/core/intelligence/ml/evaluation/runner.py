from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ai_karen_engine.core.intelligence.features import IntelligenceFeatures
from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    BenchmarkConfig,
    BenchmarkResult,
    EvaluationCase,
    MetricResult,
    PredictionOutcome,
    SemanticRankingEvaluation,
    SemanticCalibrationFreeze,
    SemanticQualificationCriteria,
    SemanticQualificationPlan,
    SemanticQualificationDiagnostic,
    diagnostic_sha256,
    SelectiveRankingEvaluation,
    evaluation_case_sha256,
)
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus, validate_semantic_holdout_structure,
)
from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
    compute_brier_score,
    compute_capability_metrics,
    compute_classification_metrics,
    compute_ece,
    compute_latency_metrics,
    compute_semantic_ranking_metrics,
    compute_semantic_group_endpoints,
    calibrate_selective_ranking,
    semantic_ranked_candidates,
    summarize_selective_ranking,
)

logger = logging.getLogger(__name__)


class BenchmarkRunner:
    def __init__(self, corpus: CanonicalEvaluationCorpus | None = None) -> None:
        self._corpus = corpus or CanonicalEvaluationCorpus()

    async def run(
        self,
        predictor: Any,
        config: BenchmarkConfig,
    ) -> BenchmarkResult:
        cases = self._corpus.get_cases(
            task=config.task,
            difficulty=config.difficulty,
            tags=config.tags,
            case_ids=config.case_ids,
        )
        if not cases:
            return self._empty_result(config)

        evaluation_started_at = datetime.now(timezone.utc)
        evaluation_run_id = uuid4().hex
        outcomes: list[PredictionOutcome] = []
        for case in cases:
            outcome = await self._run_case(predictor, case)
            outcomes.append(outcome)
        evaluation_finished_at = datetime.now(timezone.utc)

        # Benchmark evidence must originate from this model, not a fallback.
        for outcome in outcomes:
            prediction = outcome.prediction
            if prediction is None or outcome.error is not None:
                continue
            if (
                prediction.model_id != config.model_id
                or prediction.model_version != config.model_version
                or prediction.task != config.task
            ):
                outcome.error = "model_identity_mismatch"
                outcome.correct = False
            elif outcome.fallback_used:
                outcome.error = "fallback_is_not_candidate_evidence"
                outcome.correct = False

        metrics = self._collect_metrics(outcomes, config.task)
        latency_metrics = compute_latency_metrics(outcomes)
        metrics.update(latency_metrics)

        error_count = sum(1 for o in outcomes if o.error is not None)
        fallback_count = sum(1 for o in outcomes if o.fallback_used)
        abstention_count = sum(
            1 for o in outcomes
            if o.prediction is None
            or (hasattr(o.prediction, "label") and o.prediction.label in ("", "unknown"))
        )

        latencies = sorted(o.latency_ms for o in outcomes if o.latency_ms > 0)
        p50 = self._percentile(latencies, 0.50)
        p95 = self._percentile(latencies, 0.95)

        return BenchmarkResult(
            model_id=config.model_id,
            model_version=config.model_version,
            task=config.task,
            dataset_version=config.dataset_version,
            sample_count=len(cases),
            metrics=metrics,
            latency_p50_ms=p50,
            latency_p95_ms=p95,
            error_count=error_count,
            fallback_count=fallback_count,
            abstention_count=abstention_count,
            outcomes=outcomes,
            evaluation_run_id=evaluation_run_id,
            evaluation_started_at=evaluation_started_at,
            evaluation_finished_at=evaluation_finished_at,
        )

    async def run_semantic_ranking(
        self,
        intelligence: Any,
        *,
        encoder_model_id: str,
        encoder_model_version: str,
        partition: str = "baseline",
        expected_catalog_sha256: str | None = None,
    ) -> SemanticRankingEvaluation:
        """Run fixed synthetic probes through the existing analysis path.

        This offline diagnostic never issues a promotion receipt, records
        learning outcomes, dispatches capabilities or grants authorization.
        The reported encoder identity is checked but is not an artifact hash.
        """
        from ai_karen_engine.core.ai_runtime.capability_registry import get_capability_registry
        from ai_karen_engine.core.ai_runtime.capability_types import CapabilityStatus

        if not all(isinstance(value, str) and value.strip() for value in (
            encoder_model_id, encoder_model_version,
        )):
            raise ValueError("Expected encoder identity is required")

        def catalog_snapshot() -> tuple[tuple[str, str, str], ...]:
            return tuple(
                (item.id.value, item.name, item.description)
                for item in get_capability_registry().list()
                if item.status is CapabilityStatus.ENABLED
            )

        cases = self._corpus.semantic_ranking_partition(partition)
        catalog = catalog_snapshot()
        catalog_digest = diagnostic_sha256(catalog)
        if expected_catalog_sha256 is not None and expected_catalog_sha256 != catalog_digest:
            raise ValueError("Capability catalog changed before evaluation")
        catalog_ids = {item[0] for item in catalog}
        expected_ids = {identifier for case in cases for identifier in case.expected_value}
        if not cases or not expected_ids.issubset(catalog_ids):
            raise ValueError("Ranking evaluation requires the enabled core catalog")
        started = datetime.now(timezone.utc)
        outcomes: list[PredictionOutcome] = []
        for case in cases:
            start = time.perf_counter()
            prediction = None
            error = None
            try:
                analysis = await intelligence.analyze(
                    case.input_text, capability_ranking_requested=True,
                )
                evidence = analysis.semantic_features.get("capability_candidates")
                if isinstance(evidence, dict) and evidence.get("status") == "ranked_advisory":
                    candidates = evidence.get("candidates")
                    if (
                        evidence.get("encoder_model_id") != encoder_model_id
                        or evidence.get("encoder_model_version") != encoder_model_version
                    ):
                        error = "encoder_identity_mismatch"
                    elif (
                        not isinstance(candidates, list)
                        or len(candidates) != len(catalog_ids)
                        or any(not isinstance(item, dict) for item in candidates)
                        or any(not isinstance(item.get("capability_id"), str) for item in candidates)
                        or {item["capability_id"] for item in candidates} != catalog_ids
                    ):
                        error = "candidate_catalog_mismatch"
                    else:
                        # Diagnostic projection of observed metadata only. It is
                        # deliberately ineligible as a trained-model prediction.
                        prediction = Prediction(
                            task=PredictionTask.CAPABILITY,
                            label="advisory_ranking",
                            fallback_used=True,
                            inference_method="advisory_diagnostic_projection",
                            metadata={"semantic_candidates": evidence},
                        )
            except Exception as exc:
                error = "ranking_analysis_failed"
                logger.debug("Ranking probe %s failed: %s", case.case_id, type(exc).__name__)
            latency = (time.perf_counter() - start) * 1000.0
            if catalog_snapshot() != catalog:
                raise RuntimeError("Capability catalog changed during evaluation")
            outcomes.append(PredictionOutcome(
                case_id=case.case_id,
                task=case.task,
                prediction=prediction,
                expected_label=case.expected_label,
                expected_value=case.expected_value,
                fallback_used=prediction is not None,
                error=error,
                latency_ms=latency,
                evaluated_case_sha256=evaluation_case_sha256(case) or "",
            ))
        metrics = compute_semantic_ranking_metrics(outcomes)
        metrics.update(compute_latency_metrics(outcomes))
        return SemanticRankingEvaluation(
            dataset_version=cases[0].dataset_version,
            encoder_model_id=encoder_model_id,
            encoder_model_version=encoder_model_version,
            sample_count=len(cases),
            metrics=metrics,
            outcomes=tuple(outcomes),
            evaluation_run_id=uuid4().hex,
            evaluation_started_at=started,
            evaluation_finished_at=datetime.now(timezone.utc),
            catalog_sha256=catalog_digest,
        )

    def _validate_semantic_report(
        self, report: SemanticRankingEvaluation, cases: list[EvaluationCase],
    ) -> None:
        if (
            not isinstance(report, SemanticRankingEvaluation)
            or not report.evaluation_run_id
            or not report.encoder_model_id
            or not report.encoder_model_version
            or re.fullmatch(r"[0-9a-f]{64}", report.catalog_sha256) is None
            or report.evaluation_started_at.utcoffset() is None
            or report.evaluation_finished_at.utcoffset() is None
            or report.evaluation_finished_at < report.evaluation_started_at
            or report.evaluation_finished_at > datetime.now(timezone.utc)
        ):
            raise ValueError("Selective ranking report identity or window mismatch")
        from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId

        catalog_ids = {identifier.value for identifier in CapabilityId}
        if (
            not cases
            or report.sample_count != len(cases)
            or len(report.outcomes) != len(cases)
            or any(case.dataset_version != report.dataset_version for case in cases)
        ):
            raise ValueError("Selective ranking partition mismatch")
        for outcome, case in zip(report.outcomes, cases, strict=True):
            digest = evaluation_case_sha256(case)
            if (
                not digest
                or outcome.case_id != case.case_id
                or outcome.task != case.task
                or outcome.expected_label != case.expected_label
                or outcome.expected_value != case.expected_value
                or outcome.evaluated_case_sha256 != digest
            ):
                raise ValueError("Selective ranking case mismatch")
            ranked = semantic_ranked_candidates(outcome)
            if ranked:
                if {identifier for identifier, _ in ranked} != catalog_ids:
                    raise ValueError("Selective ranking candidate catalog mismatch")
                evidence = outcome.prediction.metadata["semantic_candidates"]
                if (
                    evidence["encoder_model_id"] != report.encoder_model_id
                    or evidence["encoder_model_version"] != report.encoder_model_version
                ):
                    raise ValueError("Selective ranking encoder identity mismatch")

    def freeze_semantic_calibration(
        self,
        calibration: SemanticRankingEvaluation,
        *,
        artifact_sha256: str,
        config_sha256: str,
        source_revision: str,
    ) -> SemanticCalibrationFreeze:
        """Create a local immutable rule before any evaluation inference."""
        if (
            re.fullmatch(r"[0-9a-f]{64}", artifact_sha256) is None
            or re.fullmatch(r"[0-9a-f]{64}", config_sha256) is None
            or re.fullmatch(r"[0-9a-f]{40}", source_revision) is None
        ):
            raise ValueError("Invalid calibration execution identity")
        self._validate_semantic_report(calibration, self._corpus.semantic_ranking_partition("calibration"))
        if not all(semantic_ranked_candidates(outcome) for outcome in calibration.outcomes):
            raise ValueError("Incomplete calibration ranking evidence")
        threshold, curve = calibrate_selective_ranking(calibration.outcomes)
        return SemanticCalibrationFreeze(
            encoder_model_id=calibration.encoder_model_id,
            encoder_model_version=calibration.encoder_model_version,
            artifact_sha256=artifact_sha256,
            config_sha256=config_sha256,
            source_revision=source_revision,
            catalog_sha256=calibration.catalog_sha256,
            calibration_run_id=calibration.evaluation_run_id,
            calibration_dataset_version=calibration.dataset_version,
            calibration_case_sha256=tuple(outcome.evaluated_case_sha256 for outcome in calibration.outcomes),
            calibration_ranking_sha256=diagnostic_sha256([
                semantic_ranked_candidates(outcome) for outcome in calibration.outcomes
            ]),
            calibration_finished_at=calibration.evaluation_finished_at.isoformat(),
            frozen_at=datetime.now(timezone.utc).isoformat(),
            threshold=threshold,
            calibration_curve=curve,
            calibration=summarize_selective_ranking(calibration.outcomes, threshold),
        )

    def evaluate_selective_ranking(
        self,
        frozen: SemanticCalibrationFreeze,
        evaluation: SemanticRankingEvaluation,
        *,
        expected_freeze_sha256: str,
        artifact_sha256: str,
        config_sha256: str,
        source_revision: str,
    ) -> SelectiveRankingEvaluation:
        """Replay only the frozen rule, never refit after observing evaluation.

        Local consistency, not independent custody or trusted timestamps.
        Only the already exposed canonical evaluation partition is accepted.
        """
        if (
            not isinstance(frozen, SemanticCalibrationFreeze)
            or frozen.sha256() != expected_freeze_sha256
        ):
            raise ValueError("Selective ranking freeze mismatch")
        self._validate_semantic_report(evaluation, self._corpus.semantic_ranking_partition("evaluation"))
        if (
            evaluation.evaluation_run_id == frozen.calibration_run_id
            or (frozen.encoder_model_id, frozen.encoder_model_version)
            != (evaluation.encoder_model_id, evaluation.encoder_model_version)
            or frozen.catalog_sha256 != evaluation.catalog_sha256
            or (frozen.artifact_sha256, frozen.config_sha256, frozen.source_revision)
            != (artifact_sha256, config_sha256, source_revision)
        ):
            raise ValueError("Selective ranking execution identity mismatch")
        if not (
            datetime.fromisoformat(frozen.calibration_finished_at)
            <= datetime.fromisoformat(frozen.frozen_at)
            <= evaluation.evaluation_started_at
        ):
            raise ValueError("Selective ranking freeze must precede evaluation")
        calibration_cases = self._corpus.semantic_ranking_partition("calibration")
        evaluation_cases = self._corpus.semantic_ranking_partition("evaluation")
        if (
            not calibration_cases
            or any(case.dataset_version != frozen.calibration_dataset_version for case in calibration_cases)
            or tuple(evaluation_case_sha256(case) for case in calibration_cases)
            != frozen.calibration_case_sha256
        ):
            raise ValueError("Selective ranking calibration corpus drift")
        all_cases = calibration_cases + evaluation_cases
        if (
            len({case.case_id for case in all_cases}) != len(all_cases)
            or len({case.input_text.strip().casefold() for case in all_cases}) != len(all_cases)
        ):
            raise ValueError("Selective ranking partitions overlap")
        return SelectiveRankingEvaluation(
            encoder_model_id=frozen.encoder_model_id,
            encoder_model_version=frozen.encoder_model_version,
            calibration_run_id=frozen.calibration_run_id,
            evaluation_run_id=evaluation.evaluation_run_id,
            calibration_dataset_version=frozen.calibration_dataset_version,
            evaluation_dataset_version=evaluation.dataset_version,
            threshold=frozen.threshold,
            calibration_curve=frozen.calibration_curve,
            calibration=frozen.calibration,
            evaluation=summarize_selective_ranking(evaluation.outcomes, frozen.threshold),
        )

    def freeze_semantic_qualification_plan(
        self,
        frozen: SemanticCalibrationFreeze,
        *,
        expected_freeze_sha256: str,
        development_sha256: str,
        holdout_sha256: str,
        criteria: SemanticQualificationCriteria,
    ) -> SemanticQualificationPlan:
        """Predeclare numerical targets without accessing holdout contents."""
        if (
            not isinstance(frozen, SemanticCalibrationFreeze)
            or frozen.sha256() != expected_freeze_sha256
            or not isinstance(criteria, SemanticQualificationCriteria)
            or any(
                not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
                for value in (development_sha256, holdout_sha256)
            )
            or development_sha256 == holdout_sha256
            or datetime.fromisoformat(frozen.frozen_at) > datetime.now(timezone.utc)
        ):
            raise ValueError("Invalid semantic qualification plan")
        return SemanticQualificationPlan(
            calibration_freeze_sha256=expected_freeze_sha256,
            development_sha256=development_sha256,
            holdout_sha256=holdout_sha256,
            criteria=criteria,
            frozen_at=datetime.now(timezone.utc).isoformat(),
        )

    def assess_semantic_qualification(
        self,
        plan: SemanticQualificationPlan,
        frozen: SemanticCalibrationFreeze,
        evaluation: SemanticRankingEvaluation,
        *,
        expected_plan_sha256: str,
        development: list[EvaluationCase],
        holdout: list[EvaluationCase],
        artifact_sha256: str,
        config_sha256: str,
        source_revision: str,
    ) -> SemanticQualificationDiagnostic:
        """Analyze supplied observations; never issue independent admission.

        No holdout execution path is introduced. Trusted custody, complete
        development inventory, actual reviewer and artifact attestation
        remain separate prerequisites, not inferred from local hashes.
        """
        if (
            not isinstance(plan, SemanticQualificationPlan)
            or plan.sha256() != expected_plan_sha256
            or not isinstance(frozen, SemanticCalibrationFreeze)
            or frozen.sha256() != plan.calibration_freeze_sha256
        ):
            raise ValueError("Semantic qualification commitment mismatch")
        integrity = validate_semantic_holdout_structure(
            development, holdout,
            expected_development_sha256=plan.development_sha256,
            expected_holdout_sha256=plan.holdout_sha256,
        )
        # Require every known exposed semantic case in the development
        # inventory. Group annotations may be assigned by the custodian;
        # no other field may silently change. Unknown prior exposures remain
        # outside what this local check can prove.
        exposed = [
            case for partition in ("baseline", "calibration", "evaluation")
            for case in self._corpus.semantic_ranking_partition(partition)
        ]
        development_fingerprints = {
            case.case_id: evaluation_case_sha256(replace(case, evaluation_group_id=None))
            for case in development
        }
        if any(
            development_fingerprints.get(case.case_id)
            != evaluation_case_sha256(replace(case, evaluation_group_id=None))
            for case in exposed
        ):
            raise ValueError("Semantic qualification known development inventory incomplete")
        calibration_cases = self._corpus.semantic_ranking_partition("calibration")
        if (
            not calibration_cases
            or any(case.dataset_version != frozen.calibration_dataset_version for case in calibration_cases)
            or tuple(evaluation_case_sha256(case) for case in calibration_cases)
            != frozen.calibration_case_sha256
        ):
            raise ValueError("Semantic qualification calibration corpus drift")
        self._validate_semantic_report(evaluation, holdout)
        if (
            evaluation.evaluation_run_id == frozen.calibration_run_id
            or (evaluation.encoder_model_id, evaluation.encoder_model_version)
            != (frozen.encoder_model_id, frozen.encoder_model_version)
            or evaluation.catalog_sha256 != frozen.catalog_sha256
            or (artifact_sha256, config_sha256, source_revision)
            != (frozen.artifact_sha256, frozen.config_sha256, frozen.source_revision)
        ):
            raise ValueError("Semantic qualification execution identity mismatch")
        if not (
            datetime.fromisoformat(frozen.frozen_at)
            <= datetime.fromisoformat(plan.frozen_at)
            <= evaluation.evaluation_started_at
        ):
            raise ValueError("Semantic qualification plan must precede evaluation")
        evidence_complete = all(semantic_ranked_candidates(outcome) for outcome in evaluation.outcomes)
        endpoints = compute_semantic_group_endpoints(
            tuple(holdout), evaluation.outcomes, frozen.threshold, plan.criteria,
        )
        shortlist = [item for item in endpoints if "shortlist" in item.name]
        selection = [item for item in endpoints if "shortlist" not in item.name]
        return SemanticQualificationDiagnostic(
            plan_sha256=expected_plan_sha256,
            evaluation_run_id=evaluation.evaluation_run_id,
            corpus_integrity=integrity,
            evidence_complete=evidence_complete,
            endpoints=endpoints,
            shortlist_numerical_targets_met=evidence_complete and all(
                item.numerical_target_met for item in shortlist
            ),
            selection_numerical_targets_met=evidence_complete and all(
                item.numerical_target_met for item in selection
            ),
        )

    async def run_and_record(
        self,
        predictor: Any,
        config: BenchmarkConfig,
        *,
        registry: Any,
        active_result: BenchmarkResult | None = None,
        actor: Any = None,
    ) -> tuple[BenchmarkResult, str]:
        """Run the canonical evaluation before recording a candidate receipt.

        Callers must authorize this operation in the governed execution layer;
        a receipt cannot be created solely from manifest-provided metrics.
        """
        from ai_karen_engine.core.intelligence.ml.evaluation.evidence import (
            EvaluationEvidenceStore,
        )

        from ai_karen_engine.auth.rbac_middleware import (
            Permission, get_rbac_manager,
        )
        tenant = str(getattr(actor, "tenant_id", "") or "")
        user = str(getattr(actor, "user_id", "") or "")
        if (
            not tenant or tenant == "default" or not user
            or not get_rbac_manager().has_permission(actor, Permission.TRAINING_EXECUTE)
        ):
            raise PermissionError("Governed benchmark authorization is required")
        manifest = registry.get(config.model_id)
        if (
            manifest is None
            or manifest.status != "CANDIDATE"
            or manifest.model_version != config.model_version
            or manifest.purpose != config.task.value
            or not manifest.model_id.startswith(
                "tenant-" + hashlib.sha256(tenant.encode("utf-8")).hexdigest()[:16] + "-"
            )
            or not registry.validate_artifact(manifest)
        ):
            raise ValueError("Registered candidate identity or artifact is invalid")
        from ai_karen_engine.core.intelligence.ml.predictors.registry_classifier import (
            RegistryBackedClassifier,
        )
        from ai_karen_engine.core.intelligence.ml.predictors.registry_spacy import (
            SpacyCandidateBenchmarkPredictor,
        )
        if manifest.architecture == "spacy":
            valid_predictor = (
                isinstance(predictor, SpacyCandidateBenchmarkPredictor)
                and manifest.metrics.get("mode") == "textcat"
            )
        else:
            valid_predictor = isinstance(predictor, RegistryBackedClassifier)
        if (
            not valid_predictor
            or predictor._candidate_model_id != config.model_id
            or predictor._tenant_id != tenant
            or predictor._registry.registry_dir.resolve() != registry.registry_dir.resolve()
        ):
            raise PermissionError("Canonical tenant-scoped candidate predictor required")
        result = await self.run(predictor, config)
        # Re-check ownership and artifact after potentially lengthy evaluation.
        latest = registry.get(config.model_id)
        if (
            latest is None
            or latest.status != "CANDIDATE"
            or latest.model_version != manifest.model_version
            or latest.artifact_hash != manifest.artifact_hash
            or latest.artifact_path != manifest.artifact_path
            or not registry.validate_artifact(latest)
        ):
            raise ValueError("Candidate changed during benchmark evaluation")
        receipt = EvaluationEvidenceStore(registry.registry_dir)._record(
            manifest, result, active_result=active_result
        )
        # This adds no second benchmark engine. The canonical benchmark
        # runner is the sole source of verified labels; Intelligence writes
        # only a scoped numeric projection using the existing OutcomeStore.
        from ai_karen_engine.config.learning import get_learning_settings
        if get_learning_settings().verified_evaluation_outcomes_enabled:
            await self._project_verified_ml_evidence(
                result=result, receipt=receipt,
                tenant_id=tenant, user_id=user,
            )
        return result, receipt

    @staticmethod
    async def _project_verified_ml_evidence(
        *, result: BenchmarkResult, receipt: str,
        tenant_id: str, user_id: str,
    ) -> int:
        """Emit governed verified predictor records, never raw examples.

        Called only after benchmark RBAC, candidate artifact verification,
        canonical corpus evaluation, and an issued benchmark receipt.
        This is a strict all-records-required gate: any failed durable
        append is propagated and cannot be reported as a successful
        learning projection.
        """
        from ai_karen_engine.core.intelligence.ml.durable_outcomes import (
            GovernedMLLearningEvidence,
        )
        from ai_karen_engine.core.intelligence.ml.online_learning import (
            MLOutcomeRecord,
        )

        if not all(isinstance(v, str) and v for v in (
            receipt, tenant_id, user_id, result.model_id, result.model_version,
            result.dataset_version,
        )):
            raise ValueError("Benchmark evidence requires verified identity")
        if result.sample_count != len(result.outcomes):
            raise ValueError("Benchmark outcome set is incomplete")
        records: list[MLOutcomeRecord] = []
        references: list[str] = []
        for item in result.outcomes:
            # Only observed, correctly attributed predictions can enter ML
            # learning. Failed inference and fallback identities are not
            # ground-truth predictor evaluations.
            prediction = item.prediction
            if prediction is None or item.error or item.fallback_used:
                continue
            if (
                prediction.task != result.task
                or item.task != result.task
                or prediction.model_id != result.model_id
                or prediction.model_version != result.model_version
                or not prediction.feature_version
                or not isinstance(item.correct, bool)
            ):
                raise ValueError("Benchmark evaluation model identity mismatch")
            case_hash = hashlib.sha256(item.case_id.encode("utf-8")).hexdigest()
            outcome_hash = hashlib.sha256(
                f"{tenant_id}:{receipt}:{case_hash}".encode("utf-8")
            ).hexdigest()
            records.append(MLOutcomeRecord(
                outcome_id=f"ml_benchmark_{outcome_hash}",
                task=result.task,
                model_id=result.model_id,
                model_version=result.model_version,
                feature_version=prediction.feature_version,
                predicted_label="",  # Never persist raw labels.
                expected_label="",
                correct=item.correct,
                raw_probability=item.raw_probability,
                calibrated_probability=item.calibrated_probability,
                confidence=prediction.confidence,
                latency_ms=item.latency_ms,
                fallback_used=False,
                calibration_error=abs(
                    float(item.calibrated_probability) - float(item.correct)
                ),
            ))
            references.append(
                f"benchmark:{receipt}:{case_hash[:24]}"
            )
        if not records:
            # Do not claim learned quality or create empty database writes
            # when every benchmark case abstained, errored or fell back.
            return 0
        projection = GovernedMLLearningEvidence(
            tenant_id=tenant_id, user_id=user_id,
        )
        receipt_result = await projection.record_verified_batch([
            (record, "heldout_evaluation", reference)
            for record, reference in zip(records, references)
        ])
        stored = receipt_result["stored_count"]
        if receipt_result.get("stored") is not True or stored != len(records):
            raise RuntimeError(
                "Governed benchmark learning batch was not fully acknowledged"
            )
        logger.info(
            "intelligence.evaluation.durable_ml_projection_verified",
            extra={
                "tenant_id": tenant_id,
                "model_id": result.model_id,
                "model_version": result.model_version,
                "stored_count": stored,
                "evaluated_count": result.sample_count,
            },
        )
        return stored

    async def _run_case(self, predictor: Any, case: EvaluationCase) -> PredictionOutcome:
        evaluated_case_digest = evaluation_case_sha256(case) or ""
        features = IntelligenceFeatures(
            text=case.input_text,
            **case.features,
        )
        prediction: Prediction | None = None
        error: str | None = None
        latency_ms = 0.0
        fallback_used = False

        start = time.perf_counter()
        try:
            result = predictor.predict(features)
            if hasattr(result, "__await__"):
                prediction = await result
            else:
                prediction = result
            latency_ms = (time.perf_counter() - start) * 1000.0
        except Exception as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            error = str(exc)
            logger.debug("Benchmark case %s failed: %s", case.case_id, exc)

        if prediction is not None:
            fallback_used = bool(getattr(prediction, "fallback_used", False))

        correct = self._is_correct(case, prediction)
        raw_prob = 0.0
        calibrated_prob = 0.0
        if prediction is not None:
            raw_prob = prediction.probability if prediction.probability > 0 else prediction.confidence
            calibrated_prob = raw_prob

        return PredictionOutcome(
            case_id=case.case_id,
            task=case.task,
            prediction=prediction,
            expected_label=case.expected_label,
            expected_value=case.expected_value,
            correct=correct,
            raw_probability=raw_prob,
            calibrated_probability=calibrated_prob,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            error=error,
            evaluated_case_sha256=evaluated_case_digest,
        )

    def _is_correct(self, case: EvaluationCase, prediction: Prediction | None) -> bool:
        if prediction is None:
            return False
        if case.task == PredictionTask.CAPABILITY:
            expected = set(case.expected_value or [])
            predicted = {
                cap for cap, score in (prediction.value or {}).items() if score >= 0.3
            }
            return predicted == expected
        if case.task == PredictionTask.MEMORY_RELEVANCE:
            return prediction.label == case.expected_label
        return prediction.label == case.expected_label

    def _collect_metrics(
        self, outcomes: list[PredictionOutcome], task: PredictionTask
    ) -> dict[str, MetricResult]:
        metrics: dict[str, MetricResult] = {}

        if task == PredictionTask.CAPABILITY:
            metrics.update(compute_capability_metrics(outcomes))
        else:
            metrics.update(compute_classification_metrics(outcomes))

        metrics["brier_score"] = compute_brier_score(outcomes)
        ece_result, _ = compute_ece(outcomes)
        metrics["ece"] = ece_result

        return metrics

    def _empty_result(self, config: BenchmarkConfig) -> BenchmarkResult:
        return BenchmarkResult(
            model_id=config.model_id,
            model_version=config.model_version,
            task=config.task,
            dataset_version=config.dataset_version,
            sample_count=0,
            metrics={},
            latency_p50_ms=0.0,
            latency_p95_ms=0.0,
            error_count=0,
            fallback_count=0,
            abstention_count=0,
        )

    @staticmethod
    def _percentile(sorted_data: list[float], p: float) -> float:
        if not sorted_data:
            return 0.0
        k = (len(sorted_data) - 1) * p
        f = math.floor(k)
        c = math.ceil(k)
        if f == c:
            return sorted_data[int(k)]
        return sorted_data[f] * (c - k) + sorted_data[c] * (k - f)

