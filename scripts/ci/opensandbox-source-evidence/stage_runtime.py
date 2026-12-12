"""Admit only the independently reviewed native binary artifact and runtime subset."""
import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from verify_binaries import verify

HERE = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def stage(archive, output, arch, admission, plan):
    reviewed = admission["architectures"][arch]
    if digest(archive) != reviewed["sha256"]:
        raise ValueError("reviewed artifact digest mismatch")
    required = set(plan["required_binary_packages"]) - {"mount"}
    if set(reviewed["packages"]) != required or len(required) != 8:
        raise ValueError("unexpected runtime package authority")
    with tempfile.TemporaryDirectory() as tmp:
        packages = Path(tmp)
        with zipfile.ZipFile(archive) as z:
            prefix = "binary-build/packages/"
            for info in z.infolist():
                if not info.filename.startswith(prefix) or info.is_dir():
                    continue
                name = info.filename[len(prefix):]
                if not re.fullmatch(r"[A-Za-z0-9.+~_-]+", name):
                    raise ValueError("unsafe archive filename")
                with (packages / name).open("xb") as handle:
                    handle.write(z.read(info))
        verified = verify(packages, plan, arch)
        selected = [p for p in verified["packages"] if p["package"] in required
                    and p["architecture"] == arch]
        if len(selected) != len(required):
            raise ValueError("incomplete runtime subset")
        output.mkdir()
        rows = []
        for item in selected:
            name = item["package"]
            if item["sha256"] != reviewed["packages"][name] or not item["file"].endswith(".deb"):
                raise ValueError("reviewed binary digest or type mismatch")
            path = packages / item["file"]
            old = item["version"].replace(plan["candidate_version"], plan["source_version"])
            if old == item["version"]:
                raise ValueError("invalid version transition")
            subprocess.run(["dpkg", "--compare-versions", item["version"], "gt", old], check=True)
            (output / item["file"]).write_bytes(path.read_bytes())
            rows.append((name, old, item["version"], plan["source_version"], plan["candidate_version"]))
        (output / "versions.tsv").write_text("".join("\t".join(row) + "\n" for row in sorted(rows)))
        (output / "SHA256SUMS").write_text("".join(
            p["sha256"] + "  " + p["file"] + "\n" for p in sorted(selected, key=lambda x: x["file"])))
        (output / "admission.json").write_text(json.dumps({
            "build_head": admission["build_head"], "run_id": admission["run_id"],
            "artifact_id": reviewed["artifact_id"], "artifact_sha256": reviewed["sha256"],
            "architecture": arch, "packages": selected,
            "production_accepted": False,
        }, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("arch", choices=["amd64", "arm64"])
    p.add_argument("archive", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    stage(a.archive, a.output, a.arch,
          json.loads((HERE / "runtime_admission.json").read_text()),
          json.loads((HERE / "backport_plan.json").read_text()))


if __name__ == "__main__":
    main()
