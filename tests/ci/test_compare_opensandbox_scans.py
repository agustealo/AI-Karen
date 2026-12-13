"""Offline evidence comparison tests; synthetic reports are not image qualification."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

path = Path(__file__).resolve().parents[2] / "scripts/ci/compare_opensandbox_scans.py"
spec = importlib.util.spec_from_file_location("scan_comparison", path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
compare, load = m.compare, m.load


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.image = "sha256:" + "a" * 64
        self.database = {"Version": 2, "UpdatedAt": "2026-12-12T00:00:00Z"}
        self.report = {
            "ArtifactName": "karen-egress-lab:qualification",
            "ArtifactType": "container_image", "Trivy": {"Version": "0.77.0"},
            "Metadata": {"ImageID": self.image,
                         "ImageConfig": {"architecture": "amd64", "os": "linux"}},
            "Results": [{"Type": "debian", "Target": "debian",
                         "Packages": [{"Name": "fixture", "Version": "1", "Release": "1"}],
                         "Vulnerabilities": [{"VulnerabilityID": "CVE-fixture", "PkgName": "fixture",
                                              "InstalledVersion": "1-1", "Severity": "HIGH"}]}],
        }
        self.summary = {"local_image_id": self.image, "declared_architecture": "amd64",
                        "scanner": "trivy 0.77.0", "database": self.database,
                        "status": "scan_completed", "production_acceptance": False,
                        "package_records": 1, "vulnerability_records": {"HIGH": 1}}

    def archive(self, name, report=None, summary=None, digest="b" * 64, duplicate=False):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("scan.json", json.dumps(self.report if report is None else report))
            archive.writestr("summary.json", json.dumps(self.summary if summary is None else summary))
            archive.writestr("database.json", json.dumps(self.database))
            archive.writestr("database-sha256.txt", digest + "\n")
            archive.writestr("image-id.txt", self.image + "\n")
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr("scan.json", "{}")
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def evidence(self, name, **kwargs):
        return load(*self.archive(name, **kwargs), "amd64")

    def test_identical(self):
        result = compare(self.evidence("a.zip"), self.evidence("b.zip"), "amd64")
        self.assertTrue(result["same_scanner_and_database"])
        self.assertEqual(result["finding_records"]["added"], [])
        self.assertFalse(result["production_acceptance"])
        self.assertFalse(result["advisory_clearance"])

    def test_version_change_preserves_advisory_identity(self):
        report = copy.deepcopy(self.report)
        row = report["Results"][0]
        row["Packages"][0]["Release"] = "1+local"
        row["Vulnerabilities"][0]["InstalledVersion"] = "1-1+local"
        result = compare(self.evidence("a.zip"), self.evidence("b.zip", report=report), "amd64")
        self.assertEqual(len(result["package_records"]["added"]), 1)
        self.assertEqual(len(result["finding_records"]["added"]), 1)
        self.assertEqual(result["advisory_component_records"]["no_longer_reported"], [])
        self.assertEqual(len(result["advisory_component_records"]["remaining"]), 1)

    def test_database_drift_never_clearance(self):
        report = copy.deepcopy(self.report)
        report["Results"][0]["Vulnerabilities"] = []
        summary = dict(self.summary, vulnerability_records={})
        result = compare(self.evidence("a.zip"),
                         self.evidence("b.zip", report=report, summary=summary, digest="c" * 64), "amd64")
        self.assertFalse(result["same_scanner_and_database"])
        self.assertEqual(result["comparison_scope"], "database_or_scanner_drift")
        self.assertEqual(len(result["advisory_component_records"]["no_longer_reported"]), 1)
        self.assertFalse(result["advisory_clearance"])

    def test_scanner_drift(self):
        report = copy.deepcopy(self.report)
        report["Trivy"]["Version"] = "0.78.0"
        summary = dict(self.summary, scanner="trivy 0.78.0")
        result = compare(self.evidence("a.zip"), self.evidence("b.zip", report=report, summary=summary), "amd64")
        self.assertFalse(result["same_scanner_and_database"])

    def test_duplicate_finding_multiplicity_preserved(self):
        report = copy.deepcopy(self.report)
        report["Results"][0]["Vulnerabilities"] *= 2
        summary = dict(self.summary, vulnerability_records={"HIGH": 2})
        result = compare(self.evidence("a.zip"), self.evidence("b.zip", report=report, summary=summary), "amd64")
        self.assertEqual(result["advisory_component_records"]["newly_reported"][0]["records"], 1)

    def test_wrong_hash(self):
        path, _ = self.archive("a.zip")
        with self.assertRaisesRegex(ValueError, "artifact SHA-256"):
            load(path, "0" * 64, "amd64")

    def test_wrong_arch(self):
        with self.assertRaises(ValueError):
            load(*self.archive("a.zip"), "arm64")

    def test_duplicate_archive_member(self):
        with self.assertRaisesRegex(ValueError, "duplicate scan.json"):
            self.evidence("a.zip", duplicate=True)

    def test_bad_image(self):
        report = copy.deepcopy(self.report)
        report["Metadata"]["ImageID"] = "sha256:" + "d" * 64
        with self.assertRaisesRegex(ValueError, "scan image mismatch"):
            self.evidence("a.zip", report=report)

    def test_bad_database_metadata(self):
        with self.assertRaisesRegex(ValueError, "database metadata mismatch"):
            self.evidence("a.zip", summary=dict(self.summary, database={}))

    def test_wrong_summary_count(self):
        with self.assertRaisesRegex(ValueError, "finding summary mismatch"):
            compare(self.evidence("a.zip", summary=dict(self.summary, vulnerability_records={})),
                    self.evidence("b.zip"), "amd64")

    def test_wrong_package_count(self):
        with self.assertRaisesRegex(ValueError, "package summary mismatch"):
            compare(self.evidence("a.zip", summary=dict(self.summary, package_records=2)),
                    self.evidence("b.zip"), "amd64")


if __name__ == "__main__":
    unittest.main()
