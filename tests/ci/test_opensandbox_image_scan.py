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

    def test_residual_inventory_does_not_conflate_records_and_advisories(self):
        report = copy.deepcopy(REPORT)
        report["Results"][0]["Type"] = "debian"
        report["Results"][0]["Vulnerabilities"] = [
            {"VulnerabilityID": "CVE-test-a", "PkgName": "a", "Severity": "HIGH",
             "FixedVersion": "2"},
            {"VulnerabilityID": "CVE-test-a", "PkgName": "b", "Severity": "HIGH"},
            {"VulnerabilityID": "CVE-test-b", "PkgName": "a", "Severity": "HIGH",
             "FixedVersion": " "},
            {"VulnerabilityID": "CVE-test-a", "PkgName": "c", "Severity": "MEDIUM"},
        ]
        out = m.summarize(report, BOM, DB, REF, "arm64")
        self.assertEqual(out["vulnerability_records"], {"HIGH": 3, "MEDIUM": 1})
        self.assertEqual(out["distinct_advisory_ids"], 2)
        self.assertEqual(out["distinct_advisory_ids_by_severity"], {"HIGH": 2, "MEDIUM": 1})
        self.assertEqual(out["scanner_fix_records_by_severity"],
                         {"HIGH": {"listed": 1, "not_listed": 2},
                          "MEDIUM": {"listed": 0, "not_listed": 1}})
        self.assertEqual(out["serious_package_records"], [
            {"severity": "HIGH", "type": "debian", "package": "a", "records": 2},
            {"severity": "HIGH", "type": "debian", "package": "b", "records": 1},
        ])
        self.assertFalse(out["production_acceptance"])
        self.assertEqual(out["applicability_review"], "required")

    def test_invalid_finding_metadata_fails(self):
        for mutation in ({"VulnerabilityID": ""}, {"Severity": "HIGHISH"},
                         {"FixedVersion": []}, {"PkgName": ""}):
            report = copy.deepcopy(REPORT)
            report["Results"][0]["Vulnerabilities"][0].update(mutation)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                m.summarize(report, BOM, DB, REF, "arm64")

    def test_zero_findings_are_not_clearance(self):
        report = copy.deepcopy(REPORT)
        report["Results"][0]["Vulnerabilities"] = []
        out = m.summarize(report, BOM, DB, REF, "arm64")
        self.assertEqual(out["distinct_advisory_ids"], 0)
        self.assertEqual(out["scanner_fix_records_by_severity"], {})
        self.assertEqual(out["serious_package_records"], [])
        self.assertFalse(out["production_acceptance"])

    def test_wrong_platform_or_digest(self):
        with self.assertRaises(ValueError):
            m.summarize(REPORT, BOM, DB, REF, "amd64")
        report = copy.deepcopy(REPORT)
        report["Metadata"]["RepoDigests"] = []
        with self.assertRaises(ValueError):
            m.summarize(report, BOM, DB, REF, "arm64")

    def test_local_identity_and_removed_proxy_dependencies(self):
        ref = "karen-egress-lab:qualification"
        image_id = "sha256:" + "b" * 64
        report = copy.deepcopy(REPORT)
        report["ArtifactName"] = ref
        report["Metadata"]["ImageID"] = image_id
        report["Results"] = [
            {"Type": "debian", "Packages": [
                {"Name": "nftables", "Version": "1"},
                {"Name": "libzstd1", "Version": "1.5.7+dfsg", "Release": "1+deb13u1"},
                {"Name": "libc6", "Version": "2.41", "Release": "12+deb13u6"},
                {"Name": "libc-bin", "Version": "2.41", "Release": "12+deb13u6"},
            ]},
            {"Type": "gobinary", "Packages": [
                {"Name": "golang.org/x/net", "Version": "v0.62.0"},
            ]},
        ]
        self.assertFalse(m.summarize(report, BOM, DB, ref, "arm64", image_id)["production_acceptance"])
        with self.assertRaises(ValueError):
            m.summarize(report, BOM, DB, ref, "arm64", "sha256:" + "c" * 64)
        bad = copy.deepcopy(report)
        bad["Results"][1]["Packages"][0]["Version"] = "v0.58.0"
        with self.assertRaises(ValueError):
            m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        bad = copy.deepcopy(report)
        bad["Results"][0]["Vulnerabilities"] = [{"VulnerabilityID": "CVE-2026-124851",
                                                 "Severity": "HIGH"}]
        with self.assertRaises(ValueError):
            m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        for package in (
            {"Name": "libzstd1", "Version": "1.5.7+dfsg", "Release": "1"},
            {"Name": "libzstd1", "Version": "1.5.7+dfsg-1+deb13u1"},
            {"Name": "libzstd1", "Version": "1.5.7+dfsg", "Release": "1+deb13u1", "Epoch": 1},
        ):
            bad = copy.deepcopy(report)
            bad["Results"][0]["Packages"][1] = package
            with self.subTest(package=package), self.assertRaises(ValueError):
                m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        for idx in (0, 1):
            bad = copy.deepcopy(report)
            bad["Results"][idx]["Type"] = "unrelated"
            with self.assertRaises(ValueError):
                m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        bad = copy.deepcopy(report)
        bad["Results"][0]["Packages"].append(
            {"Name": "libzstd1", "Version": "1.5.7+dfsg", "Release": "1"})
        with self.assertRaises(ValueError):
            m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        for name in ("libc6", "libc-bin"):
            for mode in ("missing", "old", "conflict", "wrong_type"):
                bad = copy.deepcopy(report)
                packages = bad["Results"][0]["Packages"]
                pkg = next(p for p in packages if p["Name"] == name)
                if mode == "missing":
                    packages.remove(pkg)
                elif mode == "old":
                    pkg["Release"] = "12+deb13u5"
                elif mode == "conflict":
                    packages.append(dict(pkg, Release="12+deb13u5"))
                else:
                    packages.remove(pkg)
                    bad["Results"].append({"Type": "unrelated", "Packages": [pkg]})
                with self.subTest(name=name, mode=mode), self.assertRaisesRegex(ValueError, name):
                    m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        bad = copy.deepcopy(report)
        bad["Results"][0]["Vulnerabilities"] = [
            {"VulnerabilityID": "CVE-2026-136270", "PkgName": "libc6", "Severity": "HIGH"}
        ]
        with self.assertRaisesRegex(ValueError, "target advisory remains"):
            m.summarize(bad, BOM, DB, ref, "arm64", image_id)
        report["Results"] = REPORT["Results"]
        with self.assertRaises(ValueError):
            m.summarize(report, BOM, DB, ref, "arm64", image_id)

    def test_debian_version_epoch_and_revision(self):
        self.assertEqual(m.debian_version({"Version": "1.2", "Release": "3", "Epoch": 2}),
                         "2:1.2-3")
        self.assertEqual(m.debian_version({"Version": "1.2", "Release": "3", "Epoch": 0}),
                         "1.2-3")
        for package in ({"Version": "1.2"}, {"Version": "1.2", "Release": ""},
                        {"Version": "1.2", "Release": "3", "Epoch": True}):
            with self.subTest(package=package), self.assertRaises(ValueError):
                m.debian_version(package)

    def test_empty_reports_fail(self):
        for report, bom, db in ((dict(REPORT, Results=[]), BOM, DB),
                                (REPORT, dict(BOM, components=[]), DB),
                                (REPORT, BOM, {})):
            with self.assertRaises(ValueError):
                m.summarize(report, bom, db, REF, "arm64")


if __name__ == "__main__":
    unittest.main()
