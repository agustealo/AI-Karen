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


async def run(model_id: str, model_version: str) -> int:
    # This standalone process must not fetch a missing model from the network.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

    from ai_karen_engine.core.ai_runtime import register_default_capabilities
    from ai_karen_engine.core.intelligence.intelligence_runtime import IntelligenceRuntime
    from ai_karen_engine.core.intelligence.ml.evaluation.runner import BenchmarkRunner

    register_default_capabilities()
    intelligence = IntelligenceRuntime()
    await intelligence.initialize()
    baseline = await intelligence.analyze("Give me the gist of this report.")
    ordinary = baseline.semantic_features.get("capability_candidates", {})
    demand_gate_ok = (
        ordinary.get("status") == "not_requested"
        and ordinary.get("candidates") == []
    )
    result = await BenchmarkRunner().run_semantic_ranking(
        intelligence,
        encoder_model_id=model_id,
        encoder_model_version=model_version,
    )
    coverage = result.metrics["ranking_coverage"]
    complete = (
        result.sample_count > 0
        and coverage.sample_count == result.sample_count
        and coverage.value == 1.0
        and demand_gate_ok
    )
    report = {
        "status": "observed_diagnostic" if complete else "incomplete_evidence",
        "dataset_version": result.dataset_version,
        "run_id": result.evaluation_run_id,
        "started_at": result.evaluation_started_at.isoformat(),
        "finished_at": result.evaluation_finished_at.isoformat(),
        "expected_encoder_model_id": result.encoder_model_id,
        "expected_encoder_model_version": result.encoder_model_version,
        "sample_count": result.sample_count,
        "ordinary_ranking_not_requested": demand_gate_ok,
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
    args = parser.parse_args()
    return asyncio.run(run(args.encoder_model_id, args.encoder_model_version))


if __name__ == "__main__":
    raise SystemExit(main())
