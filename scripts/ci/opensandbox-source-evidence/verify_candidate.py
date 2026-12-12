"""Verify the locally generated source artifact before native builder preflight."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    report = json.loads((args.evidence / "replay-manifest.json").read_text())
    if (report["source_version"] != plan["source_version"]
            or report["candidate_version"] != plan["candidate_version"]
            or report["upstream_ref"] != plan["upstream_ref"]
            or report["binary_built"] is not False):
        raise ValueError("candidate identity mismatch")
    transitions = report["transitions"]
    if len(transitions) != len(plan["steps"]):
        raise ValueError("candidate transition count mismatch")
    final = {item["path"]: item["blob"] for item in plan["reused"]}
    for actual, expected_step in zip(transitions, plan["steps"]):
        if actual["commit"] != expected_step["commit"] or actual["files"] != expected_step["files"]:
            raise ValueError("candidate transition identity mismatch")
        final.update({item["path"]: item["after"] for item in expected_step["files"]})
    if report["final_blobs"] != final:
        raise ValueError("candidate final blob inventory mismatch")
    expected = {
        f"util-linux_{plan['candidate_version']}.dsc",
        f"util-linux_{plan['candidate_version']}.debian.tar.xz",
        "util-linux_2.41.5.orig.tar.xz",
    }
    source = args.evidence / "source"
    if set(report["source_files"]) != expected or {p.name for p in source.iterdir()} != expected:
        raise ValueError("candidate source set mismatch")
    for name in sorted(expected):
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("unexpected source file type")
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if digest != report["source_files"][name]:
            raise ValueError("candidate source digest mismatch")
        if name.endswith(".orig.tar.xz") and digest != plan["source_sha256"][name]:
            raise ValueError("upstream source archive changed")
        print(f"{digest}  {name}")


if __name__ == "__main__":
    main()
