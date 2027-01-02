"""Exercise the actual workflow scripts against a local PR merge."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


class ContextGate(unittest.TestCase):
    def test_routes(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/main-quality-gate.yml"
        jobs = yaml.safe_load(workflow.read_text())["jobs"]
        scope = jobs["change-scope"]
        self.assertIn("ci:merge-gate", scope["if"])
        for name in jobs["main-quality-gate"]["needs"]:
            if name != "change-scope":
                self.assertEqual(jobs[name]["if"], "needs.change-scope.outputs.scope == 'full'")
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            git("init", "-q")
            git("config", "user.email", "test@example.org")
            git("config", "user.name", "Fixture")
            git("commit", "-qm", "base", "--allow-empty")
            base = git("rev-parse", "HEAD")
            git("checkout", "-qb", "topic")
            output = Path(tmp).parent / (Path(tmp).name + ".out")
            self.addCleanup(output.unlink, missing_ok=True)
            for path, expected in [("AGENTS.md", "context"), ("script.py", "full"),
                                   ("scripts/ci/owner_local_proof.py", "full")]:
                candidate = Path(tmp) / path
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.write_text("raise SystemExit(0)\n" if path.endswith("owner_local_proof.py") else "example\n")
                git("add", path)
                git("commit", "-qm", "change")
                head = git("rev-parse", "HEAD")
                git("checkout", "-q", "--detach", base)
                git("merge", "--no-ff", "-qm", "merge", head)
                env = dict(os.environ, BASE=base, HEAD_SHA=head, GITHUB_EVENT_NAME="pull_request",
                           GITHUB_OUTPUT=str(output))
                subprocess.run(["bash", "-ec", scope["steps"][-1]["run"]], cwd=tmp, env=env, check=True)
                self.assertEqual(output.read_text().splitlines()[-1], "scope=" + expected)
                git("checkout", "-q", "topic")

        gate = jobs["main-quality-gate"]["steps"][-1]["run"]
        for kind, result, requested, ok in [
            ("context", "skipped", "true", True), ("context", "skipped", "false", False),
            ("full", "skipped", "true", False), ("full", "success", "true", True),
            ("owner-local", "skipped", "true", True), ("owner-local", "failure", "true", False),
            ("owner-local", "skipped", "false", False), ("owner-local", "success", "true", False),
            ("", "skipped", "true", False), ("context", "failure", "true", False),
        ]:
            env = dict(os.environ, ACCEPTANCE_REQUESTED=requested, SCOPE=kind,
                       SCOPE_RESULT="success", GITHUB_SHA=head)
            env.update({key + "_RESULT": result for key in ("CLASSIFIER", "BACKEND", "FRONTEND", "DEPLOYMENT")})
            run = subprocess.run(["bash", "-ec", gate], env=env, capture_output=True)
            self.assertEqual(run.returncode == 0, ok)


if __name__ == "__main__":
    unittest.main()
