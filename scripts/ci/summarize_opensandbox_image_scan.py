"""Validate and summarize scan evidence; never authorize a deployment."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def read_json(path: Path) -> dict:
    require(0 < path.stat().st_size <= 64 * 1024 * 1024, "invalid report size")
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict), "invalid report object")
    return data


def debian_version(pkg: dict) -> str:
    """Reconstruct Trivy's Debian package version, including revision and epoch."""
    version = pkg.get("Version")
    release = pkg.get("Release")
    epoch = pkg.get("Epoch", 0)
    require(isinstance(version, str) and bool(version) and
            isinstance(release, str) and bool(release) and
            type(epoch) is int and epoch >= 0,
            "incomplete Debian version evidence")
    return (f"{epoch}:" if epoch else "") + f"{version}-{release}"


def summarize(report: dict, bom: dict, database: dict, ref: str, arch: str,
              local_image_id: str | None = None) -> dict:
    if local_image_id is None:
        require(re.fullmatch(r"docker.io/opensandbox/(server|execd|egress)@sha256:[a-f0-9]{64}", ref)
                is not None, "invalid candidate ref")
    else:
        require(ref == "karen-egress-lab:qualification" and
                re.fullmatch(r"sha256:[a-f0-9]{64}", local_image_id) is not None,
                "invalid local lab identity")
    require(arch in ("amd64", "arm64"), "invalid architecture")
    require(report.get("ArtifactType") == "container_image", "wrong artifact type")
    metadata = report.get("Metadata") or {}
    expected = ref.removeprefix("docker.io/")
    require(report.get("ArtifactName", "").removeprefix("docker.io/") == expected,
            "artifact name mismatch")
    if local_image_id is None:
        require(expected in {x.removeprefix("docker.io/") for x in metadata.get("RepoDigests", [])},
                "image digest not observed")
    else:
        require(metadata.get("ImageID") == local_image_id, "local image identity mismatch")
    cfg = metadata.get("ImageConfig") or {}
    require(cfg.get("architecture") == arch and cfg.get("os") == "linux",
            "image configuration platform mismatch")
    require(report.get("Trivy", {}).get("Version") == "0.77.0", "scanner version mismatch")
    require(bool(database.get("UpdatedAt")) and bool(database.get("Version")),
            "database identity missing")
    results = report.get("Results")
    require(isinstance(results, list) and bool(results), "scan results missing")
    require(bom.get("bomFormat") == "CycloneDX" and isinstance(bom.get("components"), list)
            and bool(bom["components"]), "SBOM components missing")
    counts = Counter()
    advisory_ids: dict[str, set[str]] = {}
    fix_records = Counter()
    serious_packages = Counter()
    remediations = {"libzstd1": set(), "golang.org/x/net": set(), "libc6": set(), "libc-bin": set()}
    target_advisories = {"CVE-2026-124851", "CVE-2026-78661", "CVE-2026-78669", "CVE-2026-136270"}
    remaining_target_advisories = set()
    watched = set()
    findings = []
    license_count = 0
    package_count = 0
    for row in results:
        for pkg in row.get("Packages") or []:
            package_count += 1
            name = pkg.get("Name", "").lower()
            if name in {"libzstd1", "libc6", "libc-bin"} and row.get("Type") == "debian":
                remediations[name].add(debian_version(pkg))
            elif name == "golang.org/x/net" and row.get("Type") == "gobinary":
                remediations[name].add(pkg.get("Version", ""))
            if name in {"mitmproxy", "h2", "hyperframe"}:
                watched.add((name, pkg.get("Version", "")))
        for vuln in row.get("Vulnerabilities") or []:
            severity = vuln.get("Severity", "UNKNOWN")
            require(severity in {"CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"},
                    "invalid vulnerability severity")
            counts[severity] += 1
            advisory = vuln.get("VulnerabilityID")
            require(isinstance(advisory, str) and bool(advisory.strip()),
                    "missing vulnerability identity")
            advisory_ids.setdefault(severity, set()).add(advisory)
            fixed = vuln.get("FixedVersion", "")
            require(isinstance(fixed, str), "invalid fixed version")
            if fixed.strip():
                fix_records[severity] += 1
            if severity in {"HIGH", "CRITICAL"}:
                package = vuln.get("PkgName")
                require(isinstance(package, str) and bool(package.strip()),
                        "missing serious finding package")
                serious_packages[(severity, row.get("Type") or "unknown", package)] += 1
            if vuln.get("VulnerabilityID") in target_advisories:
                remaining_target_advisories.add(vuln["VulnerabilityID"])
            if vuln.get("PkgName", "").lower() in {"mitmproxy", "h2", "hyperframe"}:
                findings.append({k: vuln.get(k) for k in
                                 ("VulnerabilityID", "PkgName", "InstalledVersion",
                                  "FixedVersion", "Severity")})
        license_count += len(row.get("Licenses") or [])
    require(package_count > 0, "no package inventory")
    if local_image_id is not None:
        require(not watched and not findings, "proxy dependencies remain")
        require(not any(row.get("Type") == "python-pkg" and row.get("Packages") for row in results),
                "Python package inventory remains")
        require(remediations["libzstd1"] == {"1.5.7+dfsg-1+deb13u1"}, "libzstd remediation not observed")
        require(remediations["golang.org/x/net"] == {"v0.62.0"}, "Go net remediation not observed")
        for name in ("libc6", "libc-bin"):
            require(remediations[name] == {"2.41-12+deb13u6"}, f"{name} remediation not observed")
        require(not remaining_target_advisories, "target advisory remains")
    return {"schema": "kws.image-scan-evidence.v1", "status": "scan_completed",
            "image": ref, "local_image_id": local_image_id, "declared_architecture": arch, "scanner": "trivy 0.77.0",
            "database": database, "package_records": package_count,
            "sbom_components": len(bom["components"]), "license_records": license_count,
            "vulnerability_records": dict(sorted(counts.items())),
            "distinct_advisory_ids": len(set().union(*advisory_ids.values())),
            "distinct_advisory_ids_by_severity": {
                severity: len(ids) for severity, ids in sorted(advisory_ids.items())},
            "scanner_fix_records_by_severity": {
                severity: {"listed": fix_records[severity],
                           "not_listed": count - fix_records[severity]}
                for severity, count in sorted(counts.items())},
            "serious_package_records": [
                {"severity": severity, "type": kind, "package": package, "records": count}
                for (severity, kind, package), count in sorted(serious_packages.items())],
            "watched_packages": [{"name": n, "version": v} for n, v in sorted(watched)],
            "watched_findings": findings,
            "remediation_packages": {k: sorted(v) for k, v in remediations.items()},
            "target_advisories_remaining": sorted(remaining_target_advisories),
            "production_acceptance": False,
            "license_clearance": "not_run", "applicability_review": "required",
            "native_execution": "not_run"}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ref", required=True)
    p.add_argument("--arch", required=True)
    p.add_argument("--local-image-id")
    p.add_argument("--report-dir", type=Path, required=True)
    args = p.parse_args()
    directory = args.report_dir
    summary = summarize(read_json(directory / "scan.json"), read_json(directory / "sbom.json"),
                        read_json(directory / "database.json"), args.ref, args.arch, args.local_image_id)
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
