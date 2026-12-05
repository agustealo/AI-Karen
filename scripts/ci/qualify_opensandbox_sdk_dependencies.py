"""Download and inspect a source-derived SDK dependency candidate without installation."""
from __future__ import annotations

import argparse
import email
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

INVENTORY = Path(__file__).with_name("opensandbox_sdk_dependencies.json")
ARCH = {"amd64": "x86_64", "arm64": "aarch64"}
MAX_METADATA = 256 * 1024
MAX_WHEEL = 32 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def select(inventory, arch):
    require(inventory["python"] == "3.11", "unexpected Python target")
    selected = {}
    names = set()
    for package in inventory["packages"]:
        name, version = package["name"], package["version"]
        require(re.fullmatch(r"[a-z0-9-]+", name) is not None and name not in names,
                "invalid or duplicate package name")
        require(re.fullmatch(r"[0-9][a-zA-Z0-9.]+", version) is not None, "invalid version")
        names.add(name)
        wheel = package["wheels"][arch]
        filename = wheel["filename"]
        require(re.fullmatch(r"[A-Za-z0-9_.-]+\.whl", filename) is not None,
                "invalid filename")
        require(filename.endswith("none-any.whl") or filename.endswith(
            f"cp311-cp311-manylinux_2_17_{ARCH[arch]}.manylinux2014_{ARCH[arch]}.whl"),
            "unexpected wheel platform")
        require(filename not in selected, "duplicate wheel")
        parts = urlsplit(wheel["url"])
        require(parts.scheme == "https" and parts.netloc == "files.pythonhosted.org"
                and not parts.query and not parts.fragment
                and re.fullmatch(r"/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]+/"
                                 + re.escape(filename), parts.path) is not None,
                "unexpected wheel origin")
        require(re.fullmatch(r"[a-f0-9]{64}", wheel["sha256"]) is not None,
                "invalid digest")
        require(type(wheel["size"]) is int and 0 < wheel["size"] <= MAX_WHEEL,
                "invalid wheel size")
        selected[filename] = (package, wheel)
    require(len(selected) == 16, "unexpected candidate dependency count")
    return selected


def inspect_wheel(path, package, wheel):
    require(path.stat().st_size == wheel["size"], "wheel size mismatch")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == wheel["sha256"], "wheel digest mismatch")
    with zipfile.ZipFile(path) as archive:
        metadata = [m for m in archive.infolist()
                    if re.fullmatch(r"[^/]+\.dist-info/METADATA", m.filename)]
        require(len(metadata) == 1 and metadata[0].file_size <= MAX_METADATA,
                "invalid metadata entry")
        with archive.open(metadata[0]) as stream:
            raw = stream.read(MAX_METADATA + 1)
        require(len(raw) <= MAX_METADATA, "metadata too large")
        info = email.message_from_bytes(raw)
        require(normalized(info["Name"] or "") == package["name"]
                and info["Version"] == package["version"], "metadata identity mismatch")
        return {"name": package["name"], "version": package["version"],
                "filename": wheel["filename"], "sha256": actual, "size": wheel["size"],
                "requires_dist": info.get_all("Requires-Dist", []),
                "license_expression": info.get("License-Expression"),
                "license": info.get("License"),
                "license_files": info.get_all("License-File", [])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=ARCH, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    report = {"schema": "kws.sdk-wheel-evidence.v1", "arch": args.arch,
              "python": "3.11", "scope": inventory["scope"], "status": "incomplete",
              "installed": False, "production_acceptance": False,
              "root_sdk_metadata_closure": "not_run", "vulnerability_scan": "not_run",
              "license_clearance": "not_run", "packages": []}
    try:
        selected = select(inventory, args.arch)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirements = root / "requirements.txt"
            requirements.write_text("\n".join(
                f"{p['name']} @ {w['url']} --hash=sha256:{w['sha256']}"
                for p, w in selected.values()) + "\n", encoding="utf-8")
            downloads = root / "wheels"
            downloads.mkdir()
            subprocess.run([sys.executable, "-m", "pip", "--isolated", "download",
                            "--no-index", "--no-deps", "--only-binary=:all:",
                            "--require-hashes", "--no-cache-dir", "--retries", "1",
                            "--timeout", "20", "--platform", f"manylinux2014_{ARCH[args.arch]}",
                            "--python-version", "3.11", "--implementation", "cp",
                            "--abi", "cp311", "--dest", str(downloads), "-r", str(requirements)],
                           check=True, timeout=240)
            require(set(p.name for p in downloads.iterdir()) == set(selected),
                    "downloaded wheel set mismatch")
            for filename, (package, wheel) in selected.items():
                evidence = inspect_wheel(downloads / filename, package, wheel)
                report["packages"].append(evidence)
                print(f"{package['name']}=={package['version']}: verified", flush=True)
        report["status"] = "candidate_wheels_verified"
    except Exception as exc:
        report["error"] = type(exc).__name__
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if report["status"] == "candidate_wheels_verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
