"""Run a nonprivileged restricted-path helper regression on reviewed source bytes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "opensandbox-source-evidence"


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def run(archive, output, arch):
    require(arch in ("amd64", "arm64"), "unsupported architecture")
    require(platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[arch],
            "native architecture mismatch")
    require(os.getuid() != 0 and os.geteuid() != 0, "root execution prohibited")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                  if ":" in line)
    require(all(int(status[key].strip(), 16) == 0 for key in ("CapEff", "CapPrm", "CapAmb"))
            and status["NoNewPrivs"].strip() == "1", "unexpected process authority")
    pin = json.loads((HERE / "source_artifact.json").read_text())
    require(digest(archive) == pin["sha256"], "reviewed source artifact digest mismatch")
    plan = json.loads((SOURCE / "backport_plan.json").read_text())
    version = plan["candidate_version"]
    originals = [name for name in plan["source_sha256"] if name.endswith(".orig.tar.xz")]
    require(len(originals) == 1, "ambiguous upstream source archive")
    names = ("replay-manifest.json", f"source/util-linux_{version}.dsc",
             f"source/util-linux_{version}.debian.tar.xz", "source/" + originals[0])
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix="kws-path-source-") as temp:
        work = Path(temp)
        env = {"PATH": os.defpath, "HOME": temp, "TMPDIR": temp,
               "LC_ALL": "C.UTF-8", "CONFIG_SITE": "/dev/null"}
        evidence = work / "evidence"
        (evidence / "source").mkdir(parents=True)
        with zipfile.ZipFile(archive) as zipped:
            for name in names:
                members = [m for m in zipped.infolist() if m.filename == name]
                require(len(members) == 1 and 0 < members[0].file_size <= 64 * 1024 * 1024,
                        "missing, duplicate or oversized source member")
                (evidence / name).write_bytes(zipped.read(members[0]))
        with (output / "source-verification.log").open("w") as log:
            subprocess.run(["python3", str(SOURCE / "verify_candidate.py"), str(evidence),
                            str(SOURCE / "backport_plan.json")], check=True, stdout=log,
                           stderr=subprocess.STDOUT, env=env)
            src = work / "src"
            subprocess.run(["dpkg-source", "--no-check", "-x",
                            str(evidence / names[1]), str(src)], check=True, stdout=log,
                           stderr=subprocess.STDOUT, env=env)
        manifest = json.loads((evidence / "replay-manifest.json").read_text())
        for path, expected in manifest["final_blobs"].items():
            actual = subprocess.check_output(["git", "hash-object", str(src / path)], text=True, env=env).strip()
            require(actual == expected, f"final source blob mismatch: {path}")
        build = work / "build"
        build.mkdir()
        configure = [str(src / "configure"), "--disable-all-programs", "--disable-nls",
                     "--disable-asciidoc", "--without-systemd", "--without-udev",
                     "--without-cap-ng", "--without-ncursesw"]
        with (output / "configure.log").open("w") as log:
            subprocess.run(configure, cwd=build, check=True, stdout=log, stderr=subprocess.STDOUT, env=env)
        flags = ["gcc", "-D_GNU_SOURCE", "-DHAVE_CONFIG_H", "-include", "config.h",
                 "-I" + str(src / "include"), "-I.", "-O2", "-g"]
        obj = build / "fileutils.o"
        probe = build / "path_resolution"
        with (output / "compile.log").open("w") as log:
            subprocess.run(["gcc", "--version"], check=True, stdout=log, env=env)
            subprocess.run(flags + ["-c", str(src / "lib/fileutils.c"), "-o", str(obj)],
                           cwd=build, check=True, stdout=log, stderr=subprocess.STDOUT, env=env)
            subprocess.run(flags + ["-Wall", "-Wextra", "-Werror", str(HERE / "path_resolution.c"),
                                     str(obj), "-o", str(probe)], cwd=build, check=True,
                           stdout=log, stderr=subprocess.STDOUT, env=env)
        fixture = work / "fixture"
        fixture.mkdir()
        result = subprocess.run([str(probe)], cwd=fixture, capture_output=True, text=True, env=env)
        (output / "test.log").write_text(result.stdout + result.stderr)
        result.check_returncode()
        require(result.stdout.strip() == "restricted_path_helper_regression_verified", "test marker missing")
        (output / "summary.json").write_text(json.dumps({
            "schema": "kws.restricted-path-source-regression.v1", "architecture": arch,
            "kernel": platform.release(), "uid": os.getuid(), "source_artifact": pin,
            "final_blobs": manifest["final_blobs"], "config_sha256": digest(build / "config.h"),
            "object_sha256": digest(obj), "probe_sha256": digest(probe),
            "scope": "nonprivileged_compiled_source_helper_not_installed_binary_or_mount_execution",
            "result": "passed", "advisory_clearance": False, "production_acceptance": False,
        }, indent=2) + "\n")
        print(result.stdout, end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", choices=("amd64", "arm64"))
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.archive.resolve(), args.output.resolve(), args.arch)


if __name__ == "__main__":
    main()
