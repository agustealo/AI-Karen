"""Fail-closed publication of disposable network lab evidence."""
import os
import re
import sys
from pathlib import Path


def publish(source: Path, destination: Path, token: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("invalid fixture credential")
    secret = token.encode("ascii")
    files = []
    leaked = False
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("unsupported evidence entry")
        relative = path.relative_to(source)
        if token in str(relative):
            raise ValueError("credential in evidence path")
        if path.is_file():
            payload = path.read_bytes()
            leaked |= secret in payload
            files.append((relative, payload.replace(secret, b"[REDACTED]")))
    # Validate every destination before copying any files.
    for relative, _ in files:
        target = destination / relative
        if target.exists() or target.is_symlink():
            raise ValueError("evidence destination collision")
        for parent in target.parents:
            if parent == destination:
                break
            if parent.is_symlink():
                raise ValueError("unsupported destination")
    for relative, payload in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(payload)
    status = "rejected_redacted" if leaked else "clean"
    with (destination / "credential-evidence-status.txt").open("x") as stream:
        stream.write(status + "\n")
    print("credential_evidence_" + status)
    return int(leaked)


if __name__ == "__main__":
    try:
        sys.exit(publish(Path(sys.argv[1]), Path(sys.argv[2]), os.environ["OPENSANDBOX_EGRESS_TOKEN"]))
    except Exception:
        # Never print exception details that might include a secret path.
        print("credential_evidence_publication_failed", file=sys.stderr)
        sys.exit(1)
