"""Private, local candidate capture of the canonical API contract.

A snapshot records observed declarations, not a released V1 baseline,
authorization proof, or signed provenance. Never serves or uploads data.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from fastapi import FastAPI

from ai_karen_engine.server.route_inventory import build_inventory, has_contract_conflicts


_FORMAT = 1


def _encode(value: Any) -> bytes:
    """Deterministic snapshot serialization; preserve all document content."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _validate_labels(revision: str, profile: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Declare a full lowercase Git commit SHA")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", profile):
        raise ValueError("Use a non-sensitive profile label, not configuration data")


def capture_candidate(app: FastAPI, *, revision: str, profile: str) -> dict[str, Any]:
    """Capture exactly one configured app's declarations without lifespan."""
    _validate_labels(revision, profile)
    # Normal FastAPI caches its generated schema. Fail if a custom generator
    # returns changing declarations during the census, rather than pairing
    # different documents. Keep the capture independent of census format.
    spec = app.openapi()
    document_digest = _digest(spec)
    report = build_inventory(app)
    if _digest(app.openapi()) != document_digest or _digest(spec) != document_digest:
        raise ValueError("OpenAPI changed during candidate capture")
    if report.get("openapi_sha256", document_digest) != document_digest:
        raise ValueError("Census and OpenAPI fingerprints disagree")

    payload = {
        "format_version": _FORMAT,
        "classification": "internal_observed_candidate",
        "provenance": {
            "declared_revision": revision,
            "declared_profile": profile,
            "revision_attestation": "operator_declared_not_verified",
            "generator_versions": {
                name: version(name) for name in ("fastapi", "pydantic", "starlette")
            },
            "lifespan_executed": False,
        },
        "openapi_sha256": document_digest,
        "census_has_conflicts": has_contract_conflicts(report),
        "openapi": spec,
        "mounted_inventory": report,
    }
    # Freeze a JSON copy so subsequent app.openapi() mutations cannot change
    # the returned evidence after its digest was calculated.
    payload = json.loads(_encode(payload))
    return {"payload": payload, "payload_sha256": _digest(payload)}


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key in candidate")
        result[key] = value
    return result


def _observed_conflicts(report: dict[str, Any]) -> bool:
    """Recheck the recorded census with explicit version compatibility.

    Version 1 predates reference integrity fields; do not reinterpret their
    absence as new reference-integrity proof.
    """
    format_version = report.get("inventory_format_version", 1)
    if format_version not in (1, 2):
        raise ValueError("Unsupported mounted census format")
    required = (
        "matcher_collisions", "duplicate_operation_ids",
        "ambiguous_or_missing_schema_routes", "unexpanded_boundaries",
    )
    if format_version == 2:
        required += ("unresolved_reference_routes", "unresolved_reference_components")
    if any(not isinstance(report.get(key), list) for key in required):
        raise ValueError("Incomplete mounted census")
    # The current census authority can accept a historical observation by
    # supplying only the fields that did not exist in version 1.
    normalized = dict(report)
    if format_version == 1:
        normalized.setdefault("unresolved_reference_routes", [])
        normalized.setdefault("unresolved_reference_components", [])
    return has_contract_conflicts(normalized) or any(normalized[key] for key in required)


def verify_candidate(bundle: Any) -> dict[str, Any]:
    """Verify internal consistency, never authenticity or release approval."""
    if not isinstance(bundle, dict) or set(bundle) != {"payload", "payload_sha256"}:
        raise ValueError("Invalid candidate envelope")
    payload = bundle["payload"]
    if not isinstance(payload, dict) or bundle["payload_sha256"] != _digest(payload):
        raise ValueError("Candidate integrity mismatch")
    if (payload.get("format_version") != _FORMAT
            or payload.get("classification") != "internal_observed_candidate"):
        raise ValueError("Unsupported candidate format or classification")
    provenance = payload.get("provenance")
    if not isinstance(provenance, dict):
        raise ValueError("Missing candidate provenance")
    _validate_labels(provenance.get("declared_revision", ""), provenance.get("declared_profile", ""))
    if (provenance.get("revision_attestation") != "operator_declared_not_verified"
            or provenance.get("lifespan_executed") is not False):
        raise ValueError("Invalid candidate provenance claims")
    spec, report = payload.get("openapi"), payload.get("mounted_inventory")
    if not isinstance(spec, dict) or not isinstance(report, dict):
        raise ValueError("Missing OpenAPI or mounted census")
    if not isinstance(spec.get("openapi"), str) or not isinstance(spec.get("paths"), dict):
        raise ValueError("Invalid OpenAPI document")
    if payload.get("openapi_sha256") != _digest(spec):
        raise ValueError("OpenAPI digest mismatch")
    if report.get("openapi_sha256", payload["openapi_sha256"]) != payload["openapi_sha256"]:
        raise ValueError("Census document digest mismatch")
    if payload.get("census_has_conflicts") is not _observed_conflicts(report):
        raise ValueError("Census conflict verdict mismatch")
    return payload


def write_candidate(path: Path, bundle: dict[str, Any]) -> None:
    """Exclusive local write into an operator-owned private POSIX directory."""
    verify_candidate(bundle)
    if os.name != "posix":
        raise ValueError("Private candidate capture requires POSIX permissions")
    # Open the parent directory itself; use a directory FD for the write to
    # avoid a parent-directory substitution between the check and creation.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Candidate directory must be owned by you and private (0700)")
        data = _encode(bundle) + b"\n"
        fd = os.open(
            path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=directory,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            os.unlink(path.name, dir_fd=directory)
            raise
        os.fsync(directory)
    finally:
        os.close(directory)


def read_candidate(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        return verify_candidate(json.load(stream, object_pairs_hook=_reject_duplicate_keys))


def _summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Only safe operational metadata, never document values or paths."""
    return {
        "classification": "internal_observed_candidate",
        "openapi_sha256": payload["openapi_sha256"],
        "census_has_conflicts": payload["census_has_conflicts"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="Capture a private observed candidate")
    capture.add_argument("--revision", required=True)
    capture.add_argument("--profile", required=True)
    capture.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser("verify", help="Check internal candidate integrity")
    verify.add_argument("candidate", type=Path)
    compare = commands.add_parser("compare", help="Compare exact document digests, not compatibility")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "capture":
            _validate_labels(args.revision, args.profile)
            if os.getenv("KARI_DEFER_ROUTER_WIRING", "false").lower() in {"true", "yes"}:
                raise ValueError("Deferred router wiring is not supported")
            from ai_karen_engine.app import create_app

            bundle = capture_candidate(create_app(), revision=args.revision, profile=args.profile)
            write_candidate(args.output, bundle)
            payload = verify_candidate(bundle)
            print(json.dumps(_summary(payload), sort_keys=True))
            # Retain the private observation for investigation, but do not
            # signal a clean contract when the mounted census found conflicts.
            return int(payload["census_has_conflicts"])
        if args.command == "verify":
            payload = read_candidate(args.candidate)
            print(json.dumps(_summary(payload), sort_keys=True))
            return 0
        before, after = read_candidate(args.before), read_candidate(args.after)
        if before["provenance"]["declared_profile"] != after["provenance"]["declared_profile"]:
            raise ValueError("Candidate profiles differ")
        changed = before["openapi_sha256"] != after["openapi_sha256"]
        inventory_changed = before["mounted_inventory"] != after["mounted_inventory"]
        generator_changed = (before["provenance"]["generator_versions"]
                             != after["provenance"]["generator_versions"])
        print(json.dumps({
            "document_changed": changed,
            "mounted_inventory_changed": inventory_changed,
            "generator_versions_changed": generator_changed,
            "before_census_has_conflicts": before["census_has_conflicts"],
            "after_census_has_conflicts": after["census_has_conflicts"],
            "compatibility_assessed": False,
        }, sort_keys=True))
        return int(changed or inventory_changed or generator_changed
                   or before["census_has_conflicts"] or after["census_has_conflicts"])
    except (ValueError, OSError, TypeError, KeyError):
        # Exception text may contain local paths or document values.
        parser.exit(2, "Candidate operation failed: invalid input, integrity, or private file requirements.\n")


if __name__ == "__main__":
    raise SystemExit(main())
