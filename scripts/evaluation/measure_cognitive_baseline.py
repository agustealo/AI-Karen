"""KCOG-EVAL-01 measurement-only cognitive baseline CLI.

Runs the canonical evaluation inventory through the ACTUAL canonical
predictors and the real IntelligenceRuntime interpretation path, writing
one machine-readable MEASUREMENT_ONLY report per level.

This tool never evaluates promotion eligibility, never persists candidate
evidence and never constructs trusted receipts. Real pretrained-encoder
baselines (B1) require verified local model artifacts; when the
environment lacks them the predictors' own fallback paths are measured
and the encoder-dependent results are reported as observed degraded
behavior, never as semantic-encoder measurements.

Usage:
    python scripts/evaluation/measure_cognitive_baseline.py \
        --output-dir /tmp/kcog-eval-baseline \
        [--source-sha <sha>] [--tasks intent,domain,...] [--skip-integrated]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from ai_karen_engine.core.intelligence.intelligence_runtime import IntelligenceRuntime
from ai_karen_engine.core.intelligence.ml.contracts import PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.measurement import (
    MeasurementError,
    measure_integrated_interpretation,
    measure_predictor_baseline,
    report_to_dict,
    select_versioned_cases,
)
from dataclasses import replace
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus,
)

DEFAULT_TASKS = (
    PredictionTask.INTENT,
    PredictionTask.DOMAIN,
    PredictionTask.COMPLEXITY,
    PredictionTask.AMBIGUITY,
    PredictionTask.MEMORY_RELEVANCE,
    PredictionTask.CAPABILITY,
)

PREDICTOR_TASKS = {
    PredictionTask.INTENT: "intent",
    PredictionTask.DOMAIN: "domain",
    PredictionTask.COMPLEXITY: "complexity",
    PredictionTask.AMBIGUITY: "ambiguity",
    PredictionTask.MEMORY_RELEVANCE: "memory_relevance",
    PredictionTask.CAPABILITY: "capability",
}


def resolve_source_sha(explicit: str | None) -> str:
    if explicit:
        return explicit
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True,
        ).strip()
    except Exception:
        return "unavailable"


def _write_report(directory: Path, report) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    payload = report_to_dict(report)
    path = directory / f"{report.measurement_level}_{report.task}_{report.run_id[:12]}.json"
    path.write_text(json.dumps(payload, indent=2, allow_nan=False))
    return path


async def run_baselines(
    output_dir: Path, source_sha: str, tasks,
    dataset_version: str = CanonicalEvaluationCorpus.DATASET_VERSION,
) -> list:
    runtime = IntelligenceRuntime()
    await runtime.initialize()
    written = []
    skipped_tasks: list[dict[str, str]] = []
    limitations = (
        "MEASUREMENT_ONLY: no promotion evaluation, no candidate evidence "
        "persistence, no runtime authorization claims",
        "encoder-dependent measurements reflect this environment's actual "
        "artifact availability; B1 semantic baselines require verified "
        "local pretrained artifacts and are NOT_RUN where unavailable",
    )
    for task in tasks:
        predictor = runtime._ml_runtime.get_predictor(task)
        if predictor is None:
            # C-03: a registered-predictor gap is a skip, not a crash.
            skipped_tasks.append({
                "task": task.value, "reason": "predictor_not_registered",
            })
            print(f"[skip] no canonical predictor registered for {task.value}")
            continue
        cases = select_versioned_cases(
            dataset_version=dataset_version, task=task,
        )
        measurable = [
            case for case in cases
            if not case.features.get("context_messages")
            and (
                isinstance(case.expected_value, list)
                if task is PredictionTask.CAPABILITY
                else bool(case.expected_label)
            )
        ]
        if not measurable:
            # C-03: an absent task inventory in the selected family is a
            # skip, not a crash — the run continues with the other tasks.
            skipped_tasks.append({
                "task": task.value,
                "reason": "no_task_compatible_inventory_in_selected_version",
                "selected_version_cases": str(len(cases)),
            })
            print(f"[skip] no task-compatible inventory for {task.value} in {dataset_version}")
            continue
        try:
            report = await measure_predictor_baseline(
                predictor,
                task=task,
                dataset_version=dataset_version,
                source_commit_sha=source_sha,
                environment={
                    "python": sys.version.split()[0],
                    "predictor_class": type(predictor).__name__,
                },
                limitations=limitations,
            )
        except MeasurementError as exc:
            skipped_tasks.append({
                "task": task.value, "reason": f"measurement_error: {exc}",
            })
            print(f"[skip] {task.value}: {exc}")
            continue
        path = _write_report(output_dir, report)
        counts = report.counts
        print(
            f"[done] {report.task}: overall_accuracy="
            f"{report.metrics.overall_accuracy:.3f} "
            f"accepted_accuracy={report.metrics.accepted_accuracy:.3f} "
            f"coverage={counts.coverage:.3f} "
            f"errors={counts.error_count} fallbacks={counts.fallback_count} "
            f"-> {path.name}"
        )
        written.append(report)
    if skipped_tasks:
        skip_path = output_dir / "skipped_tasks.json"
        output_dir.mkdir(parents=True, exist_ok=True)
        skip_path.write_text(json.dumps(
            {"skipped": skipped_tasks, "source_commit_sha": source_sha},
            indent=2,
        ))
        print(f"[skips] {len(skipped_tasks)} task(s) recorded -> {skip_path.name}")
    return written


async def run_integrated_baseline(
    output_dir: Path, source_sha: str, tasks,
    dataset_version: str = CanonicalEvaluationCorpus.DATASET_VERSION,
) -> None:
    if dataset_version == CanonicalEvaluationCorpus.CONTEXTUAL_DATASET_VERSION:
        # The versioned family carries structured interpretation
        # expectations; it is measured directly at the integrated level.
        cases = select_versioned_cases(dataset_version=dataset_version)
    else:
        # KCOG-EVAL-01 C-01: the integrated level compares interpretation
        # fields. Only intent-task cases carry a task-compatible intent
        # oracle — domain, complexity, ambiguity, memory-relevance and
        # capability labels describe different vocabularies and were
        # previously mis-scored as intent predictions (the withdrawn 1.8%
        # figure). Non-intent tasks remain predictor-level measurements.
        corpus = CanonicalEvaluationCorpus()
        cases = select_versioned_cases(
            dataset_version=dataset_version,
            task=PredictionTask.INTENT, corpus=corpus,
        )
        # Only intent-task cases with a canonical-vocabulary label carry a
        # task-compatible intent oracle. The label is projected into the
        # structured expectation for the interpretation harness; other
        # tasks' labels describe different vocabularies and were
        # previously mis-scored as intent predictions (the withdrawn 1.8%
        # figure). Non-intent tasks remain predictor-level measurements.
        cases = [
            replace(case,
                    case_id=f"integrated-{case.case_id}",
                    expected_value={"intent_label": case.expected_label},
                    features={})
            for case in cases
            if case.expected_label and case.task is PredictionTask.INTENT
        ]
        if not cases:
            skip_path = output_dir / "skipped_tasks.json"
            output_dir.mkdir(parents=True, exist_ok=True)
            skip_path.write_text(json.dumps({
                "skipped": [{
                    "task": "integrated_interpretation",
                    "reason": "no_task_compatible_intent_oracle_in_selected_version",
                }],
                "source_commit_sha": source_sha,
            }, indent=2))
            print("[skip] integrated interpretation: no intent-compatible oracles")
            return
    runtime = IntelligenceRuntime()
    await runtime.initialize()
    report = await measure_integrated_interpretation(
        runtime,
        cases,
        source_commit_sha=source_sha,
        environment={"python": sys.version.split()[0]},
        limitations=(
            "integrated interpretation measurement; contextual cases "
            "require the authorized-context contract and report "
            "context_supported=false on revisions without it",
        ),
    )
    path = _write_report(output_dir, report)
    print(
        f"[done] integrated_interpretation: overall_accuracy="
        f"{report.metrics.overall_accuracy:.3f} "
        f"coverage={report.counts.coverage:.3f} "
        f"errors={report.counts.error_count} -> {path.name}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--source-sha", default=None)
    parser.add_argument(
        "--tasks", default=",".join(task.value for task in DEFAULT_TASKS),
    )
    parser.add_argument(
        "--dataset-version",
        default=CanonicalEvaluationCorpus.DATASET_VERSION,
        choices=[
            CanonicalEvaluationCorpus.DATASET_VERSION,
            CanonicalEvaluationCorpus.CONTEXTUAL_DATASET_VERSION,
        ],
    )
    parser.add_argument("--skip-integrated", action="store_true")
    args = parser.parse_args()

    source_sha = resolve_source_sha(args.source_sha)
    tasks = tuple(
        PredictionTask(value.strip()) for value in args.tasks.split(",")
        if value.strip()
    )
    output_dir = Path(args.output_dir)
    started = datetime.now(timezone.utc).isoformat()
    asyncio.run(run_baselines(
        output_dir, source_sha, tasks, dataset_version=args.dataset_version,
    ))
    if not args.skip_integrated:
        asyncio.run(run_integrated_baseline(
            output_dir, source_sha, tasks, dataset_version=args.dataset_version,
        ))
    print(f"[summary] MEASUREMENT_ONLY run from {started}, source {source_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
