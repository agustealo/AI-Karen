"""Compare complete, checksum-matched native transfer diagnostic archives.

Offline evidence projection only: no inference, runtime admission or promotion.
Run from the repository root with python -m scripts.ci.compare_native_transfer_evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
from typing import Any
from zipfile import BadZipFile, ZipFile

from scripts.ci.reviewed_formalization import (
    formalization_comparison_inventory_sha256,
    reviewed_native_transfer_case_ids,
    summarize_native_transfer_evidence,
)

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_JSON_BYTES = 256 * 1024
MATCHED_FIELDS = (
    "experiment_mode", "workload_sha256", "reviewed_inventory_sha256",
    "semantic_inventory_sha256", "semantic_case_order", "image_pin", "image_id",
    "parallel_order", "schema_order", "structured_fixture_version",
    "deadline_seconds", "max_output_tokens",
    "typed_formalization_prompt_version", "compact_formalization_prompt_version",
)


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def _digest(value: Any, length: int = 64) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("nonfinite_json")


def read_transfer_archive(path: Path, expected_sha256: str) -> dict[str, Any]:
    _require(_digest(expected_sha256), "archive_digest_required")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE_BYTES + 1)
    _require(len(raw) <= MAX_ARCHIVE_BYTES, "archive_size_limit")
    _require(hashlib.sha256(raw).hexdigest() == expected_sha256, "archive_digest_mismatch")
    with ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        names = {item.filename for item in files}
        _require(len(files) == len(names) <= 128, "archive_member_identity_invalid")
        _require(all(item.file_size <= MAX_JSON_BYTES for item in files), "archive_member_size_limit")

        def read(name):
            info = archive.getinfo(name)
            with archive.open(info) as stream:
                value = stream.read(MAX_JSON_BYTES + 1)
            _require(len(value) <= MAX_JSON_BYTES, "archive_member_size_limit")
            record = json.loads(value, object_pairs_hook=_unique_object,
                                parse_constant=_reject_constant)
            _require(type(record) is dict, "archive_record_invalid")
            return record

        modes = ("semantic-transfer-typed", "semantic-transfer-compact")
        roots = [mode for mode in modes if f"{mode}/experiment.json" in names]
        _require(len(roots) == 1, "archive_mode_invalid")
        root = roots[0]
        exp = read(f"{root}/experiment.json")
        ids = list(reviewed_native_transfer_case_ids())
        version_key = ("typed_formalization_prompt_version" if root == modes[0]
                       else "compact_formalization_prompt_version")
        schema = "formalization-typed" if root == modes[0] else "formalization-compact"
        _require(
            exp.get("scope") == "same_host_native_scheduling_diagnostic_not_runtime_acceptance"
            and exp.get("experiment_mode") == root
            and exp.get("executed_model_revision_proven") is False
            and exp.get("semantic_case_order") == ids
            and exp.get("reviewed_inventory_sha256") == formalization_comparison_inventory_sha256()
            and all(_digest(exp.get(key)) for key in ("semantic_inventory_sha256", "workload_sha256"))
            and _digest(exp.get("checkout_sha"), 40)
            and type(exp.get("deadline_seconds")) is int and exp["deadline_seconds"] == 30
            and type(exp.get("max_output_tokens")) is int and exp["max_output_tokens"] == 512
            and exp.get("parallel_order") == [2] * len(ids)
            and exp.get("schema_order") == [schema] * len(ids)
            and all(type(exp.get(key)) is str and 0 < len(exp[key]) <= 512
                    for key in ("model", "structured_fixture_version", version_key))
            and type(exp.get("image_id")) is str
            and exp["image_id"].startswith("sha256:") and _digest(exp["image_id"][7:])
            and exp.get("image_pin") == "ollama/ollama@" + exp["image_id"],
            "experiment_contract_invalid",
        )
        expected = {f"{root}/experiment.json", f"{root}/transfer-coverage.json"}
        rows, manifests, containers = [], set(), set()
        for ordinal, case_id in enumerate(ids, 1):
            prefix = f"{root}/trial-{ordinal}-{case_id}"
            expected.update(f"{prefix}/{name}" for name in (
                "identity.json", "latency.json", "verified-transfer.json",
                "host-before.json", "host-after.json",
            ))
            identity = read(f"{prefix}/identity.json")
            report = read(f"{prefix}/latency.json")
            marker = read(f"{prefix}/verified-transfer.json")
            manifest, container = identity.get("manifest_sha256"), identity.get("container_id")
            _require(
                identity.get("trial") == ordinal
                and identity.get("configured_parallel_slots") == 2
                and identity.get("image_id") == exp["image_id"]
                and _digest(manifest) and _digest(container) and container not in containers
                and report.get("manifest_sha256") == manifest
                and report.get("model") == exp["model"]
                and report.get("semantic_case_id") == case_id
                and report.get("revision_consistent") is True
                and all(report.get(key) == exp.get(key) for key in (
                    "reviewed_inventory_sha256", "semantic_inventory_sha256",
                    "deadline_seconds", "max_output_tokens", "structured_fixture_version", version_key,
                ))
                and report.get("structured_cost_mode") == schema
                and all(report.get(key) is False for key in (
                    "production_qualification", "governed_execution_proven", "executed_model_revision_proven",
                ))
                and marker.get("case_id") == case_id
                and type(report.get("structured_resident")) is dict
                and _canonical(marker.get("observation")) == _canonical(report["structured_resident"]),
                "trial_identity_or_marker_invalid",
            )
            manifests.add(manifest)
            containers.add(container)
            rows.append(marker)
        _require(names == expected and len(manifests) == 1, "archive_coverage_or_revision_invalid")
        summary = summarize_native_transfer_evidence(rows)
        _require(summary["coverage_complete"] is True
                 and _canonical(summary) == _canonical(read(f"{root}/transfer-coverage.json")),
                 "coverage_summary_mismatch")
        return {"archive_sha256": expected_sha256, "experiment": exp,
                "manifest_sha256": manifests.pop(), "summary": summary}


def compare_transfer_archives(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Compare admitted archive projections, not raw provider assertions."""
    a, b = left["experiment"], right["experiment"]
    _require(left["archive_sha256"] != right["archive_sha256"], "same_archive_reused")
    _require(all(_canonical(a.get(key)) == _canonical(b.get(key)) for key in MATCHED_FIELDS),
             "comparison_workload_mismatch")
    sa, sb = left["summary"], right["summary"]
    _require(sa["coverage_complete"] is True and sb["coverage_complete"] is True,
             "comparison_coverage_incomplete")
    ids = list(reviewed_native_transfer_case_ids())
    _require(set(sa["outcomes"]) == set(sb["outcomes"]) == set(ids), "comparison_case_mismatch")
    return {
        "scope": "paired_native_diagnostic_observations_not_production_acceptance",
        "workload_sha256": a["workload_sha256"],
        "same_checkout": a["checkout_sha"] == b["checkout_sha"],
        "same_model_manifest": left["manifest_sha256"] == right["manifest_sha256"],
        "host_equivalence_proven": False,
        "executed_model_revision_proven": False,
        "governed_execution_proven": False,
        "production_qualification": False,
        "planned": len(ids),
        "left": {key: left[key] for key in ("archive_sha256", "manifest_sha256", "experiment")},
        "right": {key: right[key] for key in ("archive_sha256", "manifest_sha256", "experiment")},
        "left_counts": sa["counts"], "right_counts": sb["counts"],
        "count_delta": {key: sb["counts"][key] - value for key, value in sa["counts"].items()},
        "cases": {case_id: {"left": sa["outcomes"][case_id], "right": sb["outcomes"][case_id]}
                  for case_id in ids},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("left_sha256")
    parser.add_argument("right", type=Path)
    parser.add_argument("right_sha256")
    args = parser.parse_args()
    try:
        report = compare_transfer_archives(
            read_transfer_archive(args.left, args.left_sha256),
            read_transfer_archive(args.right, args.right_sha256),
        )
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, EOFError, BadZipFile) as exc:
        # No archive paths, raw member contents or model outputs in errors.
        parser.exit(1, f"native transfer comparison rejected: {type(exc).__name__}\n")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
