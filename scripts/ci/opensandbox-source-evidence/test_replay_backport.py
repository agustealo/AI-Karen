"""Exercise replay against actual disposable Git commit objects."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from replay_backport import blob, git, replay


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo, self.source, self.patches = (root / name for name in
                                                 ("upstream", "source", "patches"))
        for directory in (self.repo, self.source, self.patches):
            directory.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        git(self.repo, "config", "commit.gpgsign", "false")
        for directory in (self.repo, self.source):
            (directory / "file.c").write_text("old\n")
        git(self.repo, "add", "file.c")
        git(self.repo, "commit", "-qm", "before")
        before = blob(self.source, "file.c")
        (self.repo / "file.c").write_text("new\n")
        git(self.repo, "commit", "-qam", "after")
        head = git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.plan = {"upstream_ref": head, "reused": [], "steps": [
            {"commit": head, "files": [{"path": "file.c", "before": before,
                                      "after": blob(self.repo, "file.c")}]}]}

    def test_exact_commit(self):
        result = replay(self.source, self.repo, self.plan, self.patches)
        self.assertEqual(len(result), 1)
        self.assertEqual((self.source / "file.c").read_text(), "new\n")

    def test_before_mismatch(self):
        (self.source / "file.c").write_text("unexpected\n")
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)

    def test_after_mismatch(self):
        self.plan["steps"][0]["files"][0]["after"] = "0" * 40
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)

    def test_path_set_mismatch(self):
        self.plan["steps"][0]["files"] = []
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)

    def test_wrong_checkout(self):
        self.plan["upstream_ref"] = "0" * 40
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)

    def test_reused_mismatch(self):
        self.plan["reused"] = [{"path": "file.c", "blob": "0" * 40}]
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)

    def test_symlink_rejected(self):
        (self.source / "file.c").unlink()
        (self.source / "file.c").symlink_to(self.repo / "file.c")
        with self.assertRaises(ValueError):
            replay(self.source, self.repo, self.plan, self.patches)


if __name__ == "__main__":
    unittest.main()
