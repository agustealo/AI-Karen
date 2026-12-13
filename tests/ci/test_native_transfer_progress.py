"""Synthetic persistence tests; no model or host qualification."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from scripts.ci.native_transfer_progress import persist


class TransferProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.calls = []

        def reduce(rows):
            self.calls.append(rows)
            ids = [row["case_id"] for row in rows]
            if len(set(ids)) != len(ids) or not set(ids) <= {"a", "b"}:
                raise ValueError("invalid_fixture_inventory")
            return {"planned": 2, "recorded": len(ids), "coverage_complete": len(ids) == 2,
                    "outcomes": {key: "recorded" if key in ids else "missing" for key in ("a", "b")},
                    "production_qualification": False}

        module = SimpleNamespace(summarize_native_transfer_evidence=reduce)
        patcher = patch.dict("sys.modules", {"scripts.ci.reviewed_formalization": module})
        patcher.start()
        self.addCleanup(patcher.stop)

    def arm(self, ordinal, case_id):
        path = self.out / f"trial-{ordinal}-{case_id}"
        path.mkdir()
        (path / "latency.json").write_text(json.dumps({"semantic_case_id": case_id,
            "structured_resident": {"status": "deadline_exceeded"}}), encoding="utf-8")
        return path

    def read(self):
        return json.loads((self.out / "transfer-coverage.json").read_text(encoding="utf-8"))

    def test_empty_partial_and_complete_inventory(self):
        self.assertEqual(persist(self.out)["recorded"], 0)
        self.assertEqual(self.read()["outcomes"], {"a": "missing", "b": "missing"})
        first = self.arm(1, "a")
        persist(self.out, first)
        self.assertEqual(self.read()["recorded"], 1)
        self.assertFalse(self.read()["coverage_complete"])
        self.assertEqual(self.read()["outcomes"]["b"], "missing")
        second = self.arm(2, "b")
        persist(self.out, second)
        self.assertTrue(self.read()["coverage_complete"])
        self.assertEqual(self.read()["planned"], 2)
        self.assertFalse(self.read()["production_qualification"])
        self.assertEqual(self.calls[-1][0]["observation"]["status"], "deadline_exceeded")

    def test_duplicate_unknown_and_uninitialized_denied(self):
        first = self.arm(1, "a")
        with self.assertRaises(ValueError):
            persist(self.out, first)
        persist(self.out)
        persist(self.out, first)
        old = self.read()
        duplicate = self.arm(2, "a")
        unknown = self.arm(3, "x")
        for arm in (first, duplicate, unknown):
            with self.subTest(arm=arm.name), self.assertRaises(ValueError):
                persist(self.out, arm)
        self.assertFalse((duplicate / "verified-transfer.json").exists())
        self.assertFalse((unknown / "verified-transfer.json").exists())
        self.assertEqual(self.read(), old)
        with self.assertRaises(ValueError):
            persist(self.out)

    def test_interrupted_publication_preserves_previous_coverage(self):
        persist(self.out)
        arm = self.arm(1, "a")
        (self.out / "transfer-coverage.tmp").write_text("interrupted", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            persist(self.out, arm)
        self.assertFalse((arm / "verified-transfer.json").exists())
        self.assertEqual(self.read()["recorded"], 0)


if __name__ == "__main__":
    unittest.main()
