"""Report validation regressions; synthetic evidence cannot qualify an image."""
import copy
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[2] / "scripts/ci/summarize_opensandbox_image_scan.py"
spec = importlib.util.spec_from_file_location("image_scan", path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
REF = "docker.io/opensandbox/egress@sha256:" + "a" * 64
REPORT = {"ArtifactName": REF, "ArtifactType": "container_image",
          "Trivy": {"Version": "0.77.0"},
          "Metadata": {"RepoDigests": [REF], "ImageConfig": {"architecture": "arm64", "os": "linux"}},
          "Results": [{"Packages": [{"Name": "h2", "Version": "4.1.0"}],
                       "Vulnerabilities": [{"PkgName": "h2", "Severity": "HIGH",
                                            "VulnerabilityID": "synthetic"}]}]}
BOM = {"bomFormat": "CycloneDX", "components": [{"name": "h2"}]}
DB = {"Version": 2, "UpdatedAt": "2026-12-04T00:00:00Z"}


class ScanEvidenceTests(unittest.TestCase):
    def test_findings_are_not_clearance(self):
        out = m.summarize(REPORT, BOM, DB, REF, "arm64")
        self.assertEqual(out["vulnerability_records"], {"HIGH": 1})
        self.assertFalse(out["production_acceptance"])
        self.assertEqual(out["watched_packages"], [{"name": "h2", "version": "4.1.0"}])

    def test_wrong_platform_or_digest(self):
        with self.assertRaises(ValueError):
            m.summarize(REPORT, BOM, DB, REF, "amd64")
        report = copy.deepcopy(REPORT)
        report["Metadata"]["RepoDigests"] = []
        with self.assertRaises(ValueError):
            m.summarize(report, BOM, DB, REF, "arm64")

    def test_empty_reports_fail(self):
        for report, bom, db in ((dict(REPORT, Results=[]), BOM, DB),
                                (REPORT, dict(BOM, components=[]), DB),
                                (REPORT, BOM, {})):
            with self.assertRaises(ValueError):
                m.summarize(report, bom, db, REF, "arm64")


if __name__ == "__main__":
    unittest.main()
