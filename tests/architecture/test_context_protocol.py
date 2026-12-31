"""Contract: `context/` satisfies its own protocol.

`context/memory/` is the shared working memory agents read and rewrite, so drift
there is silent by nature: a stale `Verified` SHA, a citation whose line moved, an
entry that lost its schema, or a non-`.md` file that downgrades every context-only
PR to a `full` CI run. These tests run the same checker agents are told to run,
plus a negative control proving the checker actually fails on a broken entry.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LINT = REPO_ROOT / "scripts" / "context" / "context_lint.py"
CI_SCOPE_RE = re.compile(r"context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.]md$")


def run_lint(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LINT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_context_lint_passes_for_repository() -> None:
    result = run_lint(REPO_ROOT)
    assert result.returncode == 0, "context/ breaks its protocol:\n%s%s" % (result.stdout, result.stderr)


def test_context_files_keep_fast_ci_scope() -> None:
    listed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", "context"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    paths = [path for path in listed.split("\0") if path]
    assert paths, "context/ has no tracked or unignored files"
    offenders = [path for path in paths if not CI_SCOPE_RE.match(path)]
    assert not offenders, (
        "these files would force a `full` CI run on a context-only PR; keep context/ "
        ".md with [A-Za-z0-9_-] names: %s" % offenders
    )


def test_context_memory_stays_within_file_cap() -> None:
    memory_files = sorted((REPO_ROOT / "context" / "memory").glob("*.md"))
    assert len(memory_files) <= 6, "memory/ exceeds its 6-file cap; merge scopes instead of adding files: %s" % [
        path.name for path in memory_files
    ]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture()
def scratch_repo(tmp_path: Path) -> Path:
    """A minimal repository that satisfies the protocol, so violations can be injected."""
    repo = tmp_path / "repo"
    (repo / "context" / "memory").mkdir(parents=True)
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.email", "contract@example.invalid")
    _git(repo, "config", "user.name", "contract")
    for number in range(1, 7):
        (repo / "context" / ("%02d-page.md" % number)).write_text(
            "# Page %d\n\nOne sentence of policy.\n" % number, encoding="utf8"
        )
    (repo / "f.py").write_text("VALUE = 1\n", encoding="utf8")
    (repo / "context" / "memory" / "index.md").write_text(
        "# Memory index\n\n| File | Scope | Updated | Verified-at | Read when... |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| [decisions.md](decisions.md) | context | 2026-01-01 | SHA | Always |\n",
        encoding="utf8",
    )
    (repo / "context" / "memory" / "decisions.md").write_text(
        "# Decision memory\n\n"
        "### A verified convention\n"
        "- Status: active\n"
        "- Scope: context\n"
        "- Verified: SHA · 2026-01-01\n"
        "- Evidence: `f.py:1`\n"
        "- Body stated once.\n"
        "- Rejected: the alternative, because it breaks.\n",
        encoding="utf8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fixture")
    sha = _git(repo, "rev-parse", "--short=7", "HEAD")
    for path in (repo / "context" / "memory" / "index.md", repo / "context" / "memory" / "decisions.md"):
        path.write_text(path.read_text(encoding="utf8").replace("SHA", sha), encoding="utf8")
    _git(repo, "commit", "-q", "-am", "pin sha")
    return repo


def test_lint_accepts_a_conforming_scratch_repo(scratch_repo: Path) -> None:
    result = run_lint(scratch_repo)
    assert result.returncode == 0, "checker rejects a conforming repository:\n%s%s" % (result.stdout, result.stderr)


def test_lint_rejects_missing_schema_field(scratch_repo: Path) -> None:
    entry = scratch_repo / "context" / "memory" / "decisions.md"
    entry.write_text(entry.read_text(encoding="utf8").replace("- Status: active\n", ""), encoding="utf8")
    result = run_lint(scratch_repo)
    assert result.returncode == 1
    assert "missing '- Status:' field" in result.stdout


def test_lint_rejects_drifted_line_anchor(scratch_repo: Path) -> None:
    entry = scratch_repo / "context" / "memory" / "decisions.md"
    entry.write_text(
        entry.read_text(encoding="utf8").replace("`f.py:1`", "`f.py:999`"), encoding="utf8"
    )
    result = run_lint(scratch_repo)
    assert result.returncode == 1
    assert "beyond EOF" in result.stdout


def test_lint_rejects_unknown_verified_sha(scratch_repo: Path) -> None:
    entry = scratch_repo / "context" / "memory" / "decisions.md"
    text = entry.read_text(encoding="utf8")
    entry.write_text(
        re.sub(r"Verified: [0-9a-f]{7,40}", "Verified: deadbeef", text), encoding="utf8"
    )
    result = run_lint(scratch_repo)
    assert result.returncode == 1
    assert "not in this repository" in result.stdout
