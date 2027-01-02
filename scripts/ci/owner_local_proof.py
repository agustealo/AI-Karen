#!/usr/bin/env python3
"""Owner-local merge evidence: authenticated attestation, not hosted test execution.

The CI verifier is loaded from the PR's base commit, never from the candidate.
Unknown scope, unavailable API, or missing/stale evidence selects normal CI.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

PREFIX = "KAREN_OWNER_LOCAL_PROOF_V1\n"
SHA = re.compile(r"[0-9a-f]{40}")
# Initial explicit scope: ordinary documentation and search discovery/presentation.
# Changes to authority, provider transport/registry, migrations, dependencies,
# runtime, workflow/test infrastructure, and unknown files remain full CI.
ALLOWED = re.compile(
    r"(?:docs/(?!architecture/|handoff/|capabilities/)[A-Za-z0-9_./-]+\.md"
    r"|context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md"
    r"|src/ai_karen_engine/services/search/(?:search_query_planner|search_result_processor|evidence_graph_projection)\.py"
    r"|src/ai_karen_engine/services/tooling/internet_capability_service\.py"
    r"|src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/[A-Za-z0-9_./-]+\.(?:tsx|ts|css)"
    r"|tests/services/test_(?:internet_capability_[A-Za-z0-9_]+|search_crawl_execution_contract|search_query_planner|search_result_processor)\.py"
    r"|tests/core/runtime/test_direct_live_capabilities\.py)"
)

def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()

def eligible_diff(base: str, treeish: str) -> set[str] | None:
    if not SHA.fullmatch(base) or not SHA.fullmatch(treeish):
        return None
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--raw", "-z", base, treeish])
    entries = raw.split(b"\0")
    if entries[-1] != b"" or len(entries) < 3 or len(entries) % 2 != 1:
        return None
    required: set[str] = set()
    for i in range(0, len(entries) - 1, 2):
        old, new, _, _, status = entries[i].split()
        if (old, new, status) not in {
            (b":100644", b"100644", b"M"), (b":000000", b"100644", b"A")
        }:
            return None
        path = entries[i + 1].decode("utf-8")
        if not ALLOWED.fullmatch(path):
            return None
        if path.endswith(".py"):
            required.add("pytest")
        if path.startswith("src/ai_karen_engine/extensions/plugins/"):
            required.update(("vitest", "typecheck"))
    subprocess.run(["git", "diff", "--check", base, treeish], check=True)
    return required

def commands_cover_scope(commands: list[str], required: set[str]) -> bool:
    # Coarse sanity check, not a claim of comprehensive coverage. Owner remains
    # accountable for choosing the exact suite that falsifies the change.
    text = "\n".join(commands)
    return all(
        re.search(r"(?<![\w-])(?:typecheck|tsc)(?![\w-])" if kind == "typecheck"
                  else rf"(?<![\w-]){kind}(?![\w-])", text)
        for kind in required
    )

def owner_pr(event: dict) -> bool:
    repo = event["repository"]
    owner = repo["owner"]
    pr = event["pull_request"]
    # Numeric GitHub account/repository IDs, not commit authorship or labels.
    return (
        owner.get("type") == "User"
        and type(owner.get("id")) is int
        and pr["user"].get("id") == owner["id"]
        and pr["head"]["repo"]["id"] == repo["id"]
        and pr["base"]["repo"]["id"] == repo["id"]
        and pr["base"]["ref"] == "main"
        and pr["draft"] is False
        and pr["state"] == "open"
    )

def matching_receipt(event: dict, comments: list[dict], tree: str, required: set[str]) -> int | None:
    pr = event["pull_request"]
    repo = event["repository"]
    for comment in reversed(comments):
        if comment.get("user", {}).get("id") != repo["owner"]["id"]:
            continue
        body = comment.get("body")
        if not isinstance(body, str) or not body.startswith(PREFIX):
            continue
        try:
            proof = json.loads(body[len(PREFIX):])
        except (ValueError, TypeError):
            continue
        if not isinstance(proof, dict):
            continue
        if (
            proof.get("repository_id") != repo["id"]
            or proof.get("pr") != pr["number"]
            or proof.get("head") != pr["head"]["sha"]
            or proof.get("base") != pr["base"]["sha"]
            or proof.get("tree") != tree
            or proof.get("attestation") != "owner-local-passed"
        ):
            continue
        checks = proof.get("checks")
        if not isinstance(checks, list) or not 1 <= len(checks) <= 20:
            return None
        if any(
            not isinstance(check, dict)
            or type(check.get("exit_code")) is not int
            or check["exit_code"] != 0
            or not isinstance(check.get("command"), str)
            or not 1 <= len(check["command"].strip()) <= 1000
            for check in checks
        ):
            return None
        if not commands_cover_scope([check["command"] for check in checks], required):
            return None
        # The owner explicitly vouches for scope/coverage. Never execute the
        # command strings in CI and never present these as hosted test results.
        if type(comment.get("id")) is int:
            return comment["id"]
    return None

def candidate_tree(event: dict) -> tuple[str, set[str]] | None:
    if not owner_pr(event):
        return None
    pr = event["pull_request"]
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        return None
    merge = git("rev-parse", "HEAD")
    if git("show", "-s", "--format=%P", merge).split() != [base, head]:
        return None
    tree = git("rev-parse", merge + "^{tree}")
    # The tested head must contain the exact integration tree. An independently
    # advanced base invalidates the receipt even if merge has no conflict.
    if tree != git("rev-parse", head + "^{tree}"):
        return None
    required = eligible_diff(base, merge)
    if required is None:
        return None
    return tree, required

def github_comments(event: dict) -> list[dict]:
    repo = event["repository"]["full_name"]
    number = event["pull_request"]["number"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or type(number) is not int:
        raise ValueError("Invalid repository or PR")
    # Fixed GitHub API host, read-only token, bounded pages; no arbitrary URL
    # from the receipt or execution of any PR test commands.
    comments = []
    for page in range(1, 6):
        url = f"https://api.github.com/repos/{repo}/issues/{number}/comments?per_page=100&page={page}"
        request = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urllib.request.urlopen(request, timeout=10) as response:
            items = json.load(response)
        if not isinstance(items, list):
            raise ValueError("Invalid comment response")
        comments.extend(items)
        if len(items) < 100:
            return comments
    raise ValueError("Comment inventory exceeds bounded scan; use full CI")

def verify() -> int:
    try:
        if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
            return 1
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as stream:
            event = json.load(stream)
        candidate = candidate_tree(event)
        if candidate is None:
            return 1
        tree, required = candidate
        comment = matching_receipt(event, github_comments(event), tree, required)
        if comment is None:
            return 1
        print(f"Accepted owner-local attestation: comment {comment}; tree {tree}")
        return 0
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        # Unavailable or malformed evidence is never interpreted as success.
        return 1

def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True).strip()

def record(args: argparse.Namespace) -> None:
    """Publish only after the owner has run the relevant checks on this head."""
    if not args.attest:
        raise SystemExit("Explicit --attest is required after all listed local checks pass")
    if not 1 <= len(args.check) <= 20 or any(not 1 <= len(c.strip()) <= 1000 for c in args.check):
        raise SystemExit("Supply 1–20 exact successful test commands")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("Use a clean candidate checkout; local overrides must stay outside it")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo) or args.pr <= 0:
        raise SystemExit("Invalid repository or PR")
    repo = json.loads(gh("api", f"repos/{args.repo}"))
    pr = json.loads(gh("api", f"repos/{args.repo}/pulls/{args.pr}"))
    user = json.loads(gh("api", "user"))
    event = {"repository": repo, "pull_request": pr}
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    if not owner_pr(event) or user["id"] != repo["owner"]["id"]:
        raise SystemExit("Only the authenticated repository owner can attest an own-branch PR")
    if git("rev-parse", "HEAD") != head:
        raise SystemExit("Local HEAD must equal the pushed PR head")
    git("merge-base", "--is-ancestor", base, head)
    required = eligible_diff(base, head)
    if required is None:
        raise SystemExit("Scope requires normal hosted CI")
    if not commands_cover_scope(args.check, required):
        raise SystemExit("Receipt is missing relevant test command types: " + ", ".join(sorted(required)))
    proof = {
        "repository_id": repo["id"], "pr": args.pr, "head": head, "base": base,
        "tree": git("rev-parse", head + "^{tree}"), "attestation": "owner-local-passed",
        "checks": [{"command": command, "exit_code": 0} for command in args.check],
    }
    # No logs, credentials or environment dumps are uploaded. The caller
    # must keep secrets out of the recorded command lines as well.
    body = PREFIX + json.dumps(proof, indent=2)
    subprocess.run(
        ["gh", "pr", "comment", str(args.pr), "--repo", args.repo, "--body-file", "-"],
        input=body, text=True, check=True,
    )
    if not any(label["name"] == "ci:merge-gate" for label in pr["labels"]):
        gh("pr", "edit", str(args.pr), "--repo", args.repo, "--add-label", "ci:merge-gate")
    else:
        print("Merge label already present; re-run Main Quality Gate on this exact head.")
    print("Owner attestation recorded; wait for the gate and independent review.")

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("verify")
    rec = sub.add_parser("record")
    rec.add_argument("--repo", required=True)
    rec.add_argument("--pr", required=True, type=int)
    rec.add_argument("--check", required=True, action="append")
    rec.add_argument("--attest", action="store_true")
    args = parser.parse_args()
    if args.mode == "verify":
        return verify()
    record(args)
    return 0

if __name__ == "__main__":
    sys.exit(main())
