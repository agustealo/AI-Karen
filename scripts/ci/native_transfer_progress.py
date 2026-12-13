"""Persist retired diagnostic trials through the canonical reviewed reducer.

Call record only after validation, manifest recheck and daemon retirement.
This is evidence bookkeeping, not inference, attestation or admission.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def persist(out: Path, arm: Path | None = None) -> dict:
    from scripts.ci.reviewed_formalization import summarize_native_transfer_evidence

    coverage = out / "transfer-coverage.json"
    if arm is None:
        if any(out.glob("trial-*/verified-transfer.json")):
            raise ValueError("transfer_evidence_already_exists")
        summary = summarize_native_transfer_evidence([])
        with coverage.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, sort_keys=True)
            stream.write("\n")
        return summary

    if arm.parent != out or not arm.name.startswith("trial-") or not coverage.is_file():
        raise ValueError("transfer_evidence_location_invalid")
    marker = arm / "verified-transfer.json"
    if marker.exists():
        raise ValueError("transfer_evidence_already_exists")
    report = json.loads((arm / "latency.json").read_text(encoding="utf-8"))
    row = {"case_id": report["semantic_case_id"], "observation": report["structured_resident"]}
    rows = [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(out.glob("trial-*/verified-transfer.json"))]
    # Validate the proposed inventory before publishing another marker.
    summary = summarize_native_transfer_evidence([*rows, row])
    temporary = out / "transfer-coverage.tmp"
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, sort_keys=True)
        stream.write("\n")
    with marker.open("x", encoding="utf-8") as stream:
        json.dump(row, stream, sort_keys=True)
    temporary.replace(coverage)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("arm", type=Path, nargs="?")
    args = parser.parse_args()
    persist(args.out, args.arm)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
