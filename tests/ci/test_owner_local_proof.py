"""Adversarial owner-local gate contracts (real temporary Git merge fixtures)."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("proof", ROOT / "scripts/ci/owner_local_proof.py")
proof = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proof)


class OwnerLocalGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "fixture")
        self.git("commit", "-qm", "base", "--allow-empty")
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "topic")
        self.path = Path("src/ai_karen_engine/services/search/search_query_planner.py")
        self.path.parent.mkdir(parents=True)
        self.path.write_text("x = 1\n")
        self.git("add", ".")
        self.git("commit", "-qm", "candidate")
        self.head = self.git("rev-parse", "HEAD")
        self.merge()
        self.event = {
            "repository": {"id": 11, "owner": {"id": 12, "type": "User"}, "full_name": "owner/repo"},
            "pull_request": {
                "number": 5, "state": "open", "draft": False, "user": {"id": 12},
                "base": {"sha": self.base, "ref": "main", "repo": {"id": 11}},
                "head": {"sha": self.head, "repo": {"id": 11}},
            },
        }
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        self.receipt = {
            "repository_id": 11, "pr": 5, "head": self.head, "base": self.base,
            "tree": self.tree, "attestation": "owner-local-passed",
            "checks": [{"command": "pytest tests/services/test_search_query_planner.py -q", "exit_code": 0}],
        }

    @staticmethod
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def merge(self):
        self.git("checkout", "-q", "--detach", self.base)
        self.git("merge", "--no-ff", "-qm", "merge", self.head)

    def comment(self, receipt=None, author=12):
        return {"id": 101, "user": {"id": author}, "body": proof.PREFIX + json.dumps(receipt or self.receipt)}

    def test_real_merge_tree_and_receipt(self):
        self.assertEqual(proof.candidate_tree(self.event), (self.tree, {"pytest"}))
        self.assertEqual(proof.matching_receipt(self.event, [self.comment()], self.tree, {"pytest"}), 101)

    def test_authorization_and_persistence_owner_is_never_eligible(self):
        # Even a valid owner receipt for the exact mixed integration tree
        # cannot opt an authorization or tenant-persistence change out of CI.
        self.git("checkout", "-q", "topic")
        sensitive = Path("src/ai_karen_engine/services/tooling/internet_capability_service.py")
        sensitive.parent.mkdir(parents=True, exist_ok=True)
        sensitive.write_text("authority_change = True\n")
        self.git("add", ".")
        self.git("commit", "-qm", "mixed authority change")
        self.head = self.git("rev-parse", "HEAD")
        self.merge()
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        self.event["pull_request"]["head"]["sha"] = self.head
        self.receipt.update(head=self.head, tree=self.tree)
        self.assertEqual(proof.matching_receipt(self.event, [self.comment()], self.tree, {"pytest"}), 101)
        self.assertIsNone(proof.eligible_diff(self.base, self.head))
        self.assertIsNone(proof.candidate_tree(self.event))
        event_file = Path(self.tmp.name) / "event.json"
        event_file.write_text(json.dumps(self.event))
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event_file)}), patch.object(proof, "github_comments", return_value=[self.comment()]):
            self.assertEqual(proof.verify(), 1)

    def test_owner_identity_is_not_commit_author_or_label(self):
        for change in ("author", "fork", "draft", "organization", "closed", "other_base"):
            with self.subTest(change=change):
                evt = copy.deepcopy(self.event)
                pr = evt["pull_request"]
                if change == "author":
                    pr["user"]["id"] = 99
                elif change == "fork":
                    pr["head"]["repo"]["id"] = 99
                elif change == "draft":
                    pr["draft"] = True
                elif change == "organization":
                    evt["repository"]["owner"]["type"] = "Organization"
                elif change == "closed":
                    pr["state"] = "closed"
                else:
                    pr["base"]["ref"] = "develop"
                self.assertIsNone(proof.candidate_tree(evt))

    def test_forged_comment(self):
        self.assertIsNone(proof.matching_receipt(self.event, [self.comment(author=99)], self.tree, {"pytest"}))

    def test_missing_or_stale_evidence(self):
        self.assertIsNone(proof.matching_receipt(self.event, [], self.tree, {"pytest"}))
        for field in ("head", "base", "tree", "pr", "repository_id", "attestation"):
            with self.subTest(field=field):
                stale = dict(self.receipt, **{field: "wrong"})
                self.assertIsNone(proof.matching_receipt(self.event, [self.comment(stale)], self.tree, {"pytest"}))

    def test_failed_empty_or_unrelated_checks(self):
        for checks in ([], [{"command": "pytest -q", "exit_code": 1}],
                       [{"command": "true", "exit_code": 0}],
                       [{"command": "pytest -q", "exit_code": False}]):
            with self.subTest(checks=checks):
                receipt = dict(self.receipt, checks=checks)
                self.assertIsNone(proof.matching_receipt(self.event, [self.comment(receipt)], self.tree, {"pytest"}))

    def test_frontend_requires_both_check_types(self):
        self.assertFalse(proof.commands_cover_scope(["vitest run"], {"vitest", "typecheck"}))
        self.assertTrue(proof.commands_cover_scope(["npx vitest run", "npx tsc --noEmit"], {"vitest", "typecheck"}))

    def test_sensitive_or_unknown_paths_are_full(self):
        self.git("checkout", "-q", "topic")
        for path in (".github/workflows/main-quality-gate.yml", "scripts/ci/owner_local_proof.py",
                     "src/ai_karen_engine/services/search/web_search_client.py",
                     "supabase/migrations/001.sql", "src/ai_karen_engine/core/runtime/chat_runtime.py",
                     "src/ai_karen_engine/services/tooling/internet_capability_service.py",
                     "src/ai_karen_engine/services/search/search_result_processor.py",
                     "src/ai_karen_engine/services/search/evidence_graph_projection.py",
                     "src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/Actions.tsx",
                     "tests/services/test_internet_capability_cortex_mode.py",
                     "tests/services/test_search_crawl_execution_contract.py",
                     "tests/services/test_search_result_processor.py",
                     "tests/core/runtime/test_direct_live_capabilities.py"):
            with self.subTest(path=path):
                file = Path(path)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("change\n")
                self.git("add", ".")
                self.git("commit", "-qm", "unsafe")
                self.assertIsNone(proof.eligible_diff(self.base, self.git("rev-parse", "HEAD")))
                self.git("reset", "--hard", self.head)

    def test_ordinary_docs_and_isolated_planner_tests_remain_eligible(self):
        self.git("checkout", "-qb", "docs-only", self.base)
        doc = Path("docs/user-guide.md")
        doc.parent.mkdir()
        doc.write_text("# Guide\n")
        self.git("add", ".")
        self.git("commit", "-qm", "docs")
        self.assertEqual(proof.eligible_diff(self.base, self.git("rev-parse", "HEAD")), set())
        check = Path("tests/services/test_search_query_planner.py")
        check.parent.mkdir(parents=True)
        check.write_text("def test_planner(): pass\n")
        self.git("add", ".")
        self.git("commit", "-qm", "planner contract")
        self.assertEqual(proof.eligible_diff(self.base, self.git("rev-parse", "HEAD")), {"pytest"})

    def test_advanced_base_requires_fresh_integration_tree(self):
        self.git("checkout", "-q", "--detach", self.base)
        Path("base-change.txt").write_text("different integration tree\n")
        self.git("add", ".")
        self.git("commit", "-qm", "advanced base")
        advanced = self.git("rev-parse", "HEAD")
        self.git("merge", "--no-ff", "-qm", "merge", self.head)
        self.event["pull_request"]["base"]["sha"] = advanced
        self.assertIsNone(proof.candidate_tree(self.event))

    def test_verifier_full_fallback_and_success(self):
        event_file = Path(self.tmp.name) / "event.json"
        event_file.write_text(json.dumps(self.event))
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event_file)}
        with patch.dict(os.environ, env), patch.object(proof, "github_comments", return_value=[self.comment()]):
            self.assertEqual(proof.verify(), 0)
        with patch.dict(os.environ, env), patch.object(proof, "github_comments", side_effect=OSError("unavailable")):
            self.assertEqual(proof.verify(), 1)
        with patch.dict(os.environ, dict(env, GITHUB_EVENT_NAME="push")):
            self.assertEqual(proof.verify(), 1)


if __name__ == "__main__":
    unittest.main()
