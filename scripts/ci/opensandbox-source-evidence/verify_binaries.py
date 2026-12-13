"""Verify a native Debian binary build's complete changes file and package identities."""
import argparse
import hashlib
import json
import re
import subprocess
from email.parser import Parser
from pathlib import Path


def fields(text):
    result = Parser().parsestr(text)
    if result.defects:
        raise ValueError("invalid Debian control record")
    return result


def field(record, name):
    values = record.get_all(name, [])
    if len(values) != 1 or not values[0].strip():
        raise ValueError(f"missing or duplicate field: {name}")
    return values[0]


def checksums(record):
    result = {}
    for line in field(record, "Checksums-Sha256").splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"\s*([a-f0-9]{64})\s+([1-9][0-9]*)\s+([A-Za-z0-9.+~_-]+)\s*", line)
        if match is None:
            raise ValueError("invalid checksum entry")
        digest, size, name = match.groups()
        if name in result:
            raise ValueError("duplicate checksum filename")
        result[name] = (digest, int(size))
    if not result:
        raise ValueError("empty checksums")
    return result


def verify_file(path, expected):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != expected[1]:
        raise ValueError(f"file type or size mismatch: {path.name}")
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != expected[0]:
            raise ValueError(f"file digest mismatch: {path.name}")


def package_identity(record, plan, arch):
    name = field(record, "Package")
    version = field(record, "Version")
    architecture = field(record, "Architecture")
    if architecture not in (arch, "all"):
        raise ValueError("package architecture mismatch")
    cv = plan["candidate_version"]
    # Debug symbols follow the corresponding binary's Debian version override.
    base = name.removesuffix("-dbgsym")
    if version != plan["binary_version_overrides"].get(base, cv):
        raise ValueError(f"package version mismatch: {name}")
    source = record.get_all("Source", [])
    if len(source) > 1:
        raise ValueError("duplicate package Source")
    if not source:
        if name != "util-linux":
            raise ValueError("missing source identity")
    elif source[0] != f"util-linux ({cv})" and not (
        source[0] == "util-linux" and version == cv
    ):
        raise ValueError(f"package source identity mismatch: {name}")
    return {"package": name, "version": version, "architecture": architecture}


def verify(directory, plan, arch):
    if arch not in ("amd64", "arm64"):
        raise ValueError("unsupported architecture")
    paths = list(directory.iterdir())
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError("unexpected output type")
    changes = [p for p in paths if p.suffix == ".changes"]
    buildinfo = [p for p in paths if p.suffix == ".buildinfo"]
    if len(changes) != 1 or len(buildinfo) != 1:
        raise ValueError("expected one changes and one buildinfo record")
    cv = plan["candidate_version"]
    records = [fields(p.read_text()) for p in (changes[0], buildinfo[0])]
    for record in records:
        if field(record, "Source") != "util-linux" or field(record, "Version") != cv:
            raise ValueError("build record source/version mismatch")
        architectures = set(field(record, "Architecture").split())
        if arch not in architectures or architectures - {arch, "all"}:
            raise ValueError("build record architecture mismatch")
    if field(records[1], "Build-Architecture") != arch:
        raise ValueError("buildinfo builder architecture mismatch")
    expected = checksums(records[0])
    if set(expected) != {p.name for p in paths if p != changes[0]}:
        raise ValueError("changes inventory mismatch")
    for name, entry in expected.items():
        verify_file(directory / name, entry)
    binaries = {name: entry for name, entry in expected.items()
                if name.endswith((".deb", ".udeb"))}
    if set(expected) != set(binaries) | {buildinfo[0].name}:
        raise ValueError("unexpected changes output")
    if checksums(records[1]) != binaries:
        raise ValueError("buildinfo binary checksum mismatch")
    packages = []
    identities = set()
    for name, (digest, size) in sorted(binaries.items()):
        control = subprocess.check_output(
            ["dpkg-deb", "--field", str(directory / name)], text=True
        )
        identity = package_identity(fields(control), plan, arch)
        key = (identity["package"], identity["architecture"])
        if key in identities:
            raise ValueError("duplicate binary package identity")
        identities.add(key)
        packages.append({**identity, "file": name, "sha256": digest, "size": size})
    if not set(plan["required_binary_packages"]).issubset(
        {name for name, architecture in identities if architecture == arch}
    ):
        raise ValueError("incomplete native runtime package family")
    return {"source": "util-linux", "version": cv, "architecture": arch,
            "packages": packages,
            "buildinfo_sha256": expected[buildinfo[0].name][0],
            "changes_sha256": hashlib.sha256(changes[0].read_bytes()).hexdigest(),
            "installed": False, "production_accepted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("arch")
    args = parser.parse_args()
    print(json.dumps(verify(args.directory, json.loads(args.plan.read_text()), args.arch), indent=2))


if __name__ == "__main__":
    main()
