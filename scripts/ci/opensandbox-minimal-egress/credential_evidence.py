"""Fail-closed publication of disposable network lab evidence."""
import os
import re
import sys
from pathlib import Path


def publish(source: Path, destination: Path, token: str, *retired: str) -> int:
    tokens = (token, *retired)
    if any(not re.fullmatch(r"[0-9a-f]{64}", item) for item in tokens):
        raise ValueError("invalid fixture credential")
    secrets = tuple(item.encode("ascii") for item in tokens)
    status_path = destination / "credential-evidence-status.txt"
    if source.is_symlink() or destination.is_symlink() or not source.is_dir() or not destination.is_dir():
        raise ValueError("invalid evidence root")
    if status_path.exists() or status_path.is_symlink():
        raise ValueError("reserved status destination collision")
    files = []
    leaked = False
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("unsupported evidence entry")
        relative = path.relative_to(source)
        if relative.parts[0] == status_path.name:
            raise ValueError("reserved evidence path")
        if any(item in str(relative) for item in tokens):
            raise ValueError("credential in evidence path")
        if path.is_file():
            payload = path.read_bytes()
            for secret in secrets:
                leaked |= secret in payload
                payload = payload.replace(secret, b"[REDACTED]")
            files.append((relative, payload))
    # Validate every destination before copying any files.
    for relative, _ in files:
        target = destination / relative
        if target.exists() or target.is_symlink():
            raise ValueError("evidence destination collision")
        for parent in target.parents:
            if parent == destination:
                break
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise ValueError("unsupported destination")
    for relative, payload in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(payload)
    status = "rejected_redacted" if leaked else "clean"
    with status_path.open("x") as stream:
        stream.write(status + "\n")
    print("credential_evidence_" + status)
    return int(leaked)


if __name__ == "__main__":
    try:
        retired = os.environ.get("KWS_RETIRED_TOKEN", "")
        sys.exit(publish(Path(sys.argv[1]), Path(sys.argv[2]), os.environ["OPENSANDBOX_EGRESS_TOKEN"], *((retired,) if retired else ())))
    except Exception:
        # Never print exception details that might include a secret path.
        print("credential_evidence_publication_failed", file=sys.stderr)
        sys.exit(1)
