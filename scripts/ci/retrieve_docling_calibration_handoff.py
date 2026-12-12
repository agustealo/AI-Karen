"""Host-only retrieval of reviewed Docling calibration evidence.

Run from a trusted checkout with read-only GitHub Actions/contents access.
The operator selects the reviewed head, base, checkout, run, attempt, job
and artifact IDs independently; neither a packet nor a PR request can supply
authority. This retrieves evidence for the offline verifier, not a grant.
Never pass the token to the Docling container or run this against untrusted
PR code with credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from verify_deployment_revision import NoRedirects

MAX_METADATA = 2 * 1024 * 1024
MAX_ARCHIVE = 1024 * 1024
MAX_LOG = 16 * 1024 * 1024
TIMEOUT_SECONDS = 25
IDENTITIES = ("repository_id", "pr_number", "run_id", "run_attempt", "job_id", "artifact_id")
REVISIONS = ("head_sha", "base_sha", "checkout_sha")


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def object_json(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate metadata key")
            result[key] = value
        return result

    def reject(_value):
        raise ValueError("nonfinite metadata")

    obj = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    require(type(obj) is dict, "metadata object required")
    return obj


def checked_expectation(expected: dict) -> None:
    require(type(expected) is dict and set(expected) == {
        "repository", "layout_profile", *IDENTITIES, *REVISIONS}, "invalid expected fields")
    require(all(type(expected[k]) is int and expected[k] > 0 for k in IDENTITIES)
            and all(type(expected[k]) is str and re.fullmatch("[0-9a-f]{40}", expected[k])
                    for k in REVISIONS)
            and type(expected["repository"]) is str
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", expected["repository"])
            and all(p not in (".", "..") for p in expected["repository"].split("/"))
            and type(expected["layout_profile"]) is str
            and re.fullmatch("[a-z0-9-]{1,32}", expected["layout_profile"]),
            "invalid expected identity")


def storage_url(url: str) -> str:
    # GitHub Actions supplies a short-lived storage URL from the API. Only
    # known HTTPS storage domains are admitted; never follow another redirect.
    require(type(url) is str and not any(c.isspace() or ord(c) < 32 for c in url),
            "invalid storage redirect")
    p = urlsplit(url)
    host = p.hostname or ""
    require(p.scheme == "https" and p.port in (None, 443)
            and p.username is None and p.password is None and not p.fragment
            and (re.fullmatch(r"[a-z0-9]{3,24}\.blob\.core\.windows\.net", host)
                 or re.fullmatch(r"[a-z0-9-]+\.actions\.githubusercontent\.com", host)),
            "unexpected artifact storage origin")
    return url


def read_response(response, limit: int) -> bytes:
    with response:
        require(response.status == 200, "unexpected evidence response status")
        data = response.read(limit + 1)
    require(0 < len(data) <= limit, "evidence download size limit")
    return data


class GitHubEvidenceReader:
    def __init__(self, repository: str, token: str):
        require(type(token) is str and bool(token) and token == token.strip()
                and not any(ord(c) < 33 or ord(c) > 126 for c in token),
                "read-only GitHub token required")
        require(type(repository) is str and re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            and all(p not in (".", "..") for p in repository.split("/")),
            "invalid repository")
        self._root = "https://api.github.com/repos/" + repository
        self._headers = {"Authorization": "Bearer " + token,
                         "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28",
                         "User-Agent": "Karen-calibration-qualification"}
        self._opener = build_opener(ProxyHandler({}), NoRedirects())

    def _get(self, path: str, *, limit: int, download: bool = False) -> bytes:
        # Only internally constructed relative API routes are used.
        require(path.startswith("/") and not path.startswith("//"), "invalid API route")
        request = Request(self._root + path, headers=self._headers, method="GET")
        try:
            response = self._opener.open(request, timeout=TIMEOUT_SECONDS)
        except HTTPError as error:
            with error:
                require(download and error.code == 302, "evidence API request rejected")
                location = storage_url(error.headers.get("Location"))
            # No Authorization, cookies, API headers or proxy credentials on
            # the storage request. NoRedirects also rejects a second hop.
            response = self._opener.open(Request(
                location, headers={"User-Agent": "Karen-calibration-qualification"},
                method="GET"), timeout=TIMEOUT_SECONDS)
        return read_response(response, limit)

    def metadata(self, path: str) -> dict:
        return object_json(self._get(path, limit=MAX_METADATA))

    def upload_log(self, job_id: int) -> bytes:
        return self._get(f"/actions/jobs/{job_id}/logs", limit=MAX_LOG, download=True)

    def archive(self, artifact_id: int) -> bytes:
        return self._get(f"/actions/artifacts/{artifact_id}/zip", limit=MAX_ARCHIVE, download=True)


def verify_upload_log(raw: bytes, profile: str, artifact_id: int) -> None:
    require(type(raw) is bytes and 0 < len(raw) <= MAX_LOG, "upload log size limit")
    # Require one exact finalized upload receipt, not a mention of an ID or
    # the artifact name in shell source/output. The offline verifier checks
    # the successful step and its timestamp independently.
    pattern = (r"(?m)^\S+\s+Artifact docling-calibration-handoff-"
               + re.escape(profile) + r"\.zip successfully finalized\. Artifact ID ([0-9]+)\s*$")
    ids = re.findall(pattern, raw.decode("utf-8"))
    require(ids == [str(artifact_id)], "missing, ambiguous or mismatched upload receipt")


def retrieve(expected: dict, reader: GitHubEvidenceReader) -> tuple[bytes, dict]:
    checked_expectation(expected)
    e = expected
    run = reader.metadata(f"/actions/runs/{e['run_id']}")
    require(run.get("id") == e["run_id"] and run.get("run_attempt") == e["run_attempt"]
            and run.get("head_sha") == e["head_sha"]
            and run.get("path") == ".github/workflows/docling-fixture-proof.yml"
            and run.get("event") == "pull_request"
            and run.get("status") == "completed" and run.get("conclusion") == "success",
            "producer run not eligible")
    for name in ("repository", "head_repository"):
        require(run[name].get("id") == e["repository_id"]
                and run[name].get("full_name") == e["repository"], "foreign producer repository")
    jobs = reader.metadata(f"/actions/runs/{e['run_id']}/attempts/{e['run_attempt']}/jobs?per_page=100")
    require(type(jobs.get("jobs")) is list and jobs.get("total_count") == len(jobs["jobs"]),
            "incomplete producer job inventory")
    matches = [job for job in jobs["jobs"] if job.get("id") == e["job_id"]]
    require(len(matches) == 1, "producer job missing or ambiguous")
    job = matches[0]
    require(job.get("run_id") == e["run_id"] and job.get("run_attempt") == e["run_attempt"]
            and job.get("head_sha") == e["head_sha"] and job.get("status") == "completed"
            and job.get("conclusion") == "success", "producer job not eligible")
    verify_upload_log(reader.upload_log(e["job_id"]), e["layout_profile"], e["artifact_id"])
    artifact = reader.metadata(f"/actions/artifacts/{e['artifact_id']}")
    require(artifact.get("id") == e["artifact_id"] and artifact.get("expired") is False
            and artifact.get("name") == "docling-calibration-handoff-" + e["layout_profile"]
            and artifact["workflow_run"].get("id") == e["run_id"]
            and artifact["workflow_run"].get("head_sha") == e["head_sha"]
            and artifact["workflow_run"].get("repository_id") == e["repository_id"]
            and artifact["workflow_run"].get("head_repository_id") == e["repository_id"],
            "foreign producer artifact")
    reviewed = reader.metadata(f"/git/commits/{e['head_sha']}")
    checkout = reader.metadata(f"/git/commits/{e['checkout_sha']}")
    require(reviewed.get("sha") == e["head_sha"] and checkout.get("sha") == e["checkout_sha"]
            and reviewed["tree"]["sha"] == checkout["tree"]["sha"]
            and [p["sha"] for p in checkout["parents"]] == [e["base_sha"], e["head_sha"]],
            "unreviewed checkout tree")
    archive = reader.archive(e["artifact_id"])
    require(type(archive) is bytes and 0 < len(archive) <= MAX_ARCHIVE
            and artifact.get("size_in_bytes") == len(archive)
            and artifact.get("digest") == "sha256:" + hashlib.sha256(archive).hexdigest(),
            "archive identity mismatch")
    # Fence a rerun that started during retrieval. The offline verifier checks
    # the full PR, job, steps, ZIP, canonical source and model revision contract.
    require(reader.metadata(f"/actions/runs/{e['run_id']}") == run,
            "producer run changed during retrieval")
    return archive, {"run": run, "job": job, "artifact": artifact,
                     "reviewed_commit": reviewed, "checkout_commit": checkout}


def write_bundle(destination: Path, expected: dict, metadata: dict, archive: bytes) -> None:
    # Refuse preexisting directories and files, including symlinks.
    destination.mkdir(mode=0o700, exist_ok=False)
    try:
        for name, data in (
            ("expected.json", json.dumps(expected, sort_keys=True, allow_nan=False).encode()),
            ("metadata.json", json.dumps(metadata, sort_keys=True, allow_nan=False).encode()),
            ("artifact.zip", archive),
        ):
            fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
    except BaseException:
        shutil.rmtree(destination)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.expected.open("rb") as stream:
            raw = stream.read(MAX_METADATA + 1)
        require(0 < len(raw) <= MAX_METADATA, "expectation size limit")
        expected = object_json(raw)
        checked_expectation(expected)
        reader = GitHubEvidenceReader(expected["repository"], os.environ.get("GH_TOKEN", ""))
        archive, metadata = retrieve(expected, reader)
        write_bundle(args.destination, expected, metadata, archive)
    except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError, URLError,
            RecursionError):
        # Never emit signed storage URLs, credentials, metadata or raw logs.
        print(json.dumps({"status": "retrieval_rejected", "execution_authorized": False}))
        return 1
    print(json.dumps({"status": "retrieved_pending_offline_verification",
                      "artifact_id": expected["artifact_id"],
                      "archive_sha256": hashlib.sha256(archive).hexdigest(),
                      "execution_authorized": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
