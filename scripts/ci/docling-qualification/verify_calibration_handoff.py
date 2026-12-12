"""Bounded offline calibration archive verification; never grants execution.

Expected identities must be selected by a trusted review host. Metadata must
be obtained independently from authenticated GitHub APIs and the successful
upload receipt, not from the archive or arbitrary client claims.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import stat
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from layout_profiles import LAYOUT_PROFILES, require, select_models
from semantic_corpus import CalibrationAnnotationInput, build_calibration_handoff

MAX_ARCHIVE = 1024 * 1024
MAX_METADATA = 2 * 1024 * 1024
MANIFEST = Path(__file__).with_name("advanced-model-candidates.json")
WORKFLOW = ".github/workflows/docling-fixture-proof.yml"
EVIDENCE = {"heron": "docling-advanced-cpu-fixture-evidence",
            "heron-101": "docling-alternative-cpu-fixture-evidence"}
STEPS = ("Execute actual offline CPU layout and table inference",
         "Export isolated calibration handoff", "Preserve calibration-only handoff")


def strict_object(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    def reject(_value):
        raise ValueError("nonfinite JSON constant")

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    require(type(value) is dict, "JSON object required")
    return value


def match(actual: dict, expected: dict, reason: str) -> None:
    require(type(actual) is dict and all(
        k in actual and type(actual[k]) is type(v) and actual[k] == v
        for k, v in expected.items()), reason)


def timestamp(value: str) -> datetime:
    require(type(value) is str and value.endswith("Z"), "invalid evidence timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def checked_expectation(expected: dict) -> None:
    identities = ("repository_id", "pr_number", "run_id", "run_attempt", "job_id", "artifact_id")
    revisions = ("head_sha", "base_sha", "checkout_sha")
    require(type(expected) is dict and set(expected) == {
        "repository", "layout_profile", *identities, *revisions}, "invalid expectation fields")
    require(all(type(expected[k]) is int and expected[k] > 0 for k in identities)
            and all(type(expected[k]) is str and re.fullmatch("[0-9a-f]{40}", expected[k])
                    for k in revisions)
            and type(expected["repository"]) is str
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", expected["repository"])
            and all(part not in (".", "..") for part in expected["repository"].split("/"))
            and type(expected["layout_profile"]) is str
            and expected["layout_profile"] in LAYOUT_PROFILES, "invalid expectation identity")


def _verify(archive: bytes, expected: dict, metadata: dict) -> tuple[CalibrationAnnotationInput, ...]:
    checked_expectation(expected)
    require(type(metadata) is dict and set(metadata) == {
        "run", "job", "artifact", "reviewed_commit", "checkout_commit"}, "invalid metadata fields")
    e = expected
    head, base, profile = e["head_sha"], e["base_sha"], e["layout_profile"]
    repo = {"id": e["repository_id"], "full_name": e["repository"]}
    run, job, artifact, reviewed, checkout = (metadata[k] for k in
        ("run", "job", "artifact", "reviewed_commit", "checkout_commit"))
    match(run, {"id": e["run_id"], "run_attempt": e["run_attempt"],
                "head_sha": head, "path": WORKFLOW, "event": "pull_request",
                "status": "completed", "conclusion": "success"}, "unqualified producer run")
    for name in ("repository", "head_repository"):
        match(run[name], repo, "foreign producer repository")
    prs = run["pull_requests"]
    require(type(prs) is list and len(prs) == 1, "ambiguous pull request")
    pr = prs[0]
    match(pr, {"number": e["pr_number"]}, "unexpected pull request")
    match(pr["head"], {"sha": head}, "unexpected PR head")
    match(pr["base"], {"sha": base, "ref": "main"}, "unexpected PR base")
    for side in ("head", "base"):
        match(pr[side]["repo"], {"id": e["repository_id"]}, "foreign PR repository")
    match(reviewed, {"sha": head}, "reviewed commit mismatch")
    match(checkout, {"sha": e["checkout_sha"]}, "checkout mismatch")
    require(type(reviewed["tree"]["sha"]) is str
            and re.fullmatch("[0-9a-f]{40}", reviewed["tree"]["sha"])
            and checkout["tree"]["sha"] == reviewed["tree"]["sha"]
            and [p["sha"] for p in checkout["parents"]] == [base, head],
            "unreviewed checkout tree")
    match(job, {"id": e["job_id"], "run_id": e["run_id"], "run_attempt": e["run_attempt"],
                "head_sha": head, "name": f"advanced-pdf-cpu ({profile}, {EVIDENCE[profile]})",
                "status": "completed", "conclusion": "success"}, "unqualified producer job")
    steps = []
    for name in STEPS:
        found = [s for s in job["steps"] if s["name"] == name]
        require(len(found) == 1, "missing or ambiguous producer step")
        step = found[0]
        match(step, {"status": "completed", "conclusion": "success"}, "unqualified producer step")
        require(type(step["number"]) is int and step["number"] > 0, "invalid step number")
        steps.append(step)
    require(steps[0]["number"] < steps[1]["number"] < steps[2]["number"], "invalid step order")
    # The expected artifact ID comes from the successful upload receipt.
    match(artifact, {"id": e["artifact_id"], "name": f"docling-calibration-handoff-{profile}",
                     "expired": False}, "foreign artifact")
    match(artifact["workflow_run"], {"id": e["run_id"], "head_sha": head,
          "repository_id": e["repository_id"], "head_repository_id": e["repository_id"]},
          "foreign artifact run")
    require(timestamp(steps[2]["started_at"]) <= timestamp(artifact["created_at"])
            <= timestamp(steps[2]["completed_at"]), "stale artifact upload")
    require(type(archive) is bytes and 0 < len(archive) <= MAX_ARCHIVE, "archive size limit")
    match(artifact, {"size_in_bytes": len(archive),
                     "digest": "sha256:" + hashlib.sha256(archive).hexdigest()},
          "archive digest or size mismatch")
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        members = zipped.infolist()
        require(len(members) == 1, "unexpected archive inventory")
        item = members[0]
        require(item.filename == "calibration-handoff.json" and not item.is_dir()
                and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                and not item.flag_bits & 1
                and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < item.file_size <= MAX_ARCHIVE, "invalid archive member")
        with zipped.open(item) as member:
            raw = member.read(MAX_ARCHIVE + 1)
        require(len(raw) == item.file_size <= MAX_ARCHIVE, "archive expansion limit")
    packet = strict_object(raw)
    fields = ("repository", "run_id", "run_attempt", "checkout_sha", "layout_profile")
    require(set(packet) == {*fields, "model_revisions", "handoff"}, "unexpected packet fields")
    match(packet, {k: e[k] for k in fields}, "packet identity mismatch")
    models = select_models(strict_object(MANIFEST.read_bytes()), profile)
    require(packet["model_revisions"] == {m["role"]: m["source_ref"] for m in models},
            "model revision mismatch")
    handoff = packet["handoff"]
    require(type(handoff) is dict and set(handoff) == {"schema_version", "scope", "inputs"},
            "unexpected handoff fields")
    match(handoff, {"schema_version": 1, "scope": "synthetic_calibration_extraction_only"},
          "invalid handoff schema")
    records = handoff["inputs"]
    require(type(records) is list and len(records) == 4 and all(
        type(x) is dict and set(x) == {"fixture_id", "source_sha256", "payload_sha256", "payload"}
        for x in records), "invalid handoff inventory")
    inputs = tuple(CalibrationAnnotationInput(x["fixture_id"], x["source_sha256"], x["payload"])
                   for x in records)
    require(build_calibration_handoff(inputs) == handoff, "handoff digest mismatch")
    return inputs


def verify_calibration_handoff_archive(archive: bytes, *, expected: dict,
                                       metadata: dict) -> tuple[CalibrationAnnotationInput, ...]:
    """Return content evidence only; caller must authenticate metadata."""
    try:
        return _verify(archive, expected, metadata)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError,
            OSError, zipfile.BadZipFile, zlib.error, NotImplementedError) as exc:
        raise RuntimeError("invalid calibration evidence") from exc


def read_bounded(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(0 < len(data) <= limit, "input size limit")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "expected", "metadata"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        expected = strict_object(read_bounded(args.expected, MAX_METADATA))
        metadata = strict_object(read_bounded(args.metadata, MAX_METADATA))
        archive = read_bounded(args.archive, MAX_ARCHIVE)
        inputs = verify_calibration_handoff_archive(archive, expected=expected, metadata=metadata)
    except (RuntimeError, ValueError, OSError, RecursionError):
        print(json.dumps({"status": "rejected", "execution_authorized": False}))
        return 1
    print(json.dumps({"status": "identity_verified_against_supplied_metadata",
                      "scope": "synthetic_calibration_evidence_only",
                      "artifact_id": expected["artifact_id"],
                      "archive_sha256": hashlib.sha256(archive).hexdigest(),
                      "fixture_count": len(inputs), "execution_authorized": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
