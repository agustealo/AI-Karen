"""Installation-owned checkpoint integrity primitives.

The digest uses the existing ML registry path/size/file-SHA256 format, except
HF transfer bookkeeping is excluded as it is not a model artifact. Neither
the digest nor the local publication receipt is a publisher signature.
"""
from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from ai_karen_engine.core.model_runtime.model_download_publication_recovery import MARKER_NAME

ARTIFACT_DIGEST_SCHEMA = "sha256-path-size-file-sha256-v1"
Fingerprint = tuple[tuple[str, int, int, int, int, int, int, int], ...]


class CheckpointIntegrityError(ValueError):
    """An installation cannot safely be bound to its recorded checkpoint."""


@dataclass(frozen=True)
class ArtifactObservation:
    sha256: str
    fingerprint: Fingerprint


@dataclass(frozen=True)
class VerifiedCheckpoint:
    repository_id: str
    revision: str
    download_method: str
    provenance: str
    observation: ArtifactObservation
    install_path: Path
    registry_path: Path
    registry_root: Path
    registry_fingerprint: tuple[str, int, int, int, int, int, int, int]
    receipt_sha256: str


def _stat_entry(relative: str, info: os.stat_result) -> tuple[str, int, int, int, int, int, int, int]:
    return (
        relative, info.st_mode, info.st_dev, info.st_ino, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns, info.st_nlink,
    )


def registry_fingerprint(path: Path) -> tuple[str, int, int, int, int, int, int, int]:
    """Cheap identity of the canonical installation ledger, not model bytes."""
    path = path.absolute()
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
    ):
        raise CheckpointIntegrityError("Installation ledger path is not canonical")
    return _stat_entry(".", info)


def snapshot_fingerprint(root: Path) -> Fingerprint:
    """Observe file identities without reading weights; reject ambiguous trees."""
    root = root.absolute()
    if root.resolve(strict=True) != root or not root.is_dir():
        raise CheckpointIntegrityError("Model snapshot path is not a canonical directory")
    entries = [_stat_entry(".", root.lstat())]

    def raise_error(error: OSError) -> None:
        raise error

    for directory, directories, files in os.walk(root, followlinks=False, onerror=raise_error):
        for name in directories + files:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            info = path.lstat()
            if any(char in relative for char in ("\t", "\n", "\r", "\\")):
                raise CheckpointIntegrityError("Ambiguous artifact filename")
            if relative == MARKER_NAME:
                raise CheckpointIntegrityError("Model publication is not finalized")
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise CheckpointIntegrityError("Model artifact is not a regular file or directory")
            if relative == ".cache/huggingface" and stat.S_ISDIR(info.st_mode):
                directories.remove(name)
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise CheckpointIntegrityError("Model artifact has external hard-link aliases")
            entries.append(_stat_entry(relative, info))
    return tuple(sorted(entries))


def observe_snapshot(root: Path) -> ArtifactObservation:
    """Hash a stable regular-file snapshot at a load/installation boundary."""
    before = snapshot_fingerprint(root)
    digest = hashlib.sha256()
    count = 0
    for entry in before:
        relative, mode, _, _, size, _, _, _ = entry
        if not stat.S_ISREG(mode):
            continue
        file_digest = hashlib.sha256()
        fd = os.open(root / relative, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if _stat_entry(relative, os.fstat(stream.fileno())) != entry:
                raise CheckpointIntegrityError("Model artifact changed before hashing")
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                file_digest.update(chunk)
            if _stat_entry(relative, os.fstat(stream.fileno())) != entry:
                raise CheckpointIntegrityError("Model artifact changed during hashing")
        digest.update(f"{relative}\t{size}\t{file_digest.hexdigest()}\n".encode("utf-8"))
        count += 1
    if not count or snapshot_fingerprint(root) != before:
        raise CheckpointIntegrityError("Model snapshot changed or is empty")
    return ArtifactObservation(digest.hexdigest(), before)
