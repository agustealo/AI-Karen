"""Download-only release identity checks; never install or execute provider artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
REPO = "opensandbox-group/OpenSandbox"
HASH = re.compile(r"[0-9a-f]{64}")
MAX_JSON = 2 * 1024 * 1024
MAX_WHEEL = 32 * 1024 * 1024
INDEX_TYPES = {"application/vnd.oci.image.index.v1+json",
               "application/vnd.docker.distribution.manifest.list.v2+json"}
IMAGE_TYPES = {"application/vnd.oci.image.manifest.v1+json",
               "application/vnd.docker.distribution.manifest.v2+json"}
ACCEPT = ", ".join(sorted(INDEX_TYPES | IMAGE_TYPES))
ARCHES = ("amd64", "arm64")


class VerificationError(RuntimeError):
    pass


def require(ok: bool, code: str) -> None:
    if not ok:
        raise VerificationError(code)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_bytes(data: bytes, expected: str) -> None:
    require(isinstance(expected, str) and HASH.fullmatch(expected) is not None,
            "invalid_expected_hash")
    require(sha256(data) == expected, "sha256_mismatch")


def checked_url(url: str, hosts: set[str]) -> None:
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.hostname in hosts and
            parts.port in (None, 443) and not parts.username and not parts.password and
            not parts.fragment, "unexpected_download_origin")


class RestrictedRedirect(HTTPRedirectHandler):
    def __init__(self, hosts: set[str], allow: bool):
        self.hosts = hosts
        self.allow = allow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(self.allow, "unexpected_redirect")
        checked_url(newurl, self.hosts)
        # No headers from the previous origin (especially registry credentials).
        return Request(newurl, headers={"User-Agent": "Karen-release-qualification"})


def fetch(url: str, hosts: set[str], *, limit: int = MAX_JSON,
          headers: dict | None = None, redirect: bool = False) -> bytes:
    checked_url(url, hosts)
    require(not redirect or not headers, "authenticated_redirect_forbidden")
    opener = build_opener(ProxyHandler({}), RestrictedRedirect(hosts, redirect))
    req = Request(url, headers={"User-Agent": "Karen-release-qualification",
                                **(headers or {})})
    with opener.open(req, timeout=25) as response:
        checked_url(response.geturl(), hosts)
        require(response.status == 200, "unexpected_http_status")
        data = response.read(limit + 1)
    require(len(data) <= limit, "download_size_limit")
    return data


def json_object(data: bytes) -> dict:
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "duplicate_json_key")
            value[key] = item
        return value
    obj = json.loads(data, object_pairs_hook=unique)
    require(isinstance(obj, dict), "json_object_required")
    return obj


def native_descriptors(index: dict) -> dict:
    require(index.get("schemaVersion") == 2 and index.get("mediaType") in INDEX_TYPES,
            "multiarch_index_required")
    out = {}
    for desc in index.get("manifests", []):
        platform = desc.get("platform", {})
        arch = platform.get("architecture")
        if platform.get("os") != "linux" or arch not in ARCHES:
            continue
        require(arch not in out, "ambiguous_native_manifest")
        digest = desc.get("digest", "")
        require(digest.startswith("sha256:") and HASH.fullmatch(digest[7:]) is not None,
                "invalid_child_digest")
        require(desc.get("mediaType") in IMAGE_TYPES, "invalid_child_media_type")
        size = desc.get("size")
        require(type(size) is int and 0 < size <= MAX_JSON, "invalid_child_size")
        out[arch] = desc
    require(set(out) == set(ARCHES), "native_platform_missing")
    return out


def verify_child(data: bytes, descriptor: dict) -> None:
    verify_bytes(data, descriptor["digest"][7:])
    require(len(data) == descriptor["size"], "child_size_mismatch")
    child = json_object(data)
    require(child.get("schemaVersion") == 2 and
            child.get("mediaType") == descriptor["mediaType"],
            "child_manifest_type_mismatch")
    require(isinstance(child.get("config"), dict) and
            isinstance(child.get("layers"), list), "invalid_image_manifest")


def verify_bom(candidate: dict) -> dict:
    version = candidate["release"]
    tag = candidate["tag_commit"]
    require(re.fullmatch(r"\d+\.\d+\.\d+", version) is not None and
            re.fullmatch(r"[a-f0-9]{40}", tag) is not None, "invalid_release_identity")
    raw = fetch(f"https://raw.githubusercontent.com/{REPO}/{tag}/docs/releases/{version}.yaml",
                {"raw.githubusercontent.com"})
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    require(blob == candidate["bom_git_blob"], "bom_git_blob_mismatch")
    asset = fetch(f"https://github.com/{REPO}/releases/download/release-{version}/{version}.yaml",
                  {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"},
                  redirect=True)
    verify_bytes(asset, candidate["release_asset_sha256"])
    require(asset == raw, "release_asset_bom_mismatch")
    return {"identity": "verified", "sha256": sha256(asset), "size": len(asset)}


def wheel_entry(metadata: dict, expected: dict) -> dict:
    matches = [x for x in metadata.get("urls", []) if x.get("filename") == expected["name"]]
    require(len(matches) == 1, "published_wheel_missing_or_ambiguous")
    entry = matches[0]
    require(entry.get("packagetype") == "bdist_wheel" and not entry.get("yanked"),
            "wheel_not_eligible")
    require(entry.get("digests", {}).get("sha256") == expected["sha256"],
            "registry_wheel_hash_mismatch")
    size = entry.get("size")
    require(type(size) is int and 0 < size <= MAX_WHEEL, "invalid_wheel_size")
    checked_url(entry["url"], {"files.pythonhosted.org"})
    require(urlsplit(entry["url"]).path.rsplit("/", 1)[-1] == expected["name"],
            "wheel_url_filename_mismatch")
    return entry


def attestation(target: str, *, oci: bool = False) -> str:
    args = ["gh", "attestation", "verify", target, "--repo", REPO]
    if oci:
        args.append("--bundle-from-oci")
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "verification_unavailable"
    return "repository_attestation_verified" if result.returncode == 0 else "not_verified"


def verify_wheel(role: str, candidate: dict, provenance: bool) -> dict:
    package = {"sdk": "opensandbox", "server": "opensandbox-server"}[role]
    expected = candidate["wheels"][role]
    metadata = json_object(fetch(f"https://pypi.org/pypi/{package}/{candidate['release']}/json",
                                 {"pypi.org"}))
    entry = wheel_entry(metadata, expected)
    data = fetch(entry["url"], {"files.pythonhosted.org"}, limit=entry["size"])
    verify_bytes(data, expected["sha256"])
    require(len(data) == entry["size"], "wheel_size_mismatch")
    status = "not_run"
    if provenance:
        with tempfile.TemporaryDirectory() as directory:
            require(Path(expected["name"]).name == expected["name"], "invalid_wheel_name")
            path = Path(directory) / expected["name"]
            path.write_bytes(data)
            status = attestation(str(path))
    return {"identity": "verified", "sha256": sha256(data), "size": len(data),
            "github_attestation": status, "installed": False}


def verify_image(role: str, candidate: dict, provenance: bool) -> dict:
    ref = candidate["images"][role]
    name, sep, digest = ref.partition("@sha256:")
    require(sep and name == f"docker.io/opensandbox/{role}" and HASH.fullmatch(digest),
            "unexpected_candidate_image")
    repo = name.removeprefix("docker.io/")
    query = urlencode({"service": "registry.docker.io", "scope": f"repository:{repo}:pull"})
    auth = json_object(fetch(f"https://auth.docker.io/token?{query}", {"auth.docker.io"}))
    token = auth.get("token")
    require(isinstance(token, str) and bool(token) and "\n" not in token and "\r" not in token,
            "registry_token_unavailable")
    def manifest(value: str) -> bytes:
        return fetch(f"https://registry-1.docker.io/v2/{repo}/manifests/{quote(value, safe=':')}",
                     {"registry-1.docker.io"},
                     headers={"Authorization": f"Bearer {token}", "Accept": ACCEPT})
    index = manifest(f"sha256:{digest}")
    verify_bytes(index, digest)
    children = native_descriptors(json_object(index))
    observed = {}
    for arch, desc in children.items():
        data = manifest(desc["digest"])
        verify_child(data, desc)
        observed[arch] = {"digest": desc["digest"], "size": len(data)}
    return {"identity": "verified", "index_digest": f"sha256:{digest}",
            "declared_linux_platform_manifests": observed,
            "github_oci_attestation": attestation("oci://" + ref, oci=True) if provenance else "not_run",
            "layers_downloaded": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--provenance", action="store_true")
    args = parser.parse_args()
    candidate = json_object((ROOT / "opensandbox_candidate.json").read_bytes())
    report = {"schema": "kws.release-identity.v1", "release": candidate["release"],
              "production_acceptance": False, "cosign": "not_run",
              "native_execution": "not_run", "dependency_closure": "not_run",
              "artifact_identity": {}, "provenance_scope": "repository_only_not_build_source"}
    jobs = {"bom": lambda: verify_bom(candidate)}
    jobs.update({f"wheel_{role}": lambda role=role: verify_wheel(role, candidate, args.provenance)
                 for role in ("sdk", "server")})
    jobs.update({f"image_{role}": lambda role=role: verify_image(role, candidate, args.provenance)
                 for role in ("server", "execd", "egress")})
    for name, job in jobs.items():
        try:
            value = job()
        except VerificationError as exc:
            value = {"identity": "failed", "reason": str(exc)}
        except HTTPError as exc:
            value = {"identity": "failed", "reason": f"http_{exc.code}"}
        except Exception as exc:
            # No URLs, tokens, remote response bodies or temporary paths in evidence.
            value = {"identity": "failed", "reason": type(exc).__name__}
        report["artifact_identity"][name] = value
        print(f"{name}: {value['identity']}", flush=True)
    ok = all(v["identity"] == "verified" for v in report["artifact_identity"].values())
    report["status"] = "identity_verified" if ok else "identity_incomplete"
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
