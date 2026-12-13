"""Compare verified local OpenSandbox scan archives; never authorize deployment."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import zipfile


MAX_BYTES = 64 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha256(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value),
            "invalid SHA-256")
    return value


def read_member(archive, name):
    members = [item for item in archive.infolist() if item.filename == name]
    require(len(members) == 1, f"missing or duplicate {name}")
    item = members[0]
    require(0 < item.file_size <= MAX_BYTES, f"invalid {name} size")
    require(not item.is_dir(), f"invalid {name} member")
    return archive.read(item)


def load(path, expected_sha, arch):
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    require(actual == sha256(expected_sha), "artifact SHA-256 mismatch")
    with zipfile.ZipFile(path) as archive:
        report = json.loads(read_member(archive, "scan.json"))
        database = sha256(read_member(archive, "database-sha256.txt").decode().strip())
        image = read_member(archive, "image-id.txt").decode().strip()
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "invalid image identity")
        summary = json.loads(read_member(archive, "summary.json"))
        database_metadata = json.loads(read_member(archive, "database.json"))
        require(summary.get("database") == database_metadata and
                bool(database_metadata.get("Version")) and
                bool(database_metadata.get("UpdatedAt")), "database metadata mismatch")
        require(summary.get("local_image_id") == image and
                summary.get("declared_architecture") == arch and
                summary.get("status") == "scan_completed" and
                summary.get("production_acceptance") is False, "invalid summary binding")
        metadata = report.get("Metadata", {})
        require(report.get("ArtifactType") == "container_image" and
                report.get("ArtifactName") == "karen-egress-lab:qualification" and
                metadata.get("ImageID") == image, "scan image mismatch")
        config = metadata.get("ImageConfig", {})
        require(config.get("architecture") == arch and config.get("os") == "linux",
                "scan platform mismatch")
        scanner = report.get("Trivy", {}).get("Version")
        require(isinstance(scanner, str) and bool(scanner), "missing scanner version")
        require(summary.get("scanner") == f"trivy {scanner}", "scanner summary mismatch")
    return {"architecture": arch, "archive_sha256": actual, "image": image, "database": database,
            "scanner": scanner, "report": report, "summary": summary}


def string(record, key, default=None):
    value = record.get(key, default)
    require(isinstance(value, str), f"invalid {key}")
    return value


def records(evidence):
    packages, findings = Counter(), Counter()
    rows = evidence["report"].get("Results")
    require(isinstance(rows, list) and rows, "missing scan results")
    for row in rows:
        target = string(row, "Target")
        kind = string(row, "Type", "")
        for package in row.get("Packages") or []:
            epoch = package.get("Epoch", 0)
            require(type(epoch) is int and epoch >= 0, "invalid package epoch")
            name = string(package, "Name")
            require(bool(name), "empty package name")
            packages[(kind, target, name, epoch, string(package, "Version", ""),
                      string(package, "Release", ""))] += 1
        for finding in row.get("Vulnerabilities") or []:
            advisory = string(finding, "VulnerabilityID")
            package = string(finding, "PkgName")
            severity = string(finding, "Severity", "UNKNOWN")
            require(advisory and package and severity in
                    {"CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"},
                    "invalid vulnerability identity or severity")
            findings[(kind, target, advisory, package,
                      string(finding, "InstalledVersion", ""), severity,
                      string(finding, "Status", ""), string(finding, "FixedVersion", ""))] += 1
    require(sum(packages.values()) == evidence["summary"].get("package_records") > 0,
            "package summary mismatch")
    severities = Counter()
    for key, count in findings.items():
        severities[key[5]] += count
    require(dict(severities) == evidence["summary"].get("vulnerability_records"),
            "finding summary mismatch")
    return packages, findings


def rows(counter, fields):
    return [dict(zip(fields, key), records=count) for key, count in sorted(counter.items())]


def compare(before, after, arch):
    require(arch in ("amd64", "arm64"), "unsupported architecture")
    require(before["architecture"] == after["architecture"] == arch,
            "comparison architecture mismatch")
    bp, bf = records(before)
    ap, af = records(after)
    pfields = ("type", "target", "package", "epoch", "version", "release")
    ffields = ("type", "target", "advisory", "package", "installed_version", "severity",
               "status", "fixed_version")
    # Match stable advisory/component identity separately from version/status
    # attributes so a version update is not misrepresented as a resolved CVE.
    def identities(findings):
        result = Counter()
        for key, count in findings.items():
            result[key[:4]] += count
        return result
    bi, ai = identities(bf), identities(af)
    comparable = (before["database"] == after["database"] and
                  before["scanner"] == after["scanner"])
    return {
        "schema": "kws.scan-comparison.v1", "architecture": arch,
        "before": {k: before[k] for k in ("archive_sha256", "image", "database", "scanner")},
        "after": {k: after[k] for k in ("archive_sha256", "image", "database", "scanner")},
        "same_scanner_and_database": comparable,
        "comparison_scope": "same_database_observations" if comparable else "database_or_scanner_drift",
        "package_records": {"before": sum(bp.values()), "after": sum(ap.values()),
                            "removed": rows(bp - ap, pfields), "added": rows(ap - bp, pfields)},
        "finding_records": {"before": sum(bf.values()), "after": sum(af.values()),
                            "removed": rows(bf - af, ffields), "added": rows(af - bf, ffields)},
        "advisory_component_records": {"remaining": rows(bi & ai, ffields[:4]),
                                       "no_longer_reported": rows(bi - ai, ffields[:4]),
                                       "newly_reported": rows(ai - bi, ffields[:4])},
        "production_acceptance": False, "advisory_clearance": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--before-sha256", required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--after-sha256", required=True)
    args = parser.parse_args()
    result = compare(load(args.before, args.before_sha256, args.arch),
                     load(args.after, args.after_sha256, args.arch), args.arch)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
