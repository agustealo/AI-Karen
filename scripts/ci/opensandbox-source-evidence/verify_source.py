"""Check downloaded source against exact records returned by authenticated APT.

This does not independently verify OpenPGP signatures: APT is the archive
authentication owner. Preserve its signed indices and keyring for re-audit.
Never execute or extract downloaded source here.
"""
import argparse
import hashlib
import json
import re
from email.parser import Parser
from pathlib import Path


def expected_files(records: str, version: str) -> dict[str, tuple[str, int]]:
    matched = []
    for paragraph in re.split(r"\n\s*\n", records.strip()):
        record = Parser().parsestr(paragraph)
        if record.get("Package") != "util-linux" or record.get("Version") != version:
            continue
        for field in ("Package", "Version", "Checksums-Sha256"):
            if len(record.get_all(field, [])) != 1:
                raise ValueError("missing or duplicate source record field")
        files = {}
        for line in record["Checksums-Sha256"].splitlines():
            if not line.strip():
                continue
            match = re.fullmatch(r"\s*([0-9a-f]{64})\s+([1-9][0-9]*)\s+([A-Za-z0-9.+~_-]+)\s*", line)
            if match is None:
                raise ValueError("invalid source checksum record")
            digest, size, name = match.groups()
            if name in files:
                raise ValueError("duplicate source filename")
            files[name] = (digest, int(size))
        matched.append(files)
    if not matched or any(files != matched[0] for files in matched):
        raise ValueError("missing or conflicting exact-version records")
    upstream = version.split("-", 1)[0]
    required = {
        f"util-linux_{version}.dsc",
        f"util-linux_{version}.debian.tar.xz",
        f"util-linux_{upstream}.orig.tar.xz",
    }
    if set(matched[0]) != required:
        raise ValueError("unexpected source archive set")
    return matched[0]


def verify(directory: Path, records: str, version: str) -> dict:
    expected = expected_files(records, version)
    if {p.name for p in directory.iterdir()} != set(expected):
        raise ValueError("download set mismatch")
    for name, (digest, size) in sorted(expected.items()):
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError("source file type or size mismatch")
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                raise ValueError("source digest mismatch")
    return {
        "package": "util-linux",
        "version": version,
        "archive_authentication": "APT signed archive indices; not independent maintainer signature verification",
        "source_extracted": False,
        "files": [{"name": name, "sha256": digest, "size": size}
                  for name, (digest, size) in sorted(expected.items())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    if (args.evidence / "requested-version.txt").read_text().strip() != args.version:
        raise ValueError("requested version mismatch")
    manifest = verify(args.evidence / "downloads",
                      (args.evidence / "source-records.txt").read_text(),
                      args.version)
    (args.evidence / "source-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("exact_archive_source_hashes_verified")


if __name__ == "__main__":
    main()
