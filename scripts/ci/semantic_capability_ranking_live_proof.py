"""Offline diagnostic of actual core semantic ranking, not a promotion gate.

Run from the repository root with PYTHONPATH=src and the approved local
encoder already installed. No model download, mock, or fallback can satisfy
the coverage requirement. Accuracy is reported, not calibrated or promoted.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from dataclasses import asdict
from typing import Any


def encoder_preflight(
    health: dict[str, Any], metadata: dict[str, Any],
    model_id: str, model_version: str,
) -> str | None:
    """Return a bounded failure code, never treat fallback as inference."""
    if (
        health.get("status") != "ready"
        or health.get("model_loaded") is not True
        or health.get("fallback_mode") is not False
        or metadata.get("fallback_used") is not False
    ):
        return "local_encoder_not_ready"
    if (
        metadata.get("model_id") != model_id
        or metadata.get("model_version") != model_version
    ):
        return "encoder_identity_mismatch"
    return None


async def run(
    model_id: str, model_version: str, artifact_sha256: str,
    *, partition: str = "baseline", sentence_encoder: bool = False,
) -> int:
    # This standalone process must not fetch a missing model from the network.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

    from ai_karen_engine.core.ai_runtime import register_default_capabilities
    from ai_karen_engine.core.intelligence.intelligence_runtime import IntelligenceRuntime
    from ai_karen_engine.core.intelligence.ml.evaluation.runner import BenchmarkRunner
    from ai_karen_engine.core.intelligence.ml.encoders.distilbert import DistilBertSemanticEncoder

    register_default_capabilities()
    intelligence = IntelligenceRuntime()
    if sentence_encoder:
        from ai_karen_engine.core.intelligence.ml.distilbert_config import DistilBertConfig

        # Explicit offline diagnostic override, never a runtime promotion.
        await intelligence._ml_runtime.initialize(DistilBertConfig(
            model_name=model_id, pooling_strategy="masked_mean",
            max_length=256, embedding_dimension=384, enable_fallback=False,
        ))
    await intelligence.initialize()
    encoder = intelligence._ml_runtime.get_encoder("default")
    failure = "local_encoder_not_registered"
    if isinstance(encoder, DistilBertSemanticEncoder):
        failure = encoder_preflight(
            await encoder.health(), await encoder.metadata(), model_id, model_version,
        )
    observed_digest = None
    if failure is None:
        try:
            observed_digest = await encoder.observe_artifact_sha256()
        except OSError:
            failure = "artifact_unreadable"
        else:
            if observed_digest != artifact_sha256:
                failure = "artifact_digest_mismatch"
    if failure is not None:
        print(json.dumps({
            "status": "incomplete_evidence",
            "reason": failure,
            "expected_encoder_model_id": model_id,
            "expected_encoder_model_version": model_version,
            "sample_count": 0,
            "expected_artifact_sha256": artifact_sha256,
            "observed_artifact_sha256": observed_digest,
            "runtime_authorized": False,
            "promotion_eligible": False,
            "revision_immutable": False,
        }, sort_keys=True))
        return 1

    baseline = await intelligence.analyze("Give me the gist of this report.")
    ordinary = baseline.semantic_features.get("capability_candidates", {})
    demand_gate_ok = (
        ordinary.get("status") == "not_requested"
        and ordinary.get("candidates") == []
    )
    runner = BenchmarkRunner()
    # Repeat calibration in the same offline process before the exposed
    # evaluation partition. Never fit a threshold against evaluation cases.
    calibration = None
    if partition == "evaluation":
        calibration = await runner.run_semantic_ranking(
            intelligence, encoder_model_id=model_id,
            encoder_model_version=model_version, partition="calibration",
        )
    result = await runner.run_semantic_ranking(
        intelligence,
        encoder_model_id=model_id,
        encoder_model_version=model_version,
        partition=partition,
    )
    coverage = result.metrics["ranking_coverage"]
    selective = runner.evaluate_selective_ranking(calibration, result) if calibration is not None else None
    calibration_complete = calibration is None or (
        calibration.sample_count > 0
        and calibration.metrics["ranking_coverage"].sample_count == calibration.sample_count
        and calibration.metrics["ranking_coverage"].value == 1.0
    )
    final_failure = encoder_preflight(
        await encoder.health(), await encoder.metadata(), model_id, model_version,
    )
    same_encoder = intelligence._ml_runtime.get_encoder("default") is encoder
    final_digest = None
    if same_encoder and final_failure is None:
        try:
            final_digest = await encoder.observe_artifact_sha256()
        except OSError:
            final_failure = "artifact_unreadable"
    artifact_matches = final_digest == observed_digest == artifact_sha256
    complete = (
        result.sample_count > 0
        and coverage.sample_count == result.sample_count
        and coverage.value == 1.0
        and demand_gate_ok
        and calibration_complete
        and final_failure is None
        and same_encoder
        and artifact_matches
    )
    report = {
        "status": "observed_diagnostic" if complete else "incomplete_evidence",
        "dataset_version": result.dataset_version,
        "partition": partition,
        "pooling_strategy": encoder.config.pooling_strategy,
        "max_length": encoder.config.max_length,
        "run_id": result.evaluation_run_id,
        "started_at": result.evaluation_started_at.isoformat(),
        "finished_at": result.evaluation_finished_at.isoformat(),
        "expected_encoder_model_id": result.encoder_model_id,
        "expected_encoder_model_version": result.encoder_model_version,
        "sample_count": result.sample_count,
        "selective_evaluation": asdict(selective) if selective is not None else None,
        "selective_calibration_complete": calibration_complete,
        "ordinary_ranking_not_requested": demand_gate_ok,
        "encoder_ready_at_completion": final_failure is None,
        "same_encoder_instance": same_encoder,
        "expected_artifact_sha256": artifact_sha256,
        "observed_artifact_sha256_start": observed_digest,
        "observed_artifact_sha256_end": final_digest,
        "artifact_observation_matches": artifact_matches,
        "encoder_completion_failure": final_failure,
        "runtime_authorized": result.runtime_authorized,
        "promotion_eligible": result.promotion_eligible,
        "revision_immutable": result.revision_immutable,
        "metrics": {
            name: {"value": metric.value, "sample_count": metric.sample_count}
            for name, metric in result.metrics.items()
        },
        "cases": [
            {
                "case_id": outcome.case_id,
                "case_sha256": outcome.evaluated_case_sha256,
                "error": outcome.error,
                "latency_ms": outcome.latency_ms,
                "ranking": (
                    outcome.prediction.metadata["semantic_candidates"]
                    if outcome.prediction is not None else None
                ),
            }
            for outcome in result.outcomes
        ],
    }
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if complete else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder-model-id", required=True)
    parser.add_argument("--encoder-model-version", required=True)
    parser.add_argument("--artifact-sha256", required=True, help="Expected registry-format digest of approved local artifact")
    parser.add_argument("--partition", choices=("baseline", "calibration", "evaluation"), default="baseline")
    parser.add_argument("--sentence-encoder", action="store_true", help="Use diagnostic-only sentence-encoder pooling configuration")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{64}", args.artifact_sha256):
        parser.error("--artifact-sha256 must be a lowercase SHA-256 digest")
    return asyncio.run(run(
        args.encoder_model_id, args.encoder_model_version, args.artifact_sha256,
        partition=args.partition, sentence_encoder=args.sentence_encoder,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
