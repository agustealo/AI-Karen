"""Ollama proof applicability observation; never authorizes a skipped gate."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

# Exact, audited KWS lab-only files; no wildcard, directory or label exemptions.
INDEPENDENT_LAB = frozenset({
    b"docs/development/KWS_OPENSANDBOX_SUPPLY_CHAIN.md",
    b"scripts/ci/opensandbox-minimal-egress/namespace_evidence.go",
    b"scripts/ci/opensandbox-minimal-egress/namespace_evidence_test.go",
    b"scripts/ci/opensandbox-minimal-egress/network_lab.sh",
})
SHA = re.compile(r"[0-9a-f]{40}")
RAW = re.compile(rb":(100644|100755) (100644|100755) ([0-9a-f]{40}) ([0-9a-f]{40}) M")
REQUIRED_LIVE_SCOPES = ("settings-runtime", "semantic-durable")


def decision(scope: str, reason: str, count: int = 0) -> dict[str, object]:
    return {"schema_version": 1, "scope": scope, "reason": reason,
            "changed_count": count, "advisory_only": True,
            "may_skip_required_proof": False}


def classify(raw: bytes) -> dict[str, object]:
    if not raw or len(raw) > 1_048_576 or not raw.endswith(b"\0"):
        return decision("full", "empty_or_unbounded_diff")
    entries = raw[:-1].split(b"\0")
    if len(entries) % 2 or len(entries) > 8192:
        return decision("full", "malformed_or_unbounded_diff")
    seen: set[bytes] = set()
    for header, path in zip(entries[::2], entries[1::2]):
        match = RAW.fullmatch(header)
        if (not match or match[1] != match[2] or match[3] == match[4]
                or path not in INDEPENDENT_LAB or path in seen):
            return decision("full", "unclassified_or_structural_change", len(entries) // 2)
        seen.add(path)
    return decision("independent_lab_candidate", "exact_lab_file_modifications", len(seen))


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], cwd=repo,
        stderr=subprocess.DEVNULL, timeout=15,
    )


def inspect_objects(repo: Path, base: str, head: str, candidate: str) -> dict[str, object]:
    """Inspect commit objects only; never checkout or execute candidate files."""
    if not all(SHA.fullmatch(value) for value in (base, head, candidate)):
        return decision("full", "invalid_revision")
    try:
        parents = git(repo, "show", "-s", "--format=%P", candidate).decode("ascii").split()
        if parents != [base, head]:
            return decision("full", "merge_parent_mismatch")
        raw = git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                  "--no-ext-diff", "--no-textconv", base, candidate, "--")
        return classify(raw)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return decision("full", "revision_or_diff_unavailable")


def inspect(repo: Path, event: str, base: str, head: str, candidate: str) -> dict[str, object]:
    if event != "pull_request":
        return decision("full", "non_pr_event")
    if not all(SHA.fullmatch(value) for value in (base, head, candidate)):
        return decision("full", "invalid_revision")
    try:
        if git(repo, "rev-parse", "HEAD").strip().decode("ascii") != candidate:
            return decision("full", "checkout_mismatch")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return decision("full", "revision_or_diff_unavailable")
    return inspect_objects(repo, base, head, candidate)


def base_owned_receipt(policy_repo: Path, objects: Path, event: str,
                       base: str, head: str, candidate: str) -> dict[str, object]:
    """Bind an observation to base policy and the fetched merge object.

    Workflow provenance, not the JSON or this function's name, establishes trust.
    No result grants an exemption, approval, or deploy permission.
    """
    report = decision("full", "unverified_policy_or_candidate")
    if event == "pull_request_target" and all(SHA.fullmatch(x) for x in (base, head, candidate)):
        try:
            if (git(policy_repo, "rev-parse", "HEAD").strip().decode("ascii") == base
                    and git(objects, "rev-parse", "--is-bare-repository").strip() == b"true"
                    and git(objects, "rev-parse", "--verify", "refs/heads/candidate^{commit}").strip().decode("ascii") == candidate):
                report = inspect_objects(objects, base, head, candidate)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    return {**report, "receipt_schema_version": 1,
            "policy_revision": base if SHA.fullmatch(base) else None,
            "head_revision": head if SHA.fullmatch(head) else None,
            "candidate_revision": candidate if SHA.fullmatch(candidate) else None,
            "required_live_scopes": list(REQUIRED_LIVE_SCOPES),
            "production_qualification": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--object-store", type=Path)
    for field in ("event", "base", "head", "candidate"):
        parser.add_argument("--" + field, default="")
    args = parser.parse_args()
    if args.object_store is None:
        report = inspect(args.repo, args.event, args.base, args.head, args.candidate)
    else:
        report = base_owned_receipt(args.repo, args.object_store, args.event,
                                    args.base, args.head, args.candidate)
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
