"""Real Git object-store tests for the base-owned observation boundary."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.ci.ollama_proof_applicability import INDEPENDENT_LAB, base_owned_receipt


class BaseOwnedApplicabilityTests(unittest.TestCase):
    def test_bare_candidate_and_policy_revision_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "policy"
            objects = root / "objects.git"
            repo.mkdir()
            objects.mkdir()

            def git(path, *args):
                return subprocess.check_output(["git", *args], cwd=path,
                                               stderr=subprocess.DEVNULL).decode().strip()

            git(repo, "init", "-b", "main")
            git(repo, "config", "user.name", "Fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            target = repo / sorted(INDEPENDENT_LAB)[0].decode()
            target.parent.mkdir(parents=True)
            target.write_text("base\n")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "-b", "feature")
            target.write_text("candidate\n")
            git(repo, "commit", "-am", "change")
            head = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "main")
            git(repo, "merge", "--no-ff", "feature", "-m", "merge")
            candidate = git(repo, "rev-parse", "HEAD")
            git(objects, "init", "--bare", "--template=")
            git(objects, "fetch", "--no-tags", "--depth=2", repo.as_uri(), "main:refs/heads/candidate")
            git(repo, "checkout", "--detach", base)

            def receipt(event="pull_request_target", b=base, h=head, c=candidate, store=objects):
                result = base_owned_receipt(repo, store, event, b, h, c)
                self.assertIs(result["may_skip_required_proof"], False)
                self.assertIs(result["production_qualification"], False)
                self.assertEqual(result["required_live_scopes"], ["settings-runtime", "semantic-durable"])
                return result

            good = receipt()
            self.assertEqual(good["scope"], "independent_lab_candidate")
            self.assertEqual(good["policy_revision"], base)
            self.assertEqual(good["head_revision"], head)
            self.assertEqual(good["candidate_revision"], candidate)
            self.assertEqual(target.read_text(), "base\n")
            for kwargs in ({"event": "pull_request"}, {"b": head}, {"h": base},
                           {"c": head}, {"c": "--help"}, {"store": repo},
                           {"store": root / "missing"}):
                with self.subTest(kwargs=kwargs):
                    self.assertEqual(receipt(**kwargs)["scope"], "full")
            git(objects, "update-ref", "refs/heads/candidate", head)
            self.assertEqual(receipt()["scope"], "full")
            git(objects, "update-ref", "refs/heads/candidate", candidate)
            git(repo, "checkout", "--detach", head)
            self.assertEqual(receipt()["scope"], "full")


if __name__ == "__main__":
    unittest.main()
