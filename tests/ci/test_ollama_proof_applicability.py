"""Exercise fail-closed advisory scope and real Git merge provenance."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.ci.ollama_proof_applicability import INDEPENDENT_LAB, classify, inspect


LAB = sorted(INDEPENDENT_LAB)[0]
A, B = b"a" * 40, b"b" * 40


def record(path=LAB, old=b"100644", new=b"100644", status=b"M", before=A, after=B):
    return b":" + b" ".join((old, new, before, after, status)) + b"\0" + path + b"\0"


class ApplicabilityTests(unittest.TestCase):
    def assert_scope(self, report, scope):
        self.assertEqual(report["scope"], scope)
        self.assertIs(report["advisory_only"], True)
        self.assertIs(report["may_skip_required_proof"], False)

    def test_exact_lab_modifications(self):
        self.assert_scope(classify(b"".join(record(path) for path in INDEPENDENT_LAB)),
                          "independent_lab_candidate")

    def test_unknown_or_mixed_changes(self):
        for path in (b"src/ai_karen_engine/core/runtime/runtime_policy.py",
                     b".github/workflows/ollama-settings-live-e2e.yml", b"Dockerfile",
                     LAB + b".bak", b"../" + LAB, b"secret\npath", b"\xff"):
            with self.subTest(path=path):
                self.assert_scope(classify(record() + record(path)), "full")

    def test_structural_changes(self):
        for row in (record(new=b"120000"), record(new=b"100755"), record(status=b"A"),
                    record(status=b"D"), record(status=b"R100"), record(before=B),
                    record() + record(), record()[:-1], b"", b"x" * 1_048_577,
                    b"invalid\0"):
            with self.subTest(size=len(row)):
                self.assert_scope(classify(row), "full")

    def test_non_pr_and_invalid_identity(self):
        for event in ("push", "workflow_dispatch", "pull_request_target", ""):
            self.assert_scope(inspect(Path("."), event, "a" * 40, "b" * 40, "c" * 40), "full")
        self.assert_scope(inspect(Path("."), "pull_request", "--help", "b" * 40, "c" * 40), "full")

    def test_real_merge_candidate_and_wrong_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo,
                                               stderr=subprocess.DEVNULL).decode().strip()

            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            target = repo / LAB.decode()
            target.parent.mkdir(parents=True)
            target.write_text("base\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("checkout", "-b", "feature")
            target.write_text("changed\n")
            git("commit", "-am", "change")
            head = git("rev-parse", "HEAD")
            git("checkout", "main")
            git("merge", "--no-ff", "feature", "-m", "merge candidate")
            candidate = git("rev-parse", "HEAD")
            self.assert_scope(inspect(repo, "pull_request", base, head, candidate),
                              "independent_lab_candidate")
            self.assert_scope(inspect(repo, "pull_request", head, base, candidate), "full")
            self.assert_scope(inspect(repo, "pull_request", base, head, head), "full")
            git("checkout", "feature")
            self.assert_scope(inspect(repo, "pull_request", base, head, candidate), "full")


if __name__ == "__main__":
    unittest.main()
