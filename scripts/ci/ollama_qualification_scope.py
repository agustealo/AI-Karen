"""Classify PR proof scope; never substitute for actual model qualification.

Only CI-policy-owned files may use integration-only PR proof. The one
mixed-owner test migration is permitted only as an exact deletion of the
obsolete workflow-layout assertion; every other edit still requires full
qualification. Pushes and manual runs always require the complete proof.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess


POLICY_FILES = frozenset({
    ".github/workflows/ollama-settings-live-e2e.yml",
    ".github/workflows/ollama-model-qualification.yml",
    ".github/workflows/beta-release-gate.yml",
    "AGENTS.md",
    "scripts/ci/ollama_qualification_scope.py",
    "tests/ci/test_ollama_revision_workflow.py",
})
WORKFLOW_TEST = "tests/ci/test_ollama_revision_workflow.py"
MIXED_TEST = "tests/core/runtime/test_verification_strategy_pair_live_proof.py"
RETIRED_ASSERTION = "test_live_ollama_workflow_triggers_on_assessment_contract_owners"


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], timeout=30)


def only_retired_workflow_assertion_removed(before: bytes, after: bytes) -> bool:
    """Allow the ownership migration, not a semantic test edit or substitution."""
    try:
        nodes = [node for node in ast.parse(before).body
                 if isinstance(node, ast.FunctionDef) and node.name == RETIRED_ASSERTION]
        if len(nodes) != 1 or nodes[0].decorator_list or nodes[0].end_lineno is None:
            return False
        node = nodes[0]
        lines = before.splitlines(keepends=True)
        end = node.end_lineno
        # Remove only the assertion and its two conventional blank separators.
        if lines[end:end + 2] != [b"\n", b"\n"]:
            return False
        return after == b"".join(lines[:node.lineno - 1] + lines[end + 2:])
    except (SyntaxError, ValueError, TypeError):
        return False


def qualification_required(event: str, base: str, head: str, checkout: str) -> bool:
    if event != "pull_request":
        return True
    # Both parents of the checked-out synthetic merge must match the event.
    # An unverified or ambiguous delta never earns an exemption.
    if not all(re.fullmatch(r"[a-f0-9]{40}", value) for value in (base, head, checkout)):
        return True
    try:
        if _git("rev-parse", "HEAD").strip().decode() != checkout:
            return True
        parents = _git("rev-list", "--parents", "-n", "1", checkout).decode().split()
        if parents != [checkout, base, head]:
            return True
        changed = set(_git("diff", "--no-renames", "--name-only", "-z", base, checkout)
                      .decode("utf-8").rstrip("\0").split("\0"))
        if not changed or not changed <= POLICY_FILES | {MIXED_TEST}:
            return True
        # The policy files must remain ordinary files, never deleted, renamed
        # to a symlink, or replaced with a submodule.
        for path in changed:
            entry = _git("ls-tree", checkout, "--", path)
            if not entry.startswith(b"100644 blob "):
                return True
        if MIXED_TEST in changed:
            if WORKFLOW_TEST not in changed:
                return True
            if not only_retired_workflow_assertion_removed(
                _git("show", f"{base}:{MIXED_TEST}"),
                _git("show", f"{checkout}:{MIXED_TEST}"),
            ):
                return True
        return False
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return True


if __name__ == "__main__":
    required = qualification_required(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("KAREN_QUALIFICATION_BASE_SHA", ""),
        os.environ.get("KAREN_QUALIFICATION_HEAD_SHA", ""),
        os.environ.get("GITHUB_SHA", ""),
    )
    print("true" if required else "false")
