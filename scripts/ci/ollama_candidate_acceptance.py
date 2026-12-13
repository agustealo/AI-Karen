"""Offline consistency check for trusted API snapshots and exact live proof ZIPs.

Not a status writer or merge authority. The caller must independently fetch the
current PR, workflow/job/artifact metadata and archives from GitHub, and supply
reviewed policy identities. A consistent snapshot is not an attestation.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import stat
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile, BadZipFile
import zlib

WORKFLOW = ".github/workflows/ollama-settings-live-e2e.yml"
SCOPES = {
    "settings-runtime": "ollama-live-revision-observations-settings-runtime",
    "semantic-durable": "ollama-live-revision-observations",
}
STEPS = (
    "Attest exact checkout and compile smoke proof",
    "KCHAT-SEC-04 prove installed Ollama cancellation, survival and residency recovery",
    "Build production API image",
    "Prove production Settings discovery, save and unforced inference",
    "Preserve sanitized model revision observations",
)
MAX_ZIP = 128 * 1024
MAX_JSON = 4096


def require(ok, code):
    if not ok:
        raise ValueError(code)


def digest(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def positive(value):
    return type(value) is int and value > 0


def utc(value):
    require(type(value) is str and value.endswith("Z"), "invalid_timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("nonfinite_json")


def observations(data, sha256, size):
    require(type(data) is bytes and type(size) is int and 0 < size <= MAX_ZIP
            and len(data) == size, "archive_size_mismatch")
    require(digest(sha256, 64) and hashlib.sha256(data).hexdigest() == sha256,
            "archive_digest_mismatch")
    with ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = {"ollama-revision-before.json", "ollama-revision-after.json"}
        require(len(entries) == 2 and {x.filename for x in entries} == names,
                "archive_inventory_mismatch")
        reports = []
        for entry in entries:
            require(0 < entry.file_size <= MAX_JSON and not entry.flag_bits & 1
                    and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
                    "archive_entry_invalid")
            with archive.open(entry) as stream:
                raw = stream.read(MAX_JSON + 1)
            require(len(raw) == entry.file_size, "archive_entry_size_mismatch")
            obj = json.loads(raw, object_pairs_hook=unique_object,
                             parse_constant=reject_constant)
            require(type(obj) is dict, "revision_object_required")
            reports.append(obj)
        require(reports[0] == reports[1], "revision_changed")
        return reports[0]


def evaluate(*, repo_id, pr_number, base, head, candidate, workflow_id, model,
             manifest, image_id, run, jobs, artifacts, archives):
    """Return a bounded advisory result; failure never yields a skip or merge grant."""
    result = {"schema_version": 1, "evidence_consistent": False,
              "merge_authorized": False, "production_qualification": False,
              "required_live_scopes": list(SCOPES)}
    try:
        require(all(positive(x) for x in (repo_id, pr_number, workflow_id))
                and all(digest(x, 40) for x in (base, head, candidate))
                and type(model) is str and bool(model) and digest(manifest, 64)
                and type(image_id) is str and image_id.startswith("sha256:")
                and digest(image_id[7:], 64), "invalid_expected_identity")
        require(run["path"] == WORKFLOW and run["workflow_id"] == workflow_id
                and run["event"] == "pull_request" and run["head_sha"] == head
                and run["repository"]["id"] == repo_id
                and run["head_repository"]["id"] == repo_id
                and positive(run["id"]) and type(run["run_attempt"]) is int
                and run["run_attempt"] == 1, "run_identity_mismatch")
        prs = run["pull_requests"]
        require(type(prs) is list and len(prs) == 1, "run_pr_binding_missing")
        pr = prs[0]
        require(pr["number"] == pr_number and pr["base"]["ref"] == "main"
                and pr["base"]["sha"] == base and pr["head"]["sha"] == head
                and pr["base"]["repo"]["id"] == repo_id
                and pr["head"]["repo"]["id"] == repo_id, "run_pr_binding_mismatch")
        require(run["status"] == "completed" and run["conclusion"] == "success",
                "run_not_successful")
        require(type(jobs["jobs"]) is list and 0 < jobs["total_count"] <= 100
                and jobs["total_count"] == len(jobs["jobs"]), "job_inventory_incomplete")
        require(type(artifacts["artifacts"]) is list and 0 < artifacts["total_count"] <= 100
                and artifacts["total_count"] == len(artifacts["artifacts"]),
                "artifact_inventory_incomplete")
        require(set(archives) == set(SCOPES.values()), "archive_scope_inventory_mismatch")
        names = {scope: "Ollama proof (" + scope + ")" for scope in SCOPES}
        names["aggregate"] = "ollama-settings-live-e2e"
        selected = {}
        for scope, name in names.items():
            matches = [job for job in jobs["jobs"] if job["name"] == name]
            require(len(matches) == 1, "required_job_missing_or_duplicate")
            job = matches[0]
            require(positive(job["id"]) and job["run_id"] == run["id"]
                    and job["run_attempt"] == 1 and job["head_sha"] == head
                    and job["status"] == "completed" and job["conclusion"] == "success",
                    "required_job_not_successful")
            selected[scope] = job
            required = ("Require both live proof scopes",) if scope == "aggregate" else STEPS
            for step_name in required:
                steps = [step for step in job["steps"] if step["name"] == step_name]
                require(len(steps) == 1 and steps[0]["status"] == "completed"
                        and steps[0]["conclusion"] == "success", "required_step_not_successful")
        require(len({job["id"] for job in selected.values()}) == len(names),
                "duplicate_job_identity")
        artifact_ids = set()
        for scope, name in SCOPES.items():
            matches = [item for item in artifacts["artifacts"] if item["name"] == name]
            require(len(matches) == 1, "required_artifact_missing_or_duplicate")
            item = matches[0]
            bound = item["workflow_run"]
            require(positive(item["id"]) and item["id"] not in artifact_ids
                    and item["expired"] is False and bound["id"] == run["id"]
                    and bound["repository_id"] == repo_id
                    and bound["head_repository_id"] == repo_id
                    and bound["head_sha"] == head, "artifact_identity_mismatch")
            artifact_ids.add(item["id"])
            job = selected[scope]
            require(utc(job["started_at"]) <= utc(item["created_at"]) <= utc(job["completed_at"]),
                    "artifact_outside_job_window")
            require(type(item["digest"]) is str and item["digest"].startswith("sha256:"),
                    "artifact_digest_missing")
            report = observations(archives[name], item["digest"][7:], item["size_in_bytes"])
            expected = {"scope": "ci_native_inventory_observation_not_execution_attestation",
                        "checkout_sha": candidate, "model": model,
                        "manifest_sha256": manifest, "container_image_id": image_id}
            require(set(report) == set(expected) | {"container_id"}
                    and all(report[key] == value for key, value in expected.items())
                    and digest(report["container_id"], 64), "candidate_revision_mismatch")
        return {**result, "evidence_consistent": True, "reason": "snapshot_consistent"}
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OSError,
            BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError, OverflowError, RecursionError):
        # No raw input, exception, credential or provider output is reflected.
        return {**result, "reason": "missing_failed_or_unbound_evidence"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="reviewed GitHub API snapshot JSON")
    parser.add_argument("archive_directory", type=Path, help="downloaded ZIPs named by artifact")
    args = parser.parse_args()
    try:
        with args.snapshot.open("rb") as stream:
            data = stream.read(2 * 1024 * 1024 + 1)
        require(len(data) <= 2 * 1024 * 1024, "snapshot_too_large")
        snapshot = json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant)
        require(type(snapshot) is dict and "archives" not in snapshot, "invalid_snapshot")
        archives = {}
        for name in SCOPES.values():
            with (args.archive_directory / (name + ".zip")).open("rb") as stream:
                archives[name] = stream.read(MAX_ZIP + 1)
        result = evaluate(**snapshot, archives=archives)
    except (OSError, ValueError, TypeError, RecursionError):
        result = {"schema_version": 1, "evidence_consistent": False,
                  "merge_authorized": False, "production_qualification": False,
                  "required_live_scopes": list(SCOPES), "reason": "invalid_snapshot_input"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["evidence_consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
