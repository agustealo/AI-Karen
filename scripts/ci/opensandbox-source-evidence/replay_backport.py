"""Source-only replay of a reviewed upstream Git sequence onto exact Debian source.

No upstream source execution, package installation or build occurs here.
Commit and blob identity is not independent signer authentication.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path, PurePosixPath

from verify_source import verify

HERE = Path(__file__).resolve().parent


def run(args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, stderr=None)


def git(repo, *args):
    return run(["git", "-C", str(repo), *args])


def checked_path(root, name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("unsafe source path")
    target = root.joinpath(*path.parts)
    if target.resolve() != target or not target.is_file():
        raise ValueError("unexpected source file type")
    return target


def blob(root, name):
    data = checked_path(root, name).read_bytes()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def assert_blob(root, name, expected):
    if blob(root, name) != expected:
        raise ValueError(f"source blob mismatch: {name}")


def replay(source, upstream, plan, patch_dir):
    if git(upstream, "rev-parse", "HEAD").decode().strip() != plan["upstream_ref"]:
        raise ValueError("upstream checkout identity mismatch")
    for item in plan["reused"]:
        assert_blob(source, item["path"], item["blob"])
    results = []
    for number, step in enumerate(plan["steps"], 1):
        commit = step["commit"]
        git(upstream, "merge-base", "--is-ancestor", commit, plan["upstream_ref"])
        parent = git(upstream, "rev-parse", commit + "^").decode().strip()
        paths = git(upstream, "diff", "--name-only", "-z", parent, commit).decode().split("\0")
        expected = {item["path"] for item in step["files"]}
        if set(filter(None, paths)) != expected:
            raise ValueError("upstream changed path set mismatch")
        for item in step["files"]:
            name = item["path"]
            assert_blob(source, name, item["before"])
            for ref, key in ((parent, "before"), (commit, "after")):
                if git(upstream, "rev-parse", f"{ref}:{name}").decode().strip() != item[key]:
                    raise ValueError(f"upstream blob mismatch: {name}")
        patch = git(upstream, "-c", "core.quotePath=false", "diff", "--no-ext-diff",
                    "--no-textconv", "--binary", "--full-index", parent, commit, "--")
        name = f"karen-security-{number:02d}-{commit[:12]}.patch"
        target = patch_dir / name
        target.write_bytes(patch)
        run(["git", "apply", "--check", str(target)], cwd=source)
        run(["git", "apply", str(target)], cwd=source)
        for item in step["files"]:
            assert_blob(source, item["path"], item["after"])
        results.append({"commit": commit, "parent": parent, "patch": name,
                        "sha256": hashlib.sha256(patch).hexdigest(),
                        "files": step["files"]})
    return results


def extract(dsc, dest):
    # Input source bytes already matched archive-authenticated exact pins,
    # or were created locally by dpkg-source in this same job.
    run(["dpkg-source", "--no-check", "-x", str(dsc), str(dest)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    evidence, upstream, output = (p.resolve() for p in
                                  (args.evidence, args.upstream, args.output))
    plan = json.loads((HERE / "backport_plan.json").read_text())
    version = plan["source_version"]
    manifest = verify(evidence / "downloads",
                      (evidence / "source-records.txt").read_text(), version)
    if {f["name"]: f["sha256"] for f in manifest["files"]} != plan["source_sha256"]:
        raise ValueError("authenticated source differs from reviewed pins")
    output.mkdir()
    work = output / "work"
    work.mkdir()
    patches = output / "patches"
    patches.mkdir()
    for name in plan["source_sha256"]:
        shutil.copyfile(evidence / "downloads" / name, work / name)
    dsc = work / f"util-linux_{version}.dsc"
    probe = work / "replay"
    extract(dsc, probe)
    results = replay(probe, upstream, plan, patches)
    candidate = work / "candidate"
    extract(dsc, candidate)
    series = candidate / "debian/patches/series"
    old_series = series.read_bytes()
    with series.open("ab") as handle:
        if not old_series.endswith(b"\n"):
            handle.write(b"\n")
        for item in results:
            name = item["patch"]
            shutil.copyfile(patches / name, series.parent / name)
            handle.write((name + "\n").encode())
    changelog = candidate / "debian/changelog"
    header = (
        f"util-linux ({plan['candidate_version']}) trixie; urgency=medium\n\n"
        "  * Lab-only reviewed security backport candidate; not a Debian release.\n\n"
        " -- Karen Lab <lab@example.invalid>  Sat, 12 Dec 2026 00:00:00 +0000\n\n"
    )
    changelog.write_bytes(header.encode() + changelog.read_bytes())
    run(["dpkg-source", "--before-build", str(candidate)])
    final = {item["path"]: item["blob"] for item in plan["reused"]}
    for step in plan["steps"]:
        final.update({item["path"]: item["after"] for item in step["files"]})
    for name, expected in final.items():
        assert_blob(candidate, name, expected)
    applied = (candidate / ".pc/applied-patches").read_text().splitlines()
    if applied[-len(results):] != [r["patch"] for r in results]:
        raise ValueError("quilt applied series mismatch")
    run(["dpkg-source", "-b", str(candidate)], cwd=work)
    package_dir = output / "source"
    package_dir.mkdir()
    cv = plan["candidate_version"]
    names = (f"util-linux_{cv}.dsc", f"util-linux_{cv}.debian.tar.xz",
             "util-linux_2.41.5.orig.tar.xz")
    for name in names:
        shutil.copyfile(work / name, package_dir / name)
    roundtrip = work / "roundtrip"
    extract(package_dir / names[0], roundtrip)
    for name, expected in final.items():
        assert_blob(roundtrip, name, expected)
    if (roundtrip / "debian/patches/series").read_bytes() != series.read_bytes():
        raise ValueError("source package series mismatch")
    report = {"source_version": version, "candidate_version": cv,
              "upstream_ref": plan["upstream_ref"], "transitions": results,
              "final_blobs": final, "source_files": {
                  name: hashlib.file_digest((package_dir / name).open("rb"), "sha256").hexdigest()
                  for name in names}, "binary_built": False}
    (output / "replay-manifest.json").write_text(json.dumps(report, indent=2) + "\n")
    shutil.rmtree(work)
    print("pinned_backport_quilt_roundtrip_verified")


if __name__ == "__main__":
    main()
