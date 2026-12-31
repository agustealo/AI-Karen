#!/usr/bin/env python3
"""Validate the agent context folder.

The protocol in context/README.md is policy; this script is the receipt. It turns
every editorial rule that can be checked mechanically into a pass/fail, so an agent
can verify its own memory writes and CI can refuse drift.

Usage, from the repository root:

    python3 scripts/context/context_lint.py            # lint; exit 1 on any error
    python3 scripts/context/context_lint.py --report    # human summary + next actions
    python3 scripts/context/context_lint.py --ready     # also fail on TBD markers

Exit codes: 0 clean (warnings allowed), 1 errors, 2 cannot run (not a git work tree).

Standard library only; Python 3.9+. Deliberately lives outside context/ because
.github/workflows/main-quality-gate.yml only grants `context` CI scope to `.md`
files whose path matches context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.]md
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

NUMBERED_PAGES = 6
MEMORY_FILE_CAP = 6
MEMORY_LINE_CAP = 300
SESSIONS_ENTRY_CAP = 20
PAGE_WORD_CAP = 1200
STALE_COMMIT_CAP = 100
STATUSES = {"active", "unverified", "superseded"}
CI_PATH_RE = re.compile(r"context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.]md$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
VERIFIED_RE = re.compile(r"^([0-9a-f]{7,40}) . (\d{4}-\d{2}-\d{2})$")
FIELD_RE = re.compile(r"^- ([A-Za-z][A-Za-z /-]*?):\s*(.*)$")
EVIDENCE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"([A-Za-z0-9_][\w./-]*[.]"
    r"(?:tsx|json|ya?ml|ts|jsx|js|py|md|sh|toml|sql))"
    r"(?![A-Za-z0-9])"
    r"(?::([0-9][0-9,\-]*))?"
)
SECRET_RES = (
    re.compile(r"(?i)(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)"
               r"\s*[:=]\s*[\"']?[A-Za-z0-9/+=_-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
REQUIRED_FIELDS = ("status", "scope", "verified", "evidence")
PITFALL_FIELDS = ("symptom", "root cause", "do instead")
EVIDENCE_KEYS = ("evidence", "symptom", "root cause", "do instead")


class Findings:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, where: str, message: str) -> None:
        self.errors.append("%s: %s" % (where, message))

    def warn(self, where: str, message: str) -> None:
        self.warnings.append("%s: %s" % (where, message))


def git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, check=False,
    )
    return proc.stdout if proc.returncode == 0 else ""


def parse_entries(text: str) -> list[dict]:
    """Split a memory file into `### Title` entries with `- Key: value` fields."""
    entries: list[dict] = []
    current: dict | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("### "):
            current = {"title": line[4:].strip(), "line": number, "fields": {}, "body": []}
            entries.append(current)
            continue
        if current is None:
            continue
        match = FIELD_RE.match(line)
        if match:
            current["fields"].setdefault(match.group(1).strip().lower(), []).append(match.group(2).strip())
        else:
            current["body"].append(line)
    return entries


def anchor_numbers(spec: str) -> list[int]:
    numbers: list[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            low, high = chunk.split("-", 1)
            numbers.extend([int(low), int(high)])
        else:
            numbers.append(int(chunk))
    return numbers


def resolve_evidence(root: Path, base: Path, candidate: str, tracked: list[str]) -> tuple[Path | None, str, str]:
    """Return (resolved path, problem, note).

    Evidence may be root-relative, relative to the citing memory file (for sibling
    `[x.md](x.md)` links), or relative to a package root (e.g. `src/lib/x.tsx`
    inside a frontend package), so suffixes are matched against the index.
    """
    for probe in (base / candidate, root / candidate):
        if probe.is_file():
            return probe, "", ""
    if candidate in tracked:
        return root / candidate, "", ""
    matches = [path for path in tracked if path.endswith("/" + candidate)]
    if len(matches) == 1:
        return root / matches[0], "", ""
    if len(matches) > 1:
        return None, "ambiguous path; cite the root-relative path", ", ".join(sorted(matches)[:3])
    return None, "evidence path does not exist", ""


def is_ignored(root: Path, candidate: str, cache: dict[str, bool]) -> bool:
    """Gitignored scratch paths are legitimate to name (e.g. context/current-issues.md)."""
    if candidate not in cache:
        proc = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", "--", candidate], check=False,
        )
        cache[candidate] = proc.returncode == 0
    return cache[candidate]



def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the context/ agent memory folder.")
    parser.add_argument("--root", default=".", help="repository root (default: cwd)")
    parser.add_argument("--report", action="store_true", help="print a summary and next actions")
    parser.add_argument("--ready", action="store_true", help="fail on TBD/TODO markers")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if not git(root, "rev-parse", "--git-dir").strip():
        print("context-lint: %s is not a git work tree" % root, file=sys.stderr)
        return 2

    findings = Findings()
    ctx = root / "context"
    if not ctx.is_dir():
        print("context-lint: context/ is missing", file=sys.stderr)
        return 1

    head = git(root, "rev-parse", "--short=10", "HEAD").strip() or "HEAD"
    listed = [p for p in git(root, "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", "context").split("\0") if p]
    existing = [p for p in listed if (root / p).is_file()]
    tracked = [p for p in git(root, "ls-files", "-z").split("\0") if p]

    # 1. Layout: numbered pages, filename contract, thin instruction core.
    for number in range(1, NUMBERED_PAGES + 1):
        pages = [p for p in existing if re.fullmatch(r"context/%02d-[A-Za-z0-9_-]+[.]md" % number, p)]
        if len(pages) != 1:
            findings.error("context/", "expected exactly one %02d-*.md page, found %d" % (number, len(pages)))
        elif not (root / pages[0]).read_text(encoding="utf8").strip():
            findings.error(pages[0], "page is empty")

    for rel in existing:
        if not CI_PATH_RE.match(rel):
            findings.error(rel, "path breaks fast CI scoping; use [A-Za-z0-9_-] names and .md files only")
            continue
        segments = rel.split("/")[1:]
        if not all(SEGMENT_RE.match(segment) for segment in segments[:-1]) or not SEGMENT_RE.match(Path(segments[-1]).stem):
            findings.error(rel, "every path segment must match [A-Za-z0-9_-]+")

    pages = sorted(p for p in existing if re.match(r"context/\d\d-", p))
    words = sum(len((root / p).read_text(encoding="utf8").split()) for p in pages)
    if words > PAGE_WORD_CAP:
        findings.error("context/01-06", "%d words exceeds the %d-word budget" % (words, PAGE_WORD_CAP))

    # 2. Memory budgets.
    memory_dir = ctx / "memory"
    memory_files = sorted(memory_dir.glob("*.md")) if memory_dir.is_dir() else []
    if not memory_files:
        findings.error("context/memory/", "no memory files; index.md is required")
    if len(memory_files) > MEMORY_FILE_CAP:
        findings.error("context/memory/", "%d .md files exceeds the cap of %d" % (len(memory_files), MEMORY_FILE_CAP))
    index_path = memory_dir / "index.md"
    index_text = index_path.read_text(encoding="utf8") if index_path.is_file() else ""
    for path in memory_files:
        lines = len(path.read_text(encoding="utf8").splitlines())
        if lines > MEMORY_LINE_CAP:
            findings.error("context/memory/" + path.name, "%d lines exceeds the %d-line budget" % (lines, MEMORY_LINE_CAP))
    sessions = memory_dir / "sessions.md"
    if sessions.is_file():
        count = sum(1 for line in sessions.read_text(encoding="utf8").splitlines() if line.startswith("## "))
        if count > SESSIONS_ENTRY_CAP:
            findings.error("context/memory/sessions.md", "%d entries exceeds the cap of %d" % (count, SESSIONS_ENTRY_CAP))

    # 3. Entry contracts, evidence anchors, staleness, secrets.
    drift_cache: dict[str, int | None] = {}
    ignored_cache: dict[str, bool] = {}
    titles: dict[str, str] = {}
    reported: dict[str, dict] = {}

    for path in memory_files:
        text = path.read_text(encoding="utf8")
        rel = "context/memory/" + path.name
        if not text.lstrip().startswith("# "):
            findings.error(rel, "missing H1 title")
        for pattern in SECRET_RES:
            if pattern.search(text):
                findings.error(rel, "possible secret material; record where a value lives, never the value")
        if path == index_path:
            continue
        newest_sha = newest_date = ""
        for entry in parse_entries(text):
            where = "%s:%d" % (rel, entry["line"])
            fields = entry["fields"]
            for key in REQUIRED_FIELDS:
                if key not in fields:
                    findings.error(where, "missing '- %s:' field" % key.title())
            for key in PITFALL_FIELDS if path.name == "pitfalls.md" else ():
                if key not in fields:
                    findings.error(where, "pitfall missing '- %s:' field" % key.title())
            if path.name == "decisions.md" and "rejected" not in fields:
                findings.error(where, "decision missing '- Rejected:' alternatives")

            if entry["title"] in titles:
                findings.error(where, "duplicate entry title, already in %s; edit in place" % titles[entry["title"]])
            else:
                titles[entry["title"]] = where

            status = (fields.get("status") or [""])[0].strip().lower()
            if status not in STATUSES:
                findings.error(where, "Status must be one of %s, got %r" % (sorted(STATUSES), status))

            verified = (fields.get("verified") or [""])[0].strip()
            match = VERIFIED_RE.match(verified)
            if not match:
                findings.error(where, "Verified must be '<sha> - <YYYY-MM-DD>', got %r" % verified)
            else:
                sha, date = match.group(1), match.group(2)
                if not newest_date or date > newest_date:
                    newest_date, newest_sha = date, sha
                if sha not in drift_cache:
                    probe = subprocess.run(
                        ["git", "-C", str(root), "rev-list", "--count", "%s..HEAD" % sha],
                        capture_output=True, text=True, check=False,
                    )
                    drift_cache[sha] = int(probe.stdout.strip()) if probe.returncode == 0 and probe.stdout.strip().isdigit() else None
                drift = drift_cache[sha]
                if drift is None:
                    findings.error(where, "Verified SHA %s is not in this repository" % sha)
                elif drift > STALE_COMMIT_CAP:
                    if status == "active":
                        findings.error(where, "Verified SHA is %d commits behind HEAD; mark Status: unverified until reconfirmed" % drift)
                    else:
                        findings.warn(where, "stale (%d commits behind HEAD); reconfirm or delete" % drift)

            evidence_text = [(key, value) for key in EVIDENCE_KEYS for value in fields.get(key, [])]
            evidence_text += [("body", line) for line in entry["body"] if "`" in line]
            seen: set[str] = set()
            for source, raw in evidence_text:
                for candidate, anchors in EVIDENCE_RE.findall(raw):
                    signature = "%s:%s" % (candidate, anchors)
                    if signature in seen:
                        continue
                    seen.add(signature)
                    if is_ignored(root, candidate, ignored_cache):
                        continue
                    resolved, problem, note = resolve_evidence(root, path.parent, candidate, tracked)
                    # Prose that merely names a file is a lead; an Evidence field or a
                    # line anchor is a claim, and claims must resolve.
                    claim = source == "evidence" or bool(anchors)
                    if problem:
                        if claim and (anchors or "/" in candidate):
                            findings.error(where, "evidence %r: %s" % (candidate, problem))
                            if note:
                                findings.warn(where, "candidates: %s" % note)
                        else:
                            findings.warn(where, "prose reference %r does not resolve; fine if illustrative" % candidate)
                        continue
                    if anchors:
                        total = len(resolved.read_text(encoding="utf8", errors="replace").splitlines())
                        worst = max(anchor_numbers(anchors))
                        if worst > total:
                            findings.error(where, "evidence %r anchor :%d is beyond EOF (%d lines)" % (candidate, worst, total))
        if newest_sha:
            reported[path.name] = {"entries": len(parse_entries(text)), "sha": newest_sha, "date": newest_date}

    # 4. Index must route to every memory file and agree on its newest evidence.
    if index_path.is_file():
        rows: dict[str, dict] = {}
        for line in index_text.splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) < 4:
                continue
            link = re.search(r"\]\(([^)]+)\)", cells[0])
            if not link:
                continue
            rows[link.group(1).rsplit("/", 1)[-1]] = {"updated": cells[2], "verified": cells[3]}
        for path in memory_files:
            if path == index_path:
                continue
            row = rows.get(path.name)
            if row is None:
                findings.error("context/memory/index.md", "%s has no routing row" % path.name)
                continue
            known = reported.get(path.name)
            if not known:
                continue
            if row["verified"].strip("`") != known["sha"]:
                findings.error("context/memory/index.md", "%s Verified-at %r != newest entry sha %r" % (path.name, row["verified"], known["sha"]))
            if row["updated"] != known["date"]:
                findings.error("context/memory/index.md", "%s Updated %r != newest entry date %r" % (path.name, row["updated"], known["date"]))
        for name in rows:
            if name not in {p.name for p in memory_files}:
                findings.error("context/memory/index.md", "routing row for missing file %s" % name)

    # 5. Ready gate.
    if args.ready:
        for path in existing:
            if re.search(r"\b(TBD|TODO)\b", (root / path).read_text(encoding="utf8")):
                findings.error(path, "unresolved TBD/TODO marker in --ready mode")

    # Output.
    errors = findings.errors
    print("context-lint %s  (HEAD %s, %d files, %d entries)" % (
        "FAIL" if errors else "PASS", head, len(existing), sum(item["entries"] for item in reported.values())))
    if args.report:
        print("\nBudgets")
        print("  01-06 words      %4d / %d" % (words, PAGE_WORD_CAP))
        print("  memory files     %4d / %d" % (len(memory_files), MEMORY_FILE_CAP))
        for path in memory_files:
            text = path.read_text(encoding="utf8")
            print("    %-16s %4d lines  %3d entries" % (
                path.name, len(text.splitlines()), len(parse_entries(text))))
        print("\nFreshness")
        for sha, drift in sorted(drift_cache.items(), key=lambda item: (item[1] is None, -(item[1] or 0))):
            print("  %-10s %s commits behind HEAD" % (sha, "unknown" if drift is None else drift))
        print("\nWarnings (%d)" % len(findings.warnings))
        for line in findings.warnings:
            print("  ~ " + line)
    for line in errors:
        print("  ERROR " + line)
    if not args.report:
        for line in findings.warnings:
            print("  warn  " + line)
    if errors:
        print("\nFix the errors above, then re-run. Protocol: context/README.md")
        return 1
    if args.strict and findings.warnings:
        print("\n--strict: warnings are failures")
        return 1
    print("\nOK: context/ satisfies the protocol.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
