from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    BenchmarkConfig,
    EvaluationCase,
    PredictionOutcome,
)
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import CanonicalEvaluationCorpus
from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
    compute_brier_score,
    compute_capability_metrics,
    compute_classification_metrics,
    compute_ece,
    compute_latency_metrics,
    compute_reliability_curve,
)
from ai_karen_engine.core.intelligence.ml.evaluation.runner import BenchmarkRunner


@pytest.mark.asyncio
async def test_corpus_contains_all_tasks():
    cases = CanonicalEvaluationCorpus.all_cases()
    tasks = {c.task for c in cases}
    assert PredictionTask.INTENT in tasks
    assert PredictionTask.DOMAIN in tasks
    assert PredictionTask.COMPLEXITY in tasks
    assert PredictionTask.AMBIGUITY in tasks
    assert PredictionTask.MEMORY_RELEVANCE in tasks
    assert PredictionTask.CAPABILITY in tasks


@pytest.mark.asyncio
async def test_corpus_filtering():
    cases = CanonicalEvaluationCorpus.get_cases(
        task=PredictionTask.INTENT, tags=["adversarial"]
    )
    assert all(c.task == PredictionTask.INTENT for c in cases)
    assert all("adversarial" in c.tags for c in cases)


@pytest.mark.asyncio
async def test_corpus_case_count():
    cases = CanonicalEvaluationCorpus.get_cases(task=PredictionTask.INTENT)
    assert len(cases) >= 10


@pytest.mark.asyncio
async def test_classification_metrics_all_correct():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, label="a"),
            expected_label="a",
            correct=True,
            raw_probability=0.9,
            calibrated_probability=0.9,
        ),
        PredictionOutcome(
            case_id="c2",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, label="b"),
            expected_label="b",
            correct=True,
            raw_probability=0.8,
            calibrated_probability=0.8,
        ),
    ]
    metrics = compute_classification_metrics(outcomes)
    assert metrics["accuracy"].value == 1.0
    assert metrics["macro_f1"].value == 1.0


@pytest.mark.asyncio
async def test_classification_metrics_all_wrong():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, label="a"),
            expected_label="b",
            correct=False,
            raw_probability=0.9,
            calibrated_probability=0.9,
        ),
    ]
    metrics = compute_classification_metrics(outcomes)
    assert metrics["accuracy"].value == 0.0
    assert metrics["macro_f1"].value == 0.0


@pytest.mark.asyncio
async def test_capability_metrics():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.CAPABILITY,
            prediction=Prediction(
                task=PredictionTask.CAPABILITY,
                label="candidates",
                value={"web_search": 0.8, "code_execution": 0.1},
            ),
            expected_label="web_search",
            expected_value=["web_search"],
            correct=True,
            raw_probability=0.8,
            calibrated_probability=0.8,
        ),
        PredictionOutcome(
            case_id="c2",
            task=PredictionTask.CAPABILITY,
            prediction=Prediction(
                task=PredictionTask.CAPABILITY,
                label="candidates",
                value={"web_search": 0.9, "calendar": 0.7},
            ),
            expected_label="web_search,calendar",
            expected_value=["web_search", "calendar"],
            correct=True,
            raw_probability=0.9,
            calibrated_probability=0.9,
        ),
    ]
    metrics = compute_capability_metrics(outcomes)
    assert "micro_f1" in metrics
    assert "macro_f1" in metrics


@pytest.mark.asyncio
async def test_brier_score_perfect():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=1.0, confidence=1.0),
            expected_label="a",
            correct=True,
            raw_probability=1.0,
            calibrated_probability=1.0,
        ),
    ]
    assert compute_brier_score(outcomes).value == 0.0


@pytest.mark.asyncio
async def test_brier_score_worst():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=1.0, confidence=1.0),
            expected_label="a",
            correct=False,
            raw_probability=1.0,
            calibrated_probability=1.0,
        ),
    ]
    assert compute_brier_score(outcomes).value == 1.0


@pytest.mark.asyncio
async def test_ece_perfect():
    outcomes = [
        PredictionOutcome(
            case_id=f"c{i}",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=1.0, confidence=1.0),
            expected_label="a",
            correct=True,
            raw_probability=1.0,
            calibrated_probability=1.0,
        )
        for i in range(10)
    ]
    metric, bins = compute_ece(outcomes, n_bins=10)
    assert metric.value == pytest.approx(0.0, abs=1e-6)
    assert len(bins) == 1


@pytest.mark.asyncio
async def test_ece_miscalibrated():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=0.9, confidence=0.9),
            expected_label="a",
            correct=False,
            raw_probability=0.9,
            calibrated_probability=0.9,
        ),
        PredictionOutcome(
            case_id="c2",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=0.1, confidence=0.1),
            expected_label="a",
            correct=True,
            raw_probability=0.1,
            calibrated_probability=0.1,
        ),
    ]
    metric, bins = compute_ece(outcomes, n_bins=10)
    assert metric.value > 0.0


@pytest.mark.asyncio
async def test_reliability_curve():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT, probability=0.9, confidence=0.9),
            expected_label="a",
            correct=True,
            raw_probability=0.9,
            calibrated_probability=0.9,
        ),
    ]
    bins = compute_reliability_curve(outcomes, n_bins=10)
    assert len(bins) == 1
    assert bins[0].count == 1


@pytest.mark.asyncio
async def test_latency_metrics():
    outcomes = [
        PredictionOutcome(
            case_id="c1",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT),
            expected_label="a",
            correct=True,
            latency_ms=10.0,
        ),
        PredictionOutcome(
            case_id="c2",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT),
            expected_label="a",
            correct=True,
            latency_ms=20.0,
        ),
        PredictionOutcome(
            case_id="c3",
            task=PredictionTask.INTENT,
            prediction=Prediction(task=PredictionTask.INTENT),
            expected_label="a",
            correct=True,
            latency_ms=30.0,
        ),
    ]
    metrics = compute_latency_metrics(outcomes)
    assert metrics["p50_latency_ms"].value == 20.0
    assert metrics["p95_latency_ms"].value == 29.0


@pytest.mark.asyncio
async def test_runner_with_mock_predictor():
    class MockPredictor:
        async def predict(self, features):
            return Prediction(task=PredictionTask.INTENT, label="information_seeking", confidence=0.9, model_id="mock-model", model_version="v1")

    runner = BenchmarkRunner()
    config = BenchmarkConfig(
        model_id="mock-model",
        model_version="v1",
        task=PredictionTask.INTENT,
        case_ids=["intent-001"],
    )
    result = await runner.run(MockPredictor(), config)
    assert result.sample_count == 1
    assert result.model_id == "mock-model"
    assert "accuracy" in result.metrics


@pytest.mark.asyncio
async def test_runner_error_handling():
    class FailingPredictor:
        async def predict(self, features):
            raise RuntimeError("predictor boom")

    runner = BenchmarkRunner()
    config = BenchmarkConfig(
        model_id="failing-model",
        model_version="v1",
        task=PredictionTask.INTENT,
        case_ids=["intent-001"],
    )
    result = await runner.run(FailingPredictor(), config)
    assert result.error_count == 1
    assert result.sample_count == 1


@pytest.mark.asyncio
async def test_runner_sync_predictor():
    class SyncPredictor:
        def predict(self, features):
            return Prediction(task=PredictionTask.INTENT, label="information_seeking", confidence=0.9, model_id="sync-model", model_version="v1")

    runner = BenchmarkRunner()
    config = BenchmarkConfig(
        model_id="sync-model",
        model_version="v1",
        task=PredictionTask.INTENT,
        case_ids=["intent-001"],
    )
    result = await runner.run(SyncPredictor(), config)
    assert result.sample_count == 1
    assert result.metrics["accuracy"].value == 1.0


@pytest.mark.asyncio
async def test_runner_rejects_model_identity_mismatch_as_benchmark_evidence():
    class WrongModelPredictor:
        async def predict(self, features):
            return Prediction(
                task=PredictionTask.INTENT,
                label="information_seeking",
                model_id="another-model",
                model_version="v1",
                confidence=0.99,
            )

    result = await BenchmarkRunner().run(
        WrongModelPredictor(),
        BenchmarkConfig(
            model_id="candidate", model_version="v1",
            task=PredictionTask.INTENT, case_ids=["intent-001"],
        ),
    )
    assert result.error_count == 1
    assert result.outcomes[0].error == "model_identity_mismatch"
    assert result.outcomes[0].correct is False


@pytest.mark.asyncio
async def test_runner_rejects_fallback_with_matching_model_identity():
    class FallbackPredictor:
        async def predict(self, features):
            return Prediction(
                task=PredictionTask.INTENT,
                label="information_seeking",
                model_id="candidate",
                model_version="v1",
                fallback_used=True,
            )

    result = await BenchmarkRunner().run(
        FallbackPredictor(),
        BenchmarkConfig(
            model_id="candidate", model_version="v1",
            task=PredictionTask.INTENT, case_ids=["intent-001"],
        ),
    )
    assert result.error_count == 1
    assert result.outcomes[0].error == "fallback_is_not_candidate_evidence"
    assert not result.outcomes[0].correct


@pytest.mark.asyncio
async def test_run_and_record_requires_governed_authorization_before_execution():
    class NeverRunPredictor:
        def predict(self, features):
            raise AssertionError("Unauthorized benchmark executed")

    class NeverReadRegistry:
        def get(self, model_id):
            raise AssertionError("Unauthorized registry accessed")

    runner = BenchmarkRunner()
    with pytest.raises(PermissionError, match="authorization"):
        await runner.run_and_record(
            NeverRunPredictor(),
            BenchmarkConfig(
                model_id="candidate", model_version="v1",
                task=PredictionTask.INTENT,
            ),
            registry=NeverReadRegistry(),
        )


@pytest.mark.asyncio
async def test_benchmark_does_not_credit_wrong_task_or_version():
    class WrongVersion:
        def predict(self, features):
            return Prediction(
                task=PredictionTask.DOMAIN,
                label="information_seeking",
                model_id="candidate",
                model_version="different-version",
            )

    result = await BenchmarkRunner().run(
        WrongVersion(),
        BenchmarkConfig(
            model_id="candidate",
            model_version="v1",
            task=PredictionTask.INTENT,
            case_ids=["intent-001"],
        ),
    )
    assert result.error_count == 1
    assert result.outcomes[0].error == "model_identity_mismatch"
    assert result.outcomes[0].correct is False


@pytest.mark.asyncio
async def test_governed_benchmark_rejects_other_tenant_before_execution(monkeypatch):
    from types import SimpleNamespace
    from ai_karen_engine.auth import rbac_middleware

    monkeypatch.setattr(
        rbac_middleware,
        "get_rbac_manager",
        lambda: SimpleNamespace(has_permission=lambda actor, permission: True),
    )

    class Registry:
        def get(self, model_id):
            return SimpleNamespace(
                model_id=model_id,
                status="candidate",
                model_version="v1",
                purpose=PredictionTask.INTENT.value,
            )

        def validate_artifact(self, manifest):
            raise AssertionError("Cross-tenant artifact was inspected")

    class Predictor:
        def predict(self, features):
            raise AssertionError("Cross-tenant predictor was executed")

    import hashlib
    tenant_b_key = hashlib.sha256(b"tenant-b").hexdigest()[:16]
    config = BenchmarkConfig(
        model_id=f"tenant-{tenant_b_key}-intent-candidate",
        model_version="v1",
        task=PredictionTask.INTENT,
    )
    with pytest.raises(ValueError, match="candidate identity"):
        await BenchmarkRunner().run_and_record(
            Predictor(),
            config,
            registry=Registry(),
            actor=SimpleNamespace(tenant_id="tenant-a", user_id="user-a"),
        )


@pytest.mark.asyncio
async def test_governed_benchmark_rejects_actor_without_permission(monkeypatch):
    from types import SimpleNamespace
    from ai_karen_engine.auth import rbac_middleware

    monkeypatch.setattr(
        rbac_middleware,
        "get_rbac_manager",
        lambda: SimpleNamespace(has_permission=lambda actor, permission: False),
    )

    class Registry:
        def get(self, model_id):
            raise AssertionError("Denied actor reached registry")

    with pytest.raises(PermissionError, match="authorization"):
        await BenchmarkRunner().run_and_record(
            object(),
            BenchmarkConfig(
                model_id="candidate",
                model_version="v1",
                task=PredictionTask.INTENT,
            ),
            registry=Registry(),
            actor=SimpleNamespace(tenant_id="tenant-a", user_id="user-a"),
        )


@pytest.mark.asyncio
async def test_governed_runner_rechecks_candidate_after_execution(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from ai_karen_engine.auth import rbac_middleware
    from ai_karen_engine.core.intelligence.ml.contracts import MLModelManifest, ModelStatus
    from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry
    from ai_karen_engine.core.intelligence.ml.predictors.registry_classifier import RegistryBackedClassifier

    monkeypatch.setattr(
        rbac_middleware, "get_rbac_manager",
        lambda: SimpleNamespace(has_permission=lambda actor, permission: True),
    )
    tenant = "tenant-a"
    model_id = f"tenant-{hashlib.sha256(tenant.encode()).hexdigest()[:16]}-intent-run"
    registry = MLModelRegistry(registry_dir=str(tmp_path))
    candidate = MLModelManifest(
        model_id=model_id, purpose="intent", architecture="trained",
        artifact_path=str(tmp_path), artifact_hash="integrity",
        model_version="v1", feature_version="v1",
        status=ModelStatus.CANDIDATE.value,
    )
    registry.register(candidate)
    monkeypatch.setattr(registry, "validate_artifact", lambda manifest: True)
    predictor = RegistryBackedClassifier(
        PredictionTask.INTENT, registry=registry,
        tenant_id=tenant, candidate_model_id=model_id,
    )
    async def change_during_run(*args, **kwargs):
        from dataclasses import replace
        registry._manifests[model_id] = replace(registry.get(model_id), artifact_hash="changed")
        return object()
    monkeypatch.setattr(BenchmarkRunner, "run", change_during_run)
    with pytest.raises(ValueError, match="changed during benchmark"):
        await BenchmarkRunner().run_and_record(
            predictor,
            BenchmarkConfig(model_id=model_id, model_version="v1", task=PredictionTask.INTENT),
            registry=registry,
            actor=SimpleNamespace(tenant_id=tenant, user_id="operator"),
        )


def _ranking_outcome(case_id, expected, candidates, **overrides):
    evidence = {
        "status": "ranked_advisory",
        "source": "core_capability_registry",
        "method": "cosine_similarity",
        "calibrated": False,
        "revision_immutable": False,
        "encoder_model_id": "test-encoder",
        "encoder_model_version": "test-version",
        "candidates": [
            {"capability_id": identifier, "relevance": relevance}
            for identifier, relevance in candidates
        ],
    }
    evidence.update(overrides)
    return PredictionOutcome(
        case_id=case_id,
        task=PredictionTask.CAPABILITY,
        prediction=Prediction(
            task=PredictionTask.CAPABILITY,
            fallback_used=True,
            metadata={"semantic_candidates": evidence},
        ),
        expected_label="",
        expected_value=expected,
    )


def test_semantic_ranking_metrics_count_unavailable_in_denominator():
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
        compute_semantic_ranking_metrics,
    )

    outcomes = [
        _ranking_outcome("first", ["text.summarize"], [
            ("text.summarize", 0.9), ("text.generate", 0.5),
        ]),
        _ranking_outcome("second", ["text.summarize", "text.embed"], [
            ("text.generate", 0.9), ("text.summarize", 0.8),
            ("vision.analyze", 0.7), ("text.embed", 0.6),
        ]),
        _ranking_outcome("missing", ["text.embed"], [], status="unavailable"),
        _ranking_outcome("ambiguous", [], [
            ("text.generate", 0.8), ("text.summarize", 0.8),
        ]),
        _ranking_outcome("abstained", [], [], status="unavailable"),
    ]
    metrics = compute_semantic_ranking_metrics(outcomes)
    assert metrics["ranking_top1_accuracy"].value == pytest.approx(1 / 3)
    assert metrics["ranking_recall_at_3"].value == pytest.approx(0.5)
    assert metrics["ranking_mean_reciprocal_rank"].value == pytest.approx(0.5)
    assert metrics["ranking_coverage"].value == pytest.approx(3 / 5)
    assert metrics["ranking_unavailable_rate"].value == pytest.approx(2 / 5)
    assert metrics["ranking_ambiguous_ranked_rate"].value == pytest.approx(0.5)
    assert metrics["ranking_mean_margin"].value == pytest.approx(0.5 / 3)
    assert metrics["ranking_top1_accuracy"].sample_count == 3
    assert all(m.metadata["advisory_only"] for m in metrics.values())


@pytest.mark.parametrize("candidates,overrides", [
    ([("text.embed", float("nan"))], {}),
    ([("text.embed", float("inf"))], {}),
    ([("text.embed", True)], {}),
    ([("text.embed", 1.1)], {}),
    ([("text.embed", 0.8), ("text.embed", 0.7)], {}),
    ([("text.embed", 0.5), ("text.generate", 0.9)], {}),
    ([("text.embed", 0.8)], {"calibrated": True}),
    ([("text.embed", 0.8)], {"encoder_model_id": ""}),
    ([("text.embed", 0.8)], {"source": "unknown"}),
])
def test_semantic_ranking_metrics_reject_invalid_evidence(candidates, overrides):
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
        compute_semantic_ranking_metrics,
    )

    result = compute_semantic_ranking_metrics([
        _ranking_outcome("invalid", ["text.embed"], candidates, **overrides),
    ])
    assert result["ranking_coverage"].value == 0
    assert result["ranking_unavailable_rate"].value == 1
    assert result["ranking_top1_accuracy"].value == 0
    assert result["ranking_top1_accuracy"].sample_count == 1


def test_semantic_ranking_metrics_reject_duplicate_cases_and_invalid_oracles():
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
        compute_semantic_ranking_metrics,
    )

    outcome = _ranking_outcome("same", ["text.embed"], [("text.embed", 0.9)])
    with pytest.raises(ValueError, match="Duplicate"):
        compute_semantic_ranking_metrics([outcome, outcome])
    outcome.expected_value = ["text.embed", "text.embed"]
    with pytest.raises(ValueError, match="oracle"):
        compute_semantic_ranking_metrics([outcome])


def test_semantic_ranking_corpus_is_separate_and_covers_core_ids():
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId

    cases = CanonicalEvaluationCorpus.semantic_ranking_cases()
    assert len(cases) == 16
    assert len({case.case_id for case in cases}) == len(cases)
    assert {identifier for case in cases for identifier in case.expected_value} == {
        identifier.value for identifier in CapabilityId
    }
    assert sum(not case.expected_value for case in cases) == 3
    assert not ({case.case_id for case in cases} & {
        case.case_id for case in CanonicalEvaluationCorpus.all_cases()
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "identity", "catalog", "unavailable", "exception", "mutation"])
async def test_semantic_ranking_runner_is_diagnostic_only(monkeypatch, fault):
    from types import SimpleNamespace

    from ai_karen_engine.core.ai_runtime import capability_registry
    from ai_karen_engine.core.ai_runtime.capability_types import (
        CapabilityDefinition, CapabilityId,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        BenchmarkResult, SemanticRankingEvaluation,
    )

    registry = capability_registry.CapabilityRegistry()
    for identifier in CapabilityId:
        registry.register(CapabilityDefinition(identifier, identifier.value, "test description"))
    monkeypatch.setattr(capability_registry, "get_capability_registry", lambda: registry)
    cases = CanonicalEvaluationCorpus.semantic_ranking_cases()
    calls = []

    class Analysis:
        async def analyze(self, text, *, capability_ranking_requested):
            assert capability_ranking_requested is True
            calls.append(text)
            if fault == "exception":
                raise RuntimeError("simulated analysis failure")
            candidates = [(identifier.value, 0.5) for identifier in CapabilityId]
            candidates.sort()
            if fault == "catalog":
                candidates.pop()
            if fault == "mutation":
                registry.clear()
            evidence = _ranking_outcome(
                "projection", [], candidates,
                encoder_model_id="wrong" if fault == "identity" else "test-encoder",
                status="unavailable" if fault == "unavailable" else "ranked_advisory",
            ).prediction.metadata["semantic_candidates"]
            return SimpleNamespace(semantic_features={"capability_candidates": evidence})

    runner = BenchmarkRunner()
    with pytest.raises(ValueError, match="catalog changed before evaluation"):
        await runner.run_semantic_ranking(
            Analysis(), encoder_model_id="test-encoder", encoder_model_version="test-version",
            expected_catalog_sha256="0" * 64,
        )
    assert not calls
    if fault == "mutation":
        with pytest.raises(RuntimeError, match="catalog changed"):
            await runner.run_semantic_ranking(
                Analysis(), encoder_model_id="test-encoder", encoder_model_version="test-version",
            )
        return
    result = await runner.run_semantic_ranking(
        Analysis(), encoder_model_id="test-encoder", encoder_model_version="test-version",
    )
    assert isinstance(result, SemanticRankingEvaluation)
    assert not isinstance(result, BenchmarkResult)
    assert result.runtime_authorized is False
    assert result.promotion_eligible is False
    assert result.revision_immutable is False
    assert calls == [case.input_text for case in cases]
    assert result.sample_count == len(cases)
    assert all(outcome.evaluated_case_sha256 for outcome in result.outcomes)
    assert result.metrics["ranking_coverage"].value == (1 if fault is None else 0)
    assert result.metrics["p95_latency_ms"].sample_count == len(cases)
    assert "brier_score" not in result.metrics
    assert "ece" not in result.metrics
    if fault is None:
        assert all(outcome.prediction.fallback_used for outcome in result.outcomes)
    else:
        assert all(outcome.prediction is None for outcome in result.outcomes)


@pytest.mark.parametrize(
    "health_override,metadata_override,expected",
    [
        ({}, {}, None),
        ({"status": "degraded"}, {}, "local_encoder_not_ready"),
        ({"model_loaded": False}, {}, "local_encoder_not_ready"),
        ({"fallback_mode": True}, {}, "local_encoder_not_ready"),
        ({}, {"fallback_used": True}, "local_encoder_not_ready"),
        ({"model_loaded": 1}, {}, "local_encoder_not_ready"),
        ({}, {"fallback_used": None}, "local_encoder_not_ready"),
        ({}, {"model_id": "wrong-model"}, "encoder_identity_mismatch"),
        ({}, {"model_version": "wrong-version"}, "encoder_identity_mismatch"),
    ],
)
def test_live_ranking_encoder_preflight(health_override, metadata_override, expected):
    from pathlib import Path
    from runpy import run_path

    script = (
        Path(__file__).resolve().parents[5]
        / "scripts/ci/semantic_capability_ranking_live_proof.py"
    )
    preflight = run_path(str(script))["encoder_preflight"]
    health = {"status": "ready", "model_loaded": True, "fallback_mode": False}
    metadata = {
        "model_id": "distilbert-base-uncased",
        "model_version": "current",
        "fallback_used": False,
    }
    health.update(health_override)
    metadata.update(metadata_override)
    assert preflight(
        health, metadata, "distilbert-base-uncased", "current",
    ) == expected


@pytest.mark.asyncio
async def test_encoder_artifact_observation_detects_content_drift(tmp_path, monkeypatch):
    import hashlib

    from ai_karen_engine.core.intelligence.ml.encoders.distilbert import (
        DistilBertSemanticEncoder,
    )
    from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry

    source = tmp_path / "snapshot"
    source.mkdir()
    artifact = source / "config.json"
    artifact.write_bytes(b'{}')
    registry = MLModelRegistry(str(tmp_path / "registry"))
    from ai_karen_engine.core.model_runtime.model_artifact_identity import observe_snapshot

    # Initialize the actual state contract while injecting only heavyweight load.
    monkeypatch.setattr(DistilBertSemanticEncoder, "_initialize", lambda self: None)
    encoder = DistilBertSemanticEncoder(registry=registry)
    encoder._loaded_model_source = source
    encoder._artifact_observation = observe_snapshot(source)
    encoder.model = object()
    encoder.fallback_mode = False

    file_digest = hashlib.sha256(b'{}').hexdigest()
    expected = hashlib.sha256(
        f"config.json\t2\t{file_digest}\n".encode("utf-8")
    ).hexdigest()
    before = await encoder.observe_artifact_sha256()
    assert before == expected
    assert registry.compute_artifact_hash(artifact) == file_digest
    artifact.write_bytes(b'{"changed":true}')
    # Disk content remains observable, but a loaded encoder may no longer
    # attribute inference to it after drift.
    after = observe_snapshot(source).sha256
    assert after is not None and after != before
    assert await encoder.observe_artifact_sha256() is None
    assert encoder.fallback_mode is True
    assert (await encoder.metadata())["model_version"] == ""
    assert await encoder.observe_artifact_sha256() is None
    encoder.fallback_mode = False
    encoder._loaded_model_source = None
    assert await encoder.observe_artifact_sha256() is None
    assert registry.compute_artifact_hash(tmp_path / "missing") is None


def test_semantic_ranking_partitions_are_disjoint_and_versioned():
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId

    partitions = [
        CanonicalEvaluationCorpus.semantic_ranking_partition(name)
        for name in ("baseline", "calibration", "evaluation")
    ]
    cases = [case for group in partitions for case in group]
    assert all(len(group) == 16 for group in partitions)
    assert len({case.case_id for case in cases}) == 48
    assert len({case.input_text for case in cases}) == 48
    assert len({group[0].dataset_version for group in partitions}) == 3
    for group in partitions:
        assert {item for case in group for item in case.expected_value} == {
            item.value for item in CapabilityId
        }
        assert any(not case.expected_value for case in group)
        assert any(len(case.expected_value) > 1 for case in group)
    with pytest.raises(ValueError, match="Unknown semantic ranking partition"):
        CanonicalEvaluationCorpus.semantic_ranking_partition("unknown")


def test_selective_ranking_calibrates_only_and_counts_composition():
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
        calibrate_selective_ranking, summarize_selective_ranking,
    )

    calibration = (
        _ranking_outcome("correct", ["a"], [("a", 0.9), ("b", 0.2)]),
        _ranking_outcome("wrong", ["b"], [("a", 0.8), ("b", 0.7)]),
        _ranking_outcome("empty", [], [("a", 0.7), ("b", 0.6)]),
    )
    rule, curve = calibrate_selective_ranking(calibration)
    assert rule.minimum_similarity == 0.9
    assert rule.minimum_margin == pytest.approx(0.7)
    assert curve[0].accepted_risk is None
    assert curve[0].accepted_count == 0
    assert curve[-1].accepted_count == 3
    assert curve[-1].incorrect_count == 2
    result = summarize_selective_ranking((
        _ranking_outcome("multi", ["a", "b"], [("a", 1.0), ("b", 0.1)]),
        _ranking_outcome("negative", [], [("a", 1.0), ("b", 0.1)]),
        _ranking_outcome("missing", ["a"], [], status="unavailable"),
        _ranking_outcome("one", ["a"], [("a", 1.0)]),
        _ranking_outcome("low", ["a"], [("a", 0.7), ("b", 0.0)]),
        _ranking_outcome("tie", ["a"], [("a", 1.0), ("b", 1.0)]),
    ), rule)
    assert result.accepted_count == result.incorrect_count == 2
    assert result.abstained_count == 4
    assert result.accepted_risk == 1
    assert result.multi_oracle_admissions == result.multi_shortlist_complete_count == 1
    assert result.empty_oracle_admissions == 1
    assert [case.abstention_reason for case in result.cases] == [
        None, None, "ranking_unavailable", "margin_unavailable",
        "below_similarity", "below_margin",
    ]


def test_selective_ranking_no_safe_calibration_rule_is_not_zero_risk():
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import (
        calibrate_selective_ranking, summarize_selective_ranking,
    )

    outcomes = (
        _ranking_outcome("wrong", [], [("a", 0.9), ("b", 0.1)]),
    )
    rule, curve = calibrate_selective_ranking(outcomes)
    assert rule is None
    assert curve[-1].accepted_risk == 1
    result = summarize_selective_ranking(outcomes, rule)
    assert result.coverage == 0
    assert result.accepted_risk is None
    assert result.cases[0].abstention_reason == "no_calibrated_rule"


def test_selective_ranking_report_admission_is_provisional_and_case_bound():
    from dataclasses import replace
    from datetime import datetime, timezone
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        SemanticRankingEvaluation, evaluation_case_sha256,
    )

    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId

    def report(partition):
        cases = CanonicalEvaluationCorpus.semantic_ranking_partition(partition)
        outcomes = []
        for case in cases:
            outcome = _ranking_outcome(case.case_id, case.expected_value, [
                (identifier, 0.5) for identifier in sorted(item.value for item in CapabilityId)
            ])
            outcome.evaluated_case_sha256 = evaluation_case_sha256(case)
            outcomes.append(outcome)
        now = datetime.now(timezone.utc)
        return SemanticRankingEvaluation(
            dataset_version=cases[0].dataset_version,
            encoder_model_id="test-encoder",
            encoder_model_version="test-version",
            sample_count=len(cases),
            metrics={},
            outcomes=tuple(outcomes),
            evaluation_run_id=partition,
            evaluation_started_at=now,
            evaluation_finished_at=now,
            catalog_sha256="a" * 64,
        )

    calibration = report("calibration")
    runner = BenchmarkRunner()
    identity = dict(artifact_sha256="b" * 64, config_sha256="c" * 64, source_revision="d" * 40)
    frozen = runner.freeze_semantic_calibration(calibration, **identity)
    seal = frozen.sha256()
    evaluation = report("evaluation")

    def replay(report, freeze=frozen, **overrides):
        return runner.evaluate_selective_ranking(
            freeze, report, expected_freeze_sha256=seal, **(identity | overrides),
        )

    result = replay(evaluation)
    assert result.independent_evaluation_admitted is False
    assert result.promotion_eligible is False
    assert result.runtime_authorized is False
    assert result.calibration.sample_count == result.evaluation.sample_count == 16
    assert result.threshold is None
    with pytest.raises(ValueError, match="identity"):
        replay(replace(evaluation, evaluation_run_id=calibration.evaluation_run_id))
    with pytest.raises(ValueError, match="identity"):
        replay(replace(evaluation, encoder_model_id="other"))
    with pytest.raises(ValueError, match="partition"):
        replay(replace(evaluation, dataset_version="sealed"))
    with pytest.raises(ValueError, match="case mismatch"):
        replay(replace(
            evaluation, outcomes=tuple(reversed(evaluation.outcomes)),
        ))
    ranking = evaluation.outcomes[0].prediction.metadata["semantic_candidates"]
    original = ranking["candidates"]
    ranking["candidates"] = [{"capability_id": "foreign", "relevance": 0.9}]
    with pytest.raises(ValueError, match="catalog mismatch"):
        replay(evaluation)
    ranking["candidates"] = original
    evaluation.outcomes[0].evaluated_case_sha256 = "forged"
    with pytest.raises(ValueError, match="case mismatch"):
        replay(evaluation)

    with pytest.raises(ValueError, match="freeze mismatch"):
        replay(report("evaluation"), replace(frozen, source_revision="e" * 40))
    with pytest.raises(ValueError, match="execution identity"):
        replay(report("evaluation"), artifact_sha256="e" * 64)
    with pytest.raises(ValueError, match="execution identity"):
        replay(replace(report("evaluation"), catalog_sha256="e" * 64))
    with pytest.raises(ValueError, match="precede evaluation"):
        replay(replace(
            report("evaluation"),
            evaluation_started_at=calibration.evaluation_started_at,
        ))
    with pytest.raises(ValueError, match="execution identity"):
        replay(report("evaluation"), config_sha256="e" * 64)
    # A mutable original calibration report cannot change the frozen rule.
    calibration.outcomes[0].expected_value.clear()
    assert replay(report("evaluation")).threshold == frozen.threshold


def test_semantic_holdout_structure_rejects_overlap_and_commitment_drift():
    from dataclasses import replace
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
        semantic_grouped_cohort_sha256, validate_semantic_holdout_structure,
    )

    case = CanonicalEvaluationCorpus.semantic_ranking_cases()[0]
    development = [replace(case, evaluation_group_id="dev-family")]
    holdout = [replace(
        case, case_id="heldout-1", input_text="Novel held-out example",
        dataset_version="heldout-v1", evaluation_group_id="holdout-family",
    )]
    commitments = dict(
        expected_development_sha256=semantic_grouped_cohort_sha256(development),
        expected_holdout_sha256=semantic_grouped_cohort_sha256(holdout),
    )
    result = validate_semantic_holdout_structure(development, holdout, **commitments)
    assert result.holdout_group_count == 1
    assert result.independent_evaluation_admitted is False
    assert result.runtime_authorized is False
    for change, match in [
        ({"evaluation_group_id": "dev-family"}, "group overlap"),
        ({"evaluation_group_id": None}, "Invalid grouped"),
        ({"input_text": "  " + case.input_text.upper() + "  "}, "text overlap"),
        ({"case_id": case.case_id.upper()}, "identity or text overlap"),
        ({"dataset_version": case.dataset_version}, "version overlap"),
        ({"input_text": "Changed held-out example"}, "commitment mismatch"),
        ({"expected_value": ["foreign"]}, "Invalid grouped"),
    ]:
        with pytest.raises(ValueError, match=match):
            validate_semantic_holdout_structure(
                development, [replace(holdout[0], **change)], **commitments,
            )


def test_exact_binomial_upper_bound_is_conservative_and_handles_empty():
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import exact_binomial_upper_bound

    assert exact_binomial_upper_bound(0, 0, 0.05) is None
    assert exact_binomial_upper_bound(0, 1, 0.05) == pytest.approx(0.95)
    assert exact_binomial_upper_bound(0, 59, 0.05) < 0.05
    assert exact_binomial_upper_bound(1, 2, 0.05) == pytest.approx(0.95 ** 0.5)
    assert exact_binomial_upper_bound(5, 5, 0.05) == 1
    assert exact_binomial_upper_bound(500, 1000, 0.05) == pytest.approx(0.526482, abs=1e-5)
    for invalid in ((True, 3, 0.05), (4, 3, 0.05), (0, 1001, 0.05), (0, 3, float("nan"))):
        with pytest.raises(ValueError):
            exact_binomial_upper_bound(*invalid)


def _qualification_criteria():
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import SemanticQualificationCriteria

    return SemanticQualificationCriteria(
        minimum_groups=2, family_alpha=0.05,
        maximum_accepted_group_error=0.1, maximum_singleton_coverage_failure=0.2,
        maximum_negative_admission=0.1, maximum_multi_admission=0.1,
        maximum_shortlist_failure=0.1, maximum_multi_shortlist_failure=0.1,
        maximum_per_capability_shortlist_failure=0.1,
    )


def test_semantic_group_statistics_count_worst_case_not_paraphrases():
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        EvaluationCase, SelectiveRankingThreshold,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import compute_semantic_group_endpoints

    def case(identifier, group, expected):
        return EvaluationCase(
            identifier, PredictionTask.CAPABILITY, identifier, "",
            expected_value=expected, evaluation_group_id=group,
        )

    cases = (
        case("a", "shared", ["text.embed"]),
        case("b", "shared", ["text.embed"]),
        case("c", "negative", []),
        case("d", "multi", ["text.embed", "text.generate"]),
        case("e", "missing", ["text.embed"]),
    )
    outcomes = (
        _ranking_outcome("a", ["text.embed"], [("text.embed", 0.9), ("text.generate", 0.2)]),
        _ranking_outcome("b", ["text.embed"], [("text.generate", 0.9), ("text.embed", 0.2)]),
        _ranking_outcome("c", [], [("text.embed", 0.9), ("text.generate", 0.2)]),
        _ranking_outcome("d", ["text.embed", "text.generate"], [("text.embed", 0.9), ("text.generate", 0.2)]),
        _ranking_outcome("e", ["text.embed"], [], status="unavailable"),
    )
    result = compute_semantic_group_endpoints(
        cases, outcomes, SelectiveRankingThreshold(0.5, 0.1), _qualification_criteria(),
    )
    endpoints = {item.name: item for item in result}
    assert endpoints["accepted_group_error"].group_count == 3
    assert endpoints["accepted_group_error"].failure_count == 3
    assert endpoints["singleton_coverage_failure"].group_count == 2
    assert endpoints["singleton_coverage_failure"].failure_count == 1
    assert endpoints["negative_admission"].failure_count == 1
    assert endpoints["multi_admission"].failure_count == 1
    assert endpoints["multi_shortlist_failure"].failure_count == 0
    assert endpoints["shortlist_failure"].failure_count == 1
    assert endpoints["shortlist_capability:text.embed"].group_count == 3
    assert endpoints["shortlist_capability:text.embed"].failure_count == 1
    assert endpoints["shortlist_capability:text.generate"].group_count == 1
    assert all(not item.numerical_target_met for item in result)
    assert sum(item.endpoint_alpha for item in result) == pytest.approx(0.05)
    assert any(item.group_count == 0 and item.conditional_upper_bound is None for item in result)


def test_semantic_qualification_plan_binds_targets_and_stays_diagnostic():
    from dataclasses import replace
    from datetime import datetime, timezone
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        SemanticRankingEvaluation, evaluation_case_sha256,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import semantic_grouped_cohort_sha256

    runner = BenchmarkRunner()
    catalog = sorted(item.value for item in CapabilityId)
    identity = dict(artifact_sha256="b" * 64, config_sha256="c" * 64, source_revision="d" * 40)

    def report(cases, run_id):
        outcomes = []
        for case in cases:
            outcome = _ranking_outcome(case.case_id, case.expected_value, [
                (identifier, 0.5) for identifier in catalog
            ])
            outcome.evaluated_case_sha256 = evaluation_case_sha256(case)
            outcomes.append(outcome)
        now = datetime.now(timezone.utc)
        return SemanticRankingEvaluation(
            dataset_version=cases[0].dataset_version, encoder_model_id="test-encoder",
            encoder_model_version="test-version", sample_count=len(cases),
            metrics={}, outcomes=tuple(outcomes), evaluation_run_id=run_id,
            evaluation_started_at=now, evaluation_finished_at=now, catalog_sha256="a" * 64,
        )

    calibration_cases = CanonicalEvaluationCorpus.semantic_ranking_partition("calibration")
    frozen = runner.freeze_semantic_calibration(report(calibration_cases, "cal"), **identity)
    development = [
        replace(case, evaluation_group_id="development")
        for partition in ("baseline", "calibration", "evaluation")
        for case in CanonicalEvaluationCorpus.semantic_ranking_partition(partition)
    ]
    holdout = [replace(
        calibration_cases[0], case_id="new-test", input_text="Synthetic contract fixture only",
        dataset_version="fixture-holdout-v1", evaluation_group_id="new-group",
    )]
    criteria = _qualification_criteria()
    plan = runner.freeze_semantic_qualification_plan(
        frozen, expected_freeze_sha256=frozen.sha256(),
        development_sha256=semantic_grouped_cohort_sha256(development),
        holdout_sha256=semantic_grouped_cohort_sha256(holdout), criteria=criteria,
    )
    evaluation = report(holdout, "eval")

    def assess(selected_plan=plan, observed=evaluation, **overrides):
        return runner.assess_semantic_qualification(
            selected_plan, frozen, observed, expected_plan_sha256=plan.sha256(),
            development=development, holdout=holdout, **(identity | overrides),
        )

    result = assess()
    assert result.evidence_complete is True
    assert result.shortlist_numerical_targets_met is False
    assert result.selection_numerical_targets_met is False
    assert result.independent_evaluation_admitted is False
    assert result.independent_groups_verified is False
    assert result.runtime_authorized is False
    assert result.promotion_eligible is False
    with pytest.raises(ValueError, match="commitment"):
        assess(replace(plan, criteria=replace(criteria, minimum_groups=1)))
    with pytest.raises(ValueError, match="execution identity"):
        assess(artifact_sha256="e" * 64)
    with pytest.raises(ValueError, match="precede evaluation"):
        assess(observed=replace(
            evaluation, evaluation_started_at=datetime.fromisoformat(frozen.frozen_at),
        ))
    incomplete = development[:-1]
    incomplete_plan = runner.freeze_semantic_qualification_plan(
        frozen, expected_freeze_sha256=frozen.sha256(),
        development_sha256=semantic_grouped_cohort_sha256(incomplete),
        holdout_sha256=semantic_grouped_cohort_sha256(holdout), criteria=criteria,
    )
    with pytest.raises(ValueError, match="known development inventory"):
        runner.assess_semantic_qualification(
            incomplete_plan, frozen, report(holdout, "second-eval"),
            expected_plan_sha256=incomplete_plan.sha256(),
            development=incomplete, holdout=holdout, **identity,
        )
    evaluation.outcomes[0].prediction = None
    assert assess().evidence_complete is False
    assert assess().shortlist_numerical_targets_met is False


def test_semantic_group_numerical_targets_can_be_met_without_authorizing_execution():
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        EvaluationCase, SelectiveRankingThreshold,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.metrics import compute_semantic_group_endpoints

    catalog = sorted(item.value for item in CapabilityId)
    cases, outcomes = [], []
    # Every declared endpoint needs sufficient distinct groups. These are
    # synthetic numerical fixtures, not evidence of independent observations.
    for expected in [[identifier] for identifier in catalog] + [[], catalog[:2]]:
        for _ in range(60):
            identifier = f"synthetic-{len(cases)}"
            cases.append(EvaluationCase(
                identifier, PredictionTask.CAPABILITY, identifier, "",
                expected_value=expected, evaluation_group_id=identifier,
            ))
            scores = [
                (candidate, 0.9 if len(expected) == 1 and candidate in expected
                 else 0.6 if candidate in expected else 0.1)
                for candidate in catalog
            ]
            scores.sort(key=lambda item: (-item[1], item[0]))
            outcomes.append(_ranking_outcome(identifier, expected, scores))
    endpoints = compute_semantic_group_endpoints(
        tuple(cases), tuple(outcomes), SelectiveRankingThreshold(0.8, 0.1),
        _qualification_criteria(),
    )
    assert all(item.group_count >= 60 for item in endpoints)
    assert all(item.failure_count == 0 for item in endpoints)
    assert all(item.numerical_target_met for item in endpoints)


@pytest.mark.asyncio
async def test_semantic_custody_resolves_only_owner_bound_artifacts_and_redacts_cases():
    import hashlib
    import json
    from dataclasses import asdict, replace
    from datetime import datetime, timezone
    from uuid import uuid4
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        SemanticCorpusArtifactRef, SemanticQualificationPlan,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import semantic_grouped_cohort_sha256
    from ai_karen_engine.core.intelligence.ml.evaluation.semantic_custody import inspect_semantic_corpus_custody
    from ai_karen_engine.platform.security.principal import AuthenticatedPrincipal
    from ai_karen_engine.services.database.repositories.artifact_store import VerifiedArtifactText
    from ai_karen_engine.services.database.repositories.base import RepositoryResult

    tenant, owner, evaluator_id = (str(uuid4()) for _ in range(3))
    custodian = AuthenticatedPrincipal(owner, tenant, session_id="custodian-session")
    evaluator = AuthenticatedPrincipal(evaluator_id, tenant, session_id="evaluator-session")
    development = [
        replace(case, evaluation_group_id="development")
        for partition in ("baseline", "calibration", "evaluation")
        for case in CanonicalEvaluationCorpus.semantic_ranking_partition(partition)
    ]
    holdout = [replace(
        development[0], case_id="synthetic-holdout", input_text="PRIVATE SYNTHETIC FIXTURE",
        dataset_version="test-holdout-v1", evaluation_group_id="holdout",
    )]
    plan = SemanticQualificationPlan(
        calibration_freeze_sha256="a" * 64,
        development_sha256=semantic_grouped_cohort_sha256(development),
        holdout_sha256=semantic_grouped_cohort_sha256(holdout),
        criteria=_qualification_criteria(),
        frozen_at=datetime.now(timezone.utc).isoformat(),
    )

    def artifact(cases, partition):
        text = json.dumps({
            "schema_version": "semantic_corpus_shard_v1", "partition": partition,
            "cases": [asdict(case) for case in cases],
        })
        ref = SemanticCorpusArtifactRef(str(uuid4()), hashlib.sha256(text.encode()).hexdigest())
        return ref, VerifiedArtifactText(
            artifact_id=ref.artifact_id, tenant_id=tenant, user_id=owner,
            filename="corpus.txt", mime_type="text/plain", sha256=ref.sha256, text=text,
        )

    dev_ref, dev = artifact(development, "development")
    hold_ref, held = artifact(holdout, "holdout")

    class Store:
        rows = {dev_ref.artifact_id: dev, hold_ref.artifact_id: held}
        calls = []
        mutate = False

        async def read_owner_active_text_bounded(self, artifact_id, tenant_id, user_id, **kwargs):
            assert (tenant_id, user_id) == (tenant, owner)
            assert kwargs["max_bytes"] == 65536
            self.calls.append(artifact_id)
            if self.mutate:
                evaluator.session_id = "changed"
            row = self.rows.get(artifact_id)
            assert row is None or kwargs["expected_sha256"] == row.sha256
            return RepositoryResult(success=row is not None, data=row)

    store = Store()
    async def inspect(**overrides):
        return await inspect_semantic_corpus_custody(**({
            "store": store, "custodian": custodian, "evaluator": evaluator,
            "plan": plan, "expected_plan_sha256": plan.sha256(),
            "development_artifacts": (dev_ref,), "holdout_artifacts": (hold_ref,),
        } | overrides))

    observation = await inspect()
    assert observation.corpus_integrity.development_case_count == 48
    assert observation.corpus_integrity.holdout_case_count == 1
    assert observation.independent_evaluation_admitted is False
    assert observation.author_verified is False
    assert observation.pre_exposure_verified is False
    assert observation.runtime_authorized is False
    assert "PRIVATE SYNTHETIC FIXTURE" not in repr(observation)
    assert store.calls == [dev_ref.artifact_id, hold_ref.artifact_id]
    with pytest.raises(PermissionError):
        await inspect(evaluator=custodian)
    with pytest.raises(PermissionError):
        await inspect(evaluator=AuthenticatedPrincipal(evaluator_id, str(uuid4()), session_id="foreign"))
    with pytest.raises(ValueError, match="replay or overlap"):
        await inspect(holdout_artifacts=(dev_ref,))
    with pytest.raises(ValueError, match="plan commitment"):
        await inspect(expected_plan_sha256="b" * 64)
    store.rows[hold_ref.artifact_id] = replace(held, text=held.text + " ")
    with pytest.raises(ValueError, match="digest mismatch"):
        await inspect()
    store.rows[hold_ref.artifact_id] = replace(held, user_id=evaluator_id)
    with pytest.raises(ValueError, match="unavailable"):
        await inspect()
    del store.rows[hold_ref.artifact_id]
    with pytest.raises(ValueError, match="unavailable"):
        await inspect()
    store.rows[hold_ref.artifact_id] = held
    store.mutate = True
    with pytest.raises(PermissionError, match="authority changed"):
        await inspect()


def test_semantic_custody_shards_reject_duplicate_keys_and_wrong_partition():
    from ai_karen_engine.core.intelligence.ml.evaluation.semantic_custody import _parse_shard

    for body in (
        '{"schema_version":"semantic_corpus_shard_v1","partition":"holdout","partition":"development","cases":[]}',
        '{"schema_version":"semantic_corpus_shard_v1","partition":"holdout","cases":[NaN]}',
        '{"schema_version":"semantic_corpus_shard_v1","partition":"development","cases":[{}]}',
    ):
        with pytest.raises(ValueError, match="Invalid semantic corpus shard"):
            _parse_shard(body, "holdout")


@pytest.mark.asyncio
async def test_semantic_custody_proposal_binds_live_sources_and_denies_retargeting():
    import hashlib
    import json
    from dataclasses import asdict, replace
    from datetime import datetime, timezone
    from uuid import uuid4
    from ai_karen_engine.core.ai_runtime.capability_types import CapabilityId
    from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
        SemanticCorpusArtifactRef, SemanticRankingEvaluation, evaluation_case_sha256,
    )
    from ai_karen_engine.core.intelligence.ml.evaluation.corpus import semantic_grouped_cohort_sha256
    from ai_karen_engine.core.intelligence.ml.evaluation.semantic_custody import register_semantic_custody_proposal
    from ai_karen_engine.core.runtime.outcome.store import InMemoryOutcomeStore, OutcomeStoreError, PostgresOutcomeStore
    from ai_karen_engine.platform.security.principal import AuthenticatedPrincipal
    from ai_karen_engine.services.database.repositories.artifact_store import VerifiedArtifactText
    from ai_karen_engine.services.database.repositories.base import RepositoryResult

    tenant, owner, evaluator_id = (str(uuid4()) for _ in range(3))
    custodian = AuthenticatedPrincipal(owner, tenant, session_id="custodian")
    evaluator = AuthenticatedPrincipal(evaluator_id, tenant, session_id="evaluator")
    development = [
        replace(case, evaluation_group_id="development")
        for partition in ("baseline", "calibration", "evaluation")
        for case in CanonicalEvaluationCorpus.semantic_ranking_partition(partition)
    ]
    holdout = [replace(
        development[0], case_id="proposal-holdout", input_text="PRIVATE PROPOSAL FIXTURE",
        dataset_version="proposal-holdout-v1", evaluation_group_id="holdout",
    )]
    calibration = CanonicalEvaluationCorpus.semantic_ranking_partition("calibration")
    outcomes = []
    for case in calibration:
        outcome = _ranking_outcome(case.case_id, case.expected_value, [
            (identifier, 0.5) for identifier in sorted(item.value for item in CapabilityId)
        ])
        outcome.evaluated_case_sha256 = evaluation_case_sha256(case)
        outcomes.append(outcome)
    now = datetime.now(timezone.utc)
    runner = BenchmarkRunner()
    frozen = runner.freeze_semantic_calibration(SemanticRankingEvaluation(
        dataset_version=calibration[0].dataset_version,
        encoder_model_id="test-encoder", encoder_model_version="test-version",
        sample_count=len(calibration), metrics={}, outcomes=tuple(outcomes),
        evaluation_run_id="calibration", evaluation_started_at=now,
        evaluation_finished_at=now, catalog_sha256="a" * 64,
    ), artifact_sha256="b" * 64, config_sha256="c" * 64, source_revision="d" * 40)
    plan = runner.freeze_semantic_qualification_plan(
        frozen, expected_freeze_sha256=frozen.sha256(),
        development_sha256=semantic_grouped_cohort_sha256(development),
        holdout_sha256=semantic_grouped_cohort_sha256(holdout),
        criteria=_qualification_criteria(),
    )
    rows = {}
    def artifact(cases, partition):
        body = json.dumps({
            "schema_version": "semantic_corpus_shard_v1", "partition": partition,
            "cases": [asdict(case) for case in cases],
        })
        ref = SemanticCorpusArtifactRef(str(uuid4()), hashlib.sha256(body.encode()).hexdigest())
        rows[ref.artifact_id] = VerifiedArtifactText(
            artifact_id=ref.artifact_id, tenant_id=tenant, user_id=owner,
            filename="corpus.txt", mime_type="text/plain", sha256=ref.sha256, text=body,
        )
        return ref

    dev_ref, hold_ref = artifact(development, "development"), artifact(holdout, "holdout")

    class ArtifactReader:
        async def read_owner_active_text_bounded(self, artifact_id, tenant_id, user_id, **kwargs):
            assert (tenant_id, user_id) == (tenant, owner)
            row = rows.get(artifact_id)
            return RepositoryResult(success=row is not None, data=row)

    ledger = InMemoryOutcomeStore()
    async def register(selected_plan=plan, **overrides):
        return await register_semantic_custody_proposal(**({
            "store": ArtifactReader(), "custodian": custodian, "evaluator": evaluator,
            "plan": selected_plan, "frozen": frozen,
            "expected_plan_sha256": selected_plan.sha256(),
            "development_artifacts": (dev_ref,), "holdout_artifacts": (hold_ref,),
            "outcome_store": ledger,
        } | overrides))

    proposal = await register()
    assert not proposal.reviewer_confirmed
    assert not proposal.independent_evaluation_admitted
    assert not proposal.runtime_authorized
    assert not proposal.promotion_eligible
    records = ledger.list_scoped_outcomes_by_ids(
        tenant, user_id=owner, outcome_ids=[proposal.outcome_id], source="intelligence.ml",
    )
    assert len(records) == 1
    PostgresOutcomeStore._validated_identity(records[0])
    assert "PRIVATE PROPOSAL FIXTURE" not in repr(records)
    assert records[0]["metadata"]["source_snapshot_sha256"] == proposal.source_snapshot_sha256
    assert not ledger.list_scoped_outcomes_by_ids(
        tenant, user_id=evaluator_id, outcome_ids=[proposal.outcome_id], source="intelligence.ml",
    )
    with pytest.raises(OutcomeStoreError):
        await register()
    # New criteria cannot mint a second proposal for the exact same holdout.
    changed = replace(plan, criteria=replace(plan.criteria, minimum_groups=3))
    with pytest.raises(OutcomeStoreError):
        await register(changed)
    with pytest.raises(ValueError, match="commitment"):
        await register(frozen=replace(frozen, source_revision="e" * 40))
    for mutation in (
        {"reviewer_confirmed": True},
        {"runtime_authorized": True},
        {"evaluator_user_id": owner},
    ):
        with pytest.raises(OutcomeStoreError):
            PostgresOutcomeStore._validated_identity({
                **records[0], "metadata": {**records[0]["metadata"], **mutation},
            })
    with pytest.raises(OutcomeStoreError):
        PostgresOutcomeStore._validated_identity({**records[0], "outcome_id": "foreign"})

    class LostWriteStore(InMemoryOutcomeStore):
        async def save_unique_outcome_async(self, payload):
            pass

    with pytest.raises(OutcomeStoreError, match="read-back"):
        await register(outcome_store=LostWriteStore())
    from ai_karen_engine.auth.rbac_middleware import Permission
    from ai_karen_engine.core.intelligence.ml.evaluation.semantic_custody import GovernedSemanticCustodyReview

    reviewer = AuthenticatedPrincipal(
        str(uuid4()), tenant, session_id="reviewer",
        permissions=[Permission.BENCHMARK_ORACLE_REVIEW.value],
    )
    service = GovernedSemanticCustodyReview(artifact_store=ArtifactReader(), outcome_store=ledger)
    kwargs = dict(
        custodian=custodian, evaluator=evaluator, reviewer=reviewer, plan=plan,
        frozen=frozen, expected_plan_sha256=plan.sha256(),
        development_artifacts=(dev_ref,), holdout_artifacts=(hold_ref,),
    )
    assert await service.inspect_review(**kwargs) is None
    with pytest.raises(PermissionError):
        await service.confirm_review(**(kwargs | {"reviewer": evaluator}))
    with pytest.raises(PermissionError):
        await service.confirm_review(**(kwargs | {"reviewer": AuthenticatedPrincipal(
            str(uuid4()), tenant, session_id="no-permission",
        )}))
    observation = await service.confirm_review(**kwargs)
    assert observation.exact_proposal_acknowledged
    assert not observation.independent_evaluation_admitted
    assert not observation.runtime_authorized
    assert await service.inspect_review(**kwargs) == observation
    with pytest.raises(OutcomeStoreError, match="already confirmed"):
        await service.confirm_review(**kwargs)
    withdraw = dict(
        custodian=custodian, evaluator=evaluator, reviewer=reviewer,
        holdout_sha256=plan.holdout_sha256, expected_plan_sha256=plan.sha256(),
    )
    other = AuthenticatedPrincipal(
        str(uuid4()), tenant, session_id="other-reviewer",
        permissions=[Permission.BENCHMARK_ORACLE_REVIEW.value],
    )
    with pytest.raises(PermissionError, match="original"):
        await service.withdraw_review(**(withdraw | {"reviewer": other}))
    del rows[hold_ref.artifact_id]
    with pytest.raises(ValueError, match="unavailable"):
        await service.inspect_review(**kwargs)
    # Restrictive withdrawal must not depend on a still-readable corpus.
    withdrawal_id = await service.withdraw_review(**withdraw)
    assert withdrawal_id
    assert await service.inspect_review(**kwargs) is None
    with pytest.raises(OutcomeStoreError, match="already withdrawn"):
        await service.withdraw_review(**withdraw)
    with pytest.raises(ValueError, match="unavailable"):
        await register(outcome_store=InMemoryOutcomeStore())
