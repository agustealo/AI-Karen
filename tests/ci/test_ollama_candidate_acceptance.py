"""Synthetic API snapshots; no hosted qualification or merge authority."""
import copy
import hashlib
import io
import json
import unittest
import tempfile
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from scripts.ci.ollama_candidate_acceptance import SCOPES, STEPS, WORKFLOW, evaluate


class CandidateAcceptanceTests(unittest.TestCase):
    def fixture(self):
        base, head, candidate = "a" * 40, "b" * 40, "c" * 40
        manifest, image = "d" * 64, "sha256:" + "e" * 64
        run = {"id": 1, "path": WORKFLOW, "workflow_id": 2, "event": "pull_request",
               "head_sha": head, "repository": {"id": 3}, "head_repository": {"id": 3},
               "run_attempt": 1, "status": "completed", "conclusion": "success",
               "pull_requests": [{"number": 4, "base": {"ref": "main", "sha": base, "repo": {"id": 3}},
                                  "head": {"sha": head, "repo": {"id": 3}}}]}
        jobs, artifacts, archives = [], [], {}
        report = {"scope": "ci_native_inventory_observation_not_execution_attestation",
                  "checkout_sha": candidate, "model": "fixture", "manifest_sha256": manifest,
                  "container_image_id": image, "container_id": "f" * 64}
        for scope, name in SCOPES.items():
            jobs.append(self.job(len(jobs) + 10, "Ollama proof (" + scope + ")", head, STEPS))
            buffer = io.BytesIO()
            with ZipFile(buffer, "w") as archive:
                for phase in ("before", "after"):
                    archive.writestr("ollama-revision-" + phase + ".json", json.dumps(report))
            data = buffer.getvalue()
            archives[name] = data
            artifacts.append({"id": len(artifacts) + 20, "name": name, "expired": False,
                              "created_at": "2026-12-13T00:01:00Z", "size_in_bytes": len(data),
                              "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                              "workflow_run": {"id": 1, "repository_id": 3,
                                               "head_repository_id": 3, "head_sha": head}})
        jobs.append(self.job(12, "ollama-settings-live-e2e", head, ("Require both live proof scopes",)))
        return dict(repo_id=3, pr_number=4, base=base, head=head, candidate=candidate,
                    workflow_id=2, model="fixture", manifest=manifest, image_id=image, run=run,
                    jobs={"total_count": 3, "jobs": jobs}, artifacts={"total_count": 2, "artifacts": artifacts},
                    archives=archives)

    def job(self, job_id, name, head, steps):
        return {"id": job_id, "name": name, "run_id": 1, "run_attempt": 1, "head_sha": head,
                "status": "completed", "conclusion": "success", "started_at": "2026-12-13T00:00:00Z",
                "completed_at": "2026-12-13T00:02:00Z",
                "steps": [{"name": s, "status": "completed", "conclusion": "success"} for s in steps]}

    def check(self, fixture, expected=False):
        result = evaluate(**fixture)
        self.assertIs(result["evidence_consistent"], expected)
        self.assertIs(result["merge_authorized"], False)
        self.assertIs(result["production_qualification"], False)
        self.assertEqual(result["required_live_scopes"], list(SCOPES))

    def test_operator_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = self.fixture()
            for name, data in fixture.pop("archives").items():
                (root / (name + ".zip")).write_bytes(data)
            snapshot = root / "snapshot.json"
            snapshot.write_text(json.dumps(fixture), encoding="utf-8")
            command = [sys.executable, "-m", "scripts.ci.ollama_candidate_acceptance", str(snapshot), str(root)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIs(json.loads(result.stdout)["merge_authorized"], False)
            snapshot.write_text('{"run":1,"run":2}', encoding="utf-8")
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIs(json.loads(result.stdout)["evidence_consistent"], False)

    def test_complete_bound_snapshot(self):
        self.check(self.fixture(), True)

    def test_wrong_identity_or_incomplete_metadata(self):
        mutations = [lambda f: f.update(candidate="9" * 40), lambda f: f.update(base="9" * 40),
                     lambda f: f.update(head="9" * 40), lambda f: f.update(repo_id=8),
                     lambda f: f.update(workflow_id=9), lambda f: f.update(manifest="9" * 64),
                     lambda f: f["run"].update(run_attempt=2), lambda f: f["run"].update(conclusion="failure"),
                     lambda f: f["run"].update(event="push"), lambda f: f["run"].update(pull_requests=[]),
                     lambda f: f["jobs"].update(total_count=4), lambda f: f["artifacts"].update(total_count=3)]
        for mutate in mutations:
            f = self.fixture()
            mutate(f)
            self.check(f)

    def test_failed_missing_duplicate_or_stale_jobs(self):
        for scope in range(3):
            for status in ("failure", "skipped", "cancelled", None):
                f = self.fixture()
                f["jobs"]["jobs"][scope]["conclusion"] = status
                self.check(f)
        for key, value in (("run_id", 9), ("run_attempt", 2), ("head_sha", "0" * 40), ("steps", [])):
            f = self.fixture()
            f["jobs"]["jobs"][0][key] = value
            self.check(f)
        f = self.fixture()
        f["jobs"]["jobs"].append(copy.deepcopy(f["jobs"]["jobs"][0]))
        f["jobs"]["total_count"] += 1
        self.check(f)

    def test_artifact_binding_and_archive_rejection(self):
        for key, value in (("expired", True), ("digest", "sha256:" + "0" * 64), ("size_in_bytes", 0),
                           ("created_at", "2026-12-12T00:00:00Z"), ("workflow_run", {})):
            f = self.fixture()
            f["artifacts"]["artifacts"][0][key] = value
            self.check(f)
        for entries in (("../escape",), ("ollama-revision-before.json", "ollama-revision-before.json"),
                        ("ollama-revision-before.json", "ollama-revision-after.json")):
            f = self.fixture()
            name = next(iter(f["archives"]))
            buffer = io.BytesIO()
            with ZipFile(buffer, "w") as archive:
                for entry in entries:
                    archive.writestr(entry, '{"checkout_sha":"x","checkout_sha":"y"}')
            data = buffer.getvalue()
            f["archives"][name] = data
            f["artifacts"]["artifacts"][0].update(size_in_bytes=len(data),
                                                  digest="sha256:" + hashlib.sha256(data).hexdigest())
            self.check(f)
        f = self.fixture()
        f["archives"].pop(next(iter(f["archives"])))
        self.check(f)


if __name__ == "__main__":
    unittest.main()
