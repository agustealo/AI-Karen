"""
Model Orchestrator Service.

Production-oriented model registry + download/remove workflows used by
`ai_karen_engine.api_routes.models.model_orchestrator`.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import uuid
import shutil
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from ai_karen_engine.config.model_download import (
    LEGACY_PROVIDER_REGISTRY_PATH,
    legacy_registry_write_paths,
    registry_paths_alias,
    load_model_download_settings,
    resolve_download_registry_path,
)
from ai_karen_engine.core.model_runtime.model_artifact_identity import (
    ARTIFACT_DIGEST_SCHEMA,
    CheckpointIntegrityError,
    VerifiedCheckpoint,
    observe_snapshot,
    registry_fingerprint,
)
from ai_karen_engine.core.model_runtime.model_download_publication_recovery import (
    JOURNAL_SCHEMA_VERSION,
    REGISTRY_PROVENANCE_KEY,
)

logger = logging.getLogger(__name__)


# Error codes consumed by API routes.
E_NET = "E_NET"
E_DISK = "E_DISK"
E_PERM = "E_PERM"
E_LICENSE = "E_LICENSE"
E_VERIFY = "E_VERIFY"
E_SCHEMA = "E_SCHEMA"
E_COMPAT = "E_COMPAT"
E_QUOTA = "E_QUOTA"
E_NOT_FOUND = "E_NOT_FOUND"
E_INVALID = "E_INVALID"


class ModelOrchestratorError(Exception):
    """Domain error carrying a stable error code and optional details."""

    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


@dataclass
class ModelSummary:
    model_id: str
    last_modified: Optional[datetime] = None
    likes: Optional[int] = None
    downloads: Optional[int] = None
    storage_key: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    total_size: Optional[int] = None
    description: Optional[str] = None


@dataclass
class ModelInfo:
    model_id: str
    owner: str
    repository: str
    storage_key: str
    files: List[Dict[str, Union[str, int]]] = field(default_factory=list)
    total_size: int = 0
    last_modified: Optional[datetime] = None
    downloads: Optional[int] = None
    likes: Optional[int] = None
    tags: List[str] = field(default_factory=list)
    license: Optional[str] = None
    gated: bool = False
    description: Optional[str] = None
    revision: Optional[str] = None


@dataclass
class DownloadRequest:
    model_id: str
    revision: Optional[str] = None
    include_patterns: Optional[List[str]] = None
    exclude_patterns: Optional[List[str]] = None
    pin: bool = False
    force_redownload: bool = False
    download_method: str = "hf_hub"
    storage_key: Optional[str] = None


@dataclass
class DownloadResult:
    model_id: str
    install_path: str
    total_size: int
    files_downloaded: int
    duration_seconds: float
    status: str
    error_message: Optional[str] = None


@dataclass
class MigrationResult:
    status: str
    migrated_count: int = 0
    errors: List[str] = field(default_factory=list)
    backup_path: Optional[str] = None


@dataclass
class EnsureResult:
    status: str
    model_id: Optional[str] = None
    message: Optional[str] = None


@dataclass
class GCResult:
    status: str
    reclaimed_bytes: int = 0
    removed_models: List[str] = field(default_factory=list)


@dataclass
class RemoveResult:
    model_id: str
    deleted_artifacts: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class ModelOrchestratorService:
    """Model lifecycle orchestration with persisted registry."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config: Dict[str, Any] = config or {}
        self.models_root = self._resolve_models_root(Path(self.config.get("models_root", "models")))
        self.registry_path = self._resolve_registry_path(self.config.get("registry_path"))
        self._registry_lock = asyncio.Lock()
        self._registry: Dict[str, Dict[str, Any]] = self._load_registry()
        logger.info(
            "ModelOrchestratorService initialized",
            extra={
                "models_root": str(self.models_root),
                "registry_path": str(self.registry_path),
                "registry_entries": len(self._registry),
            },
        )

    def initialize(self, config: Dict[str, Any]) -> None:
        """Backwards-compatible sync initializer."""
        self.config.update(config or {})

    def _resolve_models_root(self, configured_root: Path) -> Path:
        root = configured_root if configured_root.is_absolute() else Path.cwd() / configured_root
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _resolve_registry_path(self, configured_path: Optional[str]) -> Path:
        if configured_path:
            registry = Path(configured_path)
        else:
            registry = self.models_root / "orchestrator_registry.json"
        if not registry.is_absolute():
            registry = Path.cwd() / registry
        self._assert_installation_registry_path(registry)
        registry.parent.mkdir(parents=True, exist_ok=True)
        return registry

    @staticmethod
    def _assert_installation_registry_path(path: Path) -> None:
        if any(registry_paths_alias(path, target) for target in
               legacy_registry_write_paths(LEGACY_PROVIDER_REGISTRY_PATH)):
            raise ModelOrchestratorError(
                E_SCHEMA, "Legacy provider cache cannot be an installation registry",
            )

    def _load_registry(self) -> Dict[str, Dict[str, Any]]:
        if not self.registry_path.exists():
            return {}
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ModelOrchestratorError(
                E_SCHEMA,
                "Failed to parse orchestrator registry",
                {"registry_path": str(self.registry_path), "error": str(exc)},
            ) from exc

        # A provider registration snapshot is not installation evidence.
        # Preserve the old file until a governed installation publication occurs.
        # A mixed or malformed file needs recovery, never a silent partial import.
        if not isinstance(raw, (dict, list)):
            raise ModelOrchestratorError(E_SCHEMA, "Invalid installation registry container")
        records = list(raw.values()) if isinstance(raw, dict) else raw
        if any(not isinstance(entry, dict) for entry in records):
            raise ModelOrchestratorError(E_SCHEMA, "Invalid installation registry record")

        provider_records = [entry for entry in records if "provider_class" in entry]
        if provider_records:
            if len(provider_records) == len(records) and all(
                isinstance(entry.get("name"), str) and entry["name"].strip()
                and isinstance(entry.get("provider_class"), str) and entry["provider_class"].strip()
                and entry.keys() <= {
                    "name", "provider_class", "description", "supports_streaming",
                    "supports_embeddings", "requires_api_key", "default_model",
                    "health_status", "last_health_check", "error_message",
                }
                for entry in provider_records
            ):
                logger.warning("Ignoring historical provider-only snapshot as installation evidence")
                return {}
            raise ModelOrchestratorError(
                E_SCHEMA, "Mixed or ambiguous provider and installation registry; recovery required",
            )

        converted: Dict[str, Dict[str, Any]] = {}
        entries = raw.items() if isinstance(raw, dict) else (
            (entry.get("model_id") or entry.get("name"), entry) for entry in raw
        )
        for model_id, entry in entries:
            declared_id = entry.get("model_id")
            if (
                not isinstance(model_id, str) or not model_id.strip()
                or model_id in converted
                or (declared_id is not None and declared_id != model_id)
                or not isinstance(entry.get("install_path"), str) or not entry["install_path"].strip()
            ):
                raise ModelOrchestratorError(
                    E_SCHEMA, "Ambiguous installation record; recovery required",
                )
            converted[model_id] = dict(entry)
        return converted

    def _write_registry_unlocked(self, registry: Mapping[str, Mapping[str, Any]]) -> None:
        """Durably replace the registry file without exposing a partial candidate."""
        self._assert_installation_registry_path(self.registry_path)
        payload = json.dumps(registry, indent=2, default=self._json_default)
        tmp = self.registry_path.with_name(
            f".{self.registry_path.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        canonical_replaced = False
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.registry_path)
            canonical_replaced = True
            self._fsync_registry_directory()
        except OSError as exc:
            raise ModelOrchestratorError(
                E_DISK,
                "Failed to persist model registry",
                {
                    "registry_path": str(self.registry_path),
                    "error": str(exc),
                    "canonical_replaced": canonical_replaced,
                },
            ) from exc
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    logger.warning("Failed to clean temporary model registry file: %s", tmp)

    def _fsync_registry_directory(self) -> None:
        """Persist the registry rename on POSIX filesystems.

        Windows does not support opening a directory with ``os.open`` using the
        same portable contract. The registry file itself is still flushed before
        the atomic replace there.
        """
        if os.name == "nt":
            return
        directory_fd = os.open(self.registry_path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    async def _persist_registry(self) -> None:
        async with self._registry_lock:
            self._write_registry_unlocked(self._registry)

    async def snapshot_registry_entry(self, model_id: str) -> Optional[Dict[str, Any]]:
        """Read current durable state, including publications by other workers."""
        async with self._registry_lock:
            self._registry = self._load_registry()
            entry = self._registry.get(model_id)
            return copy.deepcopy(entry) if entry is not None else None

    async def replace_registry_entry(
        self,
        model_id: str,
        entry: Optional[Mapping[str, Any]],
    ) -> None:
        """Durably replace one entry; canonical shared writers hold publication_guard."""
        async with self._registry_lock:
            # Reload inside the worker's cross-process publication fence rather
            # than replacing the ledger with this instance's stale snapshot.
            self._registry = self._load_registry()
            candidate = copy.deepcopy(self._registry)
            if entry is None:
                candidate.pop(model_id, None)
            else:
                candidate[model_id] = copy.deepcopy(dict(entry))
            try:
                self._write_registry_unlocked(candidate)
            except ModelOrchestratorError as exc:
                if exc.details.get("canonical_replaced"):
                    # The rename reached the canonical path before directory
                    # durability failed. Keep in-memory truth aligned with the
                    # path the process can now observe so publication
                    # compensation can restore the previous entry safely.
                    self._registry = candidate
                raise
            self._registry = candidate

    @staticmethod
    def _configured_checkpoint_authority() -> tuple[Path, Path]:
        settings = load_model_download_settings()
        root = Path(str(settings.get("models_root") or os.getenv("KAREN_MODELS_ROOT") or "models")).absolute()
        return root, resolve_download_registry_path(settings)

    @classmethod
    def verify_local_checkpoint(cls, model_name: str) -> VerifiedCheckpoint | None:
        """Select the current verified installation from the configured authority.

        A current installation receipt takes precedence over directory sorting
        and unmanaged aliases. Legacy entries have no trusted digest. A
        registered digest-bearing installation that fails verification is an
        integrity failure, not permission to silently load an older directory.
        Short names resolve only through an unambiguous canonical catalog entry.
        """
        repository_id = model_name
        if "/" not in model_name:
            from ai_karen_engine.config.config_asset_loaders import load_model_download_recommendations

            candidates = {
                item["model_id"]
                for item in load_model_download_recommendations().get("recommendations", [])
                if isinstance(item, dict)
                and isinstance(item.get("model_id"), str)
                and item["model_id"].rsplit("/", 1)[-1] == model_name
            }
            if len(candidates) != 1:
                return None
            repository_id = candidates.pop()
        root, registry_path = cls._configured_checkpoint_authority()
        if not registry_path.exists() and not registry_path.is_symlink():
            return None
        before = registry_fingerprint(registry_path)
        owner = cls({"models_root": str(root), "registry_path": str(registry_path)})
        entry = owner._load_registry().get(repository_id)
        if registry_fingerprint(registry_path) != before:
            raise CheckpointIntegrityError("Installation ledger changed during model selection")
        if entry is None or "artifact_sha256" not in entry:
            return None
        source = Path(entry["install_path"])
        checkpoint = owner.verify_checkpoint(repository_id, source)
        if checkpoint is None or checkpoint.registry_fingerprint != before:
            raise CheckpointIntegrityError("Selected installation changed during verification")
        return checkpoint

    def verify_checkpoint(self, repository_id: str, source: Path) -> VerifiedCheckpoint | None:
        """Verify the exact current installation, not an arbitrary SHA-shaped folder."""
        if not self.registry_path.exists():
            return None
        ledger_before = registry_fingerprint(self.registry_path)
        entry = self._load_registry().get(repository_id)
        source = source.absolute()
        if entry is None or entry.get("install_path") != str(source):
            return None
        # Legacy records remain discoverable but do not acquire retroactive proof.
        if "artifact_sha256" not in entry:
            return None
        owner, repo = self._split_model_id(repository_id)
        revision = entry.get("revision")
        digest = entry.get("artifact_sha256")
        storage_key = entry.get("storage_key")
        method = entry.get("download_method")
        if (
            entry.get("model_id") != repository_id
            or entry.get("owner") != owner
            or entry.get("repository") != repo
            or not isinstance(revision, str)
            or re.fullmatch(r"[0-9a-f]{40}", revision) is None
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or entry.get("artifact_digest_schema") != ARTIFACT_DIGEST_SCHEMA
            or storage_key not in {"transformers", "embeddings"}
            or method not in {"hf_hub", "direct_https"}
        ):
            raise CheckpointIntegrityError("Installation checkpoint record is invalid")
        if any(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", part) is None for part in (owner, repo)):
            raise CheckpointIntegrityError("Installation repository is invalid")
        slot = self.models_root.absolute() / storage_key / f"{owner}--{repo}"
        if not source.is_relative_to(slot) or source == slot:
            raise CheckpointIntegrityError("Installation path escapes repository namespace")
        if source.resolve(strict=True) != source:
            raise CheckpointIntegrityError("Installation path contains a symlink")
        if re.fullmatch(r"[a-fA-F0-9]{40}", source.name) and source.name != revision:
            raise CheckpointIntegrityError("Installation path and declared revision disagree")
        publication = entry.get(REGISTRY_PROVENANCE_KEY)
        provenance = "pinned_transport_observed"
        if publication is not None:
            try:
                valid_publication = (
                    isinstance(publication, Mapping)
                    and publication.get("schema_version") == JOURNAL_SCHEMA_VERSION
                    and uuid.UUID(publication["publication_id"]).int != 0
                    and isinstance(publication.get("job_id"), str)
                    and bool(publication["job_id"].strip())
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                valid_publication = False
            if not valid_publication:
                raise CheckpointIntegrityError("Installation publication receipt is invalid")
            provenance = "governed_installation"
        observed = observe_snapshot(source)
        if observed.sha256 != digest:
            raise CheckpointIntegrityError("Installed model artifact digest mismatch")
        # A concurrent publication/removal must not substitute a different receipt
        # while the weight files are being observed.
        if (
            self._load_registry().get(repository_id) != entry
            or registry_fingerprint(self.registry_path) != ledger_before
        ):
            raise CheckpointIntegrityError("Installation receipt changed during verification")
        return VerifiedCheckpoint(
            repository_id, revision, method, provenance, observed, source,
            self.registry_path.absolute(), self.models_root.absolute(),
            ledger_before, self._checkpoint_receipt_sha256(entry),
        )

    @staticmethod
    def _checkpoint_receipt_sha256(entry: Mapping[str, Any]) -> str:
        # Canonical local receipt equality, not a signature. Includes the
        # publication identity, so even a byte-identical reinstall is distinct.
        payload = json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def revalidate_checkpoint_receipt(cls, checkpoint: VerifiedCheckpoint) -> VerifiedCheckpoint:
        """Recheck ledger identity; parse only on change, never hash model weights.

        Unrelated ledger updates may continue if the exact selected receipt
        survives unchanged. Detach, replacement or malformed state fails closed.
        """
        try:
            root, registry_path = cls._configured_checkpoint_authority()
            if (root, registry_path) != (checkpoint.registry_root, checkpoint.registry_path):
                raise CheckpointIntegrityError("Configured installation authority changed; reload required")
            current = registry_fingerprint(checkpoint.registry_path)
            if current == checkpoint.registry_fingerprint:
                return checkpoint
            owner = cls({
                "models_root": str(checkpoint.registry_root),
                "registry_path": str(checkpoint.registry_path),
            })
            entry = owner._load_registry().get(checkpoint.repository_id)
            if (
                entry is None
                or cls._checkpoint_receipt_sha256(entry) != checkpoint.receipt_sha256
                or registry_fingerprint(checkpoint.registry_path) != current
            ):
                raise CheckpointIntegrityError("Installation receipt changed; reload required")
            return replace(checkpoint, registry_fingerprint=current)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, ModelOrchestratorError) as exc:
            raise CheckpointIntegrityError("Installation receipt no longer verifiable") from exc

    @staticmethod
    def _json_default(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.isoformat()
        raise TypeError(f"Unserializable value: {type(value)!r}")

    @staticmethod
    def _parse_dt(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return None

    @staticmethod
    def _split_model_id(model_id: str) -> Tuple[str, str]:
        if "/" not in model_id:
            raise ModelOrchestratorError(E_INVALID, "model_id must be in owner/repo format", {"model_id": model_id})
        owner, repo = model_id.split("/", 1)
        return owner, repo

    @staticmethod
    def _walk_files(root: Path) -> Tuple[List[Dict[str, Union[str, int]]], int]:
        files: List[Dict[str, Union[str, int]]] = []
        total = 0
        for p in root.rglob("*"):
            if not p.is_file() or p.is_symlink():
                continue
            # Hugging Face local_dir bookkeeping is not model content.
            relative = p.relative_to(root)
            if relative.parts[:2] == (".cache", "huggingface"):
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            total += size
            files.append({"path": str(p.relative_to(root)), "size": size})
        return files, total

    @staticmethod
    def _hf_api_available():
        try:
            from huggingface_hub import HfApi  # noqa: F401
            return True
        except Exception:
            return False

    @staticmethod
    def _get_hf_api():
        try:
            from huggingface_hub import HfApi
        except Exception as exc:
            raise ModelOrchestratorError(
                E_COMPAT,
                "huggingface_hub is required for remote model metadata operations",
                {"missing_dependency": "huggingface_hub", "error": str(exc)},
            ) from exc
        token = (
            os.getenv("HF_TOKEN", "").strip()
            or os.getenv("HUGGINGFACE_API_KEY", "").strip()
            or os.getenv("HUGGING_FACE_HUB_TOKEN", "").strip()
            or None
        )
        return HfApi(token=token)

    async def list_models(
        self,
        owner: str,
        limit: int = 50,
        search: Optional[str] = None,
        sort: str = "downloads",
        direction: int = -1,
        **_: Any,
    ) -> List[ModelSummary]:
        summaries: List[ModelSummary] = []
        owner_prefix = f"{owner}/" if owner else ""

        # Source of truth for browsing is remote registry (HF API) when available.
        # Local registry entries are merged in afterward so downloaded models always appear.
        remote_seen: set[str] = set()
        try:
            api = self._get_hf_api()
            hf_sort = sort if sort in {"downloads", "likes", "last_modified"} else None
            models = await asyncio.to_thread(
                lambda: list(
                    api.list_models(
                        author=owner or None,
                        search=search or None,
                        sort=hf_sort,
                        direction=-1 if direction < 0 else 1,
                        limit=limit,
                    )
                )
            )
            for card in models:
                model_id = getattr(card, "id", None)
                if not model_id:
                    continue
                remote_seen.add(model_id)
                summaries.append(
                    ModelSummary(
                        model_id=model_id,
                        last_modified=getattr(card, "last_modified", None),
                        likes=getattr(card, "likes", None),
                        downloads=getattr(card, "downloads", None),
                        storage_key=getattr(card, "library_name", None),
                        tags=list(getattr(card, "tags", []) or []),
                        total_size=None,
                        description=getattr(card, "description", None),
                    )
                )
        except ModelOrchestratorError:
            # No HF dependency: continue with local-only listing.
            logger.warning("Remote model listing unavailable; falling back to local registry")
        except Exception as exc:
            # Network/remote issues should not break local listing.
            logger.warning("Remote model listing failed; falling back to local registry: %s", exc)

        for model_id, entry in self._registry.items():
            if owner_prefix and not model_id.startswith(owner_prefix):
                continue
            if search and search.lower() not in model_id.lower():
                continue
            if model_id in remote_seen:
                continue

            summaries.append(
                ModelSummary(
                    model_id=model_id,
                    last_modified=self._parse_dt(entry.get("last_modified")),
                    likes=entry.get("likes"),
                    downloads=entry.get("downloads"),
                    storage_key=entry.get("storage_key"),
                    tags=list(entry.get("tags") or []),
                    total_size=int(entry.get("total_size") or 0),
                    description=entry.get("description"),
                )
            )

        reverse = direction < 0
        if sort == "likes":
            keyf = lambda m: m.likes or 0
        elif sort == "modified":
            keyf = lambda m: m.last_modified or datetime.min.replace(tzinfo=timezone.utc)
        else:
            keyf = lambda m: m.downloads or 0
        summaries.sort(key=keyf, reverse=reverse)
        return summaries[:limit]

    async def get_model_info(
        self,
        model_id: str,
        revision: Optional[str] = None,
        *,
        refresh_remote: bool = False,
        **_: Any,
    ) -> ModelInfo:
        owner, repo = self._split_model_id(model_id)
        entry = self._registry.get(model_id)
        if not refresh_remote and entry is not None:
            files = list(entry.get("files") or [])
            total_size = int(entry.get("total_size") or 0)
            return ModelInfo(
                model_id=model_id,
                owner=owner,
                repository=repo,
                storage_key=entry.get("storage_key", "unknown"),
                files=files,
                total_size=total_size,
                last_modified=self._parse_dt(entry.get("last_modified")),
                downloads=entry.get("downloads"),
                likes=entry.get("likes"),
                tags=list(entry.get("tags") or []),
                license=entry.get("license"),
                gated=bool(entry.get("gated", False)),
                description=entry.get("description"),
                revision=revision or entry.get("revision"),
            )

        # If not installed locally, query remote model metadata.
        try:
            api = self._get_hf_api()
            remote = await asyncio.to_thread(
                api.model_info,
                repo_id=model_id,
                revision=revision,
            )
        except ModelOrchestratorError:
            # Preserve missing-dependency and source diagnostics for the
            # control plane; do not recast every failure as a nonexistent model.
            raise
        except Exception as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            if type(exc).__name__ == "OfflineModeIsEnabled":
                code = E_NET
                message = "Hugging Face Hub offline mode is enabled (HF_HUB_OFFLINE)"
            elif status_code in (401, 403):
                code = E_PERM
                message = "Model source credentials or access are insufficient"
            elif status_code == 404:
                code = E_NOT_FOUND
                message = "Model repository or revision was not found"
            elif status_code == 429:
                code = E_QUOTA
                message = "Model source rate limit exceeded"
            elif status_code is not None and 500 <= status_code <= 599:
                code = E_NET
                message = "Model source service is unavailable"
            else:
                code = E_NET
                message = "Model source metadata request failed"
            raise ModelOrchestratorError(
                code,
                message,
                {
                    "model_id": model_id,
                    "error_type": type(exc).__name__,
                    "http_status": status_code if isinstance(status_code, int) else None,
                },
            ) from exc

        siblings = getattr(remote, "siblings", None) or []
        files: List[Dict[str, Union[str, int]]] = []
        total_size = 0
        for sibling in siblings:
            path = getattr(sibling, "rfilename", None)
            size = int(getattr(sibling, "size", 0) or 0)
            if not path:
                continue
            total_size += size
            files.append({"path": path, "size": size})

        card_data_raw = getattr(remote, "card_data", None)
        if card_data_raw is None:
            card_data_raw = getattr(remote, "cardData", None)
        if isinstance(card_data_raw, Mapping):
            card_data = dict(card_data_raw)
        elif hasattr(card_data_raw, "to_dict"):
            card_data = dict(card_data_raw.to_dict())
        else:
            card_data = {}

        return ModelInfo(
            model_id=model_id,
            owner=owner,
            repository=repo,
            storage_key=getattr(remote, "library_name", None) or "unknown",
            files=files,
            total_size=total_size,
            last_modified=getattr(remote, "last_modified", None),
            downloads=getattr(remote, "downloads", None),
            likes=getattr(remote, "likes", None),
            tags=list(getattr(remote, "tags", []) or []),
            license=card_data.get("license"),
            gated=bool(getattr(remote, "gated", False)),
            description=card_data.get("model_description"),
            revision=getattr(remote, "sha", None) or revision,
        )

    @staticmethod
    def _reject_snapshot_symlinks(root: Path) -> None:
        """Reject symlink artifacts before validation or durable publication."""
        if root.is_symlink():
            raise ModelOrchestratorError(
                E_VERIFY,
                "Downloaded model snapshot root is a symlink",
                {"path": str(root)},
            )
        def reject_traversal_error(error: OSError) -> None:
            raise ModelOrchestratorError(
                E_VERIFY,
                "Downloaded model snapshot could not be fully inspected",
                {"error_type": type(error).__name__},
            ) from error

        for directory, directories, files in os.walk(
            root, followlinks=False, onerror=reject_traversal_error
        ):
            for name in directories + files:
                path = Path(directory) / name
                if path.is_symlink():
                    raise ModelOrchestratorError(
                        E_VERIFY,
                        "Downloaded model snapshot contains a symlink",
                        {"path": str(path.relative_to(root))},
                    )

    @staticmethod
    def _verify_spacy_pipeline(install_path: Path) -> None:
        """Reject incomplete or incompatible spaCy artifacts before publication."""
        # Hugging Face snapshots can contain an unpacked model or a package
        # directory. Only consider bounded, local direct descendants.
        candidates = [install_path]
        candidates.extend(
            child for child in install_path.iterdir() if child.is_dir() and not child.is_symlink()
        )
        candidates.extend(
            grandchild
            for child in tuple(candidates[1:])
            for grandchild in child.iterdir()
            if grandchild.is_dir() and not grandchild.is_symlink()
        )
        errors: list[str] = []
        for candidate in candidates:
            if not (candidate / "config.cfg").is_file() or not (candidate / "meta.json").is_file():
                continue
            try:
                import spacy
            except ImportError as exc:
                raise ModelOrchestratorError(
                    E_COMPAT,
                    "spaCy must be installed to verify a spaCy model",
                ) from exc
            try:
                nlp = spacy.load(candidate)
                if not nlp.pipe_names:
                    errors.append("no pipeline components")
                    continue
                if candidate != install_path:
                    # The consumer loads the published root, not this nested
                    # package path. Normalize the verified payload in staging.
                    for artifact in candidate.iterdir():
                        destination = install_path / artifact.name
                        if destination.exists() or destination.is_symlink():
                            # A packaged snapshot can have repository-level
                            # metadata differing from the loadable pipeline.
                            # Only replace ordinary metadata files, never
                            # pipeline directories or symlink targets.
                            if artifact.name not in {"meta.json", "config.cfg"} or not destination.is_file() or destination.is_symlink():
                                raise ModelOrchestratorError(
                                    E_VERIFY,
                                    "Nested spaCy model conflicts with the publication root",
                                )
                            destination.unlink()
                        shutil.move(str(artifact), str(destination))
                    # Verify the precise path that will be published.
                    loaded_root = spacy.load(install_path)
                    if not loaded_root.pipe_names:
                        raise ModelOrchestratorError(E_VERIFY, "Published spaCy root has no pipeline components")
                return
            except (OSError, ValueError, ImportError) as exc:
                errors.append(type(exc).__name__)
        raise ModelOrchestratorError(
            E_VERIFY,
            "Downloaded spaCy snapshot does not contain a loadable pipeline",
            {"error_types": errors, "install_path": str(install_path)},
        )

    async def download_model(self, request: Union[DownloadRequest, str], **kwargs: Any) -> DownloadResult:
        req = DownloadRequest(model_id=request, **kwargs) if isinstance(request, str) else request
        owner, repo = self._split_model_id(req.model_id)

        start = time.perf_counter()
        revision = req.revision or "main"

        storage_key = req.storage_key or "transformers"
        install_root = self.models_root / storage_key
        install_path = install_root / f"{owner}--{repo}" / revision

        try:
            install_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ModelOrchestratorError(E_DISK, "Failed to create model install directory", {"path": str(install_path), "error": str(exc)}) from exc

        # Only a fresh, pinned transfer establishes a new content baseline.
        # A pre-existing directory may contain bytes not obtained by this request.
        fresh_snapshot = not any(install_path.iterdir())

        if req.download_method not in {"hf_hub", "direct_https"}:
            raise ModelOrchestratorError(E_INVALID, "Unknown model download method")
        token = (
            os.getenv("HF_TOKEN", "").strip()
            or os.getenv("HUGGINGFACE_API_KEY", "").strip()
            or os.getenv("HUGGING_FACE_HUB_TOKEN", "").strip()
            or None
        )
        try:
            if req.download_method == "hf_hub":
                from huggingface_hub import snapshot_download

                await asyncio.to_thread(
                    snapshot_download,
                    repo_id=req.model_id,
                    repo_type="model",
                    revision=req.revision,
                    local_dir=str(install_path),
                    local_dir_use_symlinks=False,
                    allow_patterns=req.include_patterns,
                    ignore_patterns=req.exclude_patterns,
                    force_download=req.force_redownload,
                    token=token,
                )
            else:
                from ai_karen_engine.core.model_runtime.management.direct_https_model_transport import (
                    download_direct_https,
                )

                await asyncio.to_thread(
                    download_direct_https,
                    model_id=req.model_id,
                    revision=revision,
                    directory=install_path,
                    include_patterns=req.include_patterns,
                    exclude_patterns=req.exclude_patterns,
                    token=token,
                )
        except ImportError as exc:
            raise ModelOrchestratorError(
                E_COMPAT, "Required model transfer dependency is unavailable",
                {"error_type": type(exc).__name__},
            ) from exc
        except Exception as exc:
            # Never place URL bodies, bearer credentials or signed CDN URLs in
            # durable job errors. Source failures remain an honest failed job.
            from ai_karen_engine.core.model_runtime.management.direct_https_model_transport import (
                DirectHttpsDownloadError,
            )

            details = {
                "model_id": req.model_id, "revision": req.revision,
                "download_method": req.download_method,
                "error_type": type(exc).__name__,
            }
            status = getattr(getattr(exc, "response", None), "status_code", None)
            safe_reason = str(exc) if isinstance(exc, DirectHttpsDownloadError) else ""
            if status in {401, 403} or "access denied" in safe_reason:
                code = E_PERM
                message = "Model source access denied; verify gated terms and host credentials"
            elif "checksum" in safe_reason or "size mismatch" in safe_reason:
                code = E_VERIFY
                message = "Model artifact integrity verification failed"
            elif status == 429:
                code = E_NET
                message = "Model source rate limit reached"
            else:
                code = E_NET
                message = "Model transfer network unavailable or source rejected"
            raise ModelOrchestratorError(code, message, details) from None

        await asyncio.to_thread(self._reject_snapshot_symlinks, install_path)
        if req.storage_key == "spacy":
            await asyncio.to_thread(self._verify_spacy_pipeline, install_path)
        files, total_size = await asyncio.to_thread(self._walk_files, install_path)
        if not files or total_size <= 0:
            raise ModelOrchestratorError(
                E_VERIFY,
                "Downloaded model artifact is empty; refusing registry publication",
                {"model_id": req.model_id, "revision": req.revision},
            )
        artifact_sha256 = None
        if (
            fresh_snapshot
            and storage_key in {"transformers", "embeddings"}
            and re.fullmatch(r"[0-9a-f]{40}", revision)
        ):
            try:
                artifact_sha256 = (await asyncio.to_thread(observe_snapshot, install_path)).sha256
            except (OSError, CheckpointIntegrityError) as exc:
                raise ModelOrchestratorError(E_VERIFY, "Pinned model artifact could not be verified") from exc
        duration = time.perf_counter() - start
        previous = await self.snapshot_registry_entry(req.model_id)

        remote_metadata: Optional[ModelInfo] = None
        try:
            api = self._get_hf_api()
            remote = await asyncio.to_thread(
                api.model_info,
                repo_id=req.model_id,
                revision=req.revision,
            )
            card_data_raw = getattr(remote, "card_data", None)
            if card_data_raw is None:
                card_data_raw = getattr(remote, "cardData", None)
            if isinstance(card_data_raw, Mapping):
                card_data = dict(card_data_raw)
            elif hasattr(card_data_raw, "to_dict"):
                card_data = dict(card_data_raw.to_dict())
            else:
                card_data = {}
            remote_metadata = ModelInfo(
                model_id=req.model_id,
                owner=owner,
                repository=repo,
                storage_key=getattr(remote, "library_name", None) or storage_key,
                last_modified=getattr(remote, "last_modified", None),
                downloads=getattr(remote, "downloads", None),
                likes=getattr(remote, "likes", None),
                tags=list(getattr(remote, "tags", []) or []),
                license=card_data.get("license"),
                gated=bool(getattr(remote, "gated", False)),
                description=card_data.get("model_description"),
                revision=getattr(remote, "sha", None) or req.revision,
            )
        except Exception as exc:
            logger.warning(
                "Remote model metadata refresh failed model_id=%s error_type=%s",
                req.model_id,
                type(exc).__name__,
            )

        entry = {
            "model_id": req.model_id,
            "owner": owner,
            "repository": repo,
            "storage_key": storage_key,
            "revision": revision,
            "install_path": str(install_path),
            "files": files,
            "download_method": req.download_method,
            "total_size": total_size,
            "pinned": bool(req.pin),
            "last_modified": datetime.now(timezone.utc).isoformat(),
            "downloads": (
                remote_metadata.downloads
                if remote_metadata and remote_metadata.downloads is not None
                else int((previous or {}).get("downloads") or 0)
            ),
            "likes": (
                remote_metadata.likes
                if remote_metadata
                else (previous or {}).get("likes")
            ),
            "tags": (
                list(remote_metadata.tags)
                if remote_metadata
                else list((previous or {}).get("tags") or [])
            ),
            "license": (
                remote_metadata.license
                if remote_metadata
                else (previous or {}).get("license")
            ),
            "gated": (
                remote_metadata.gated
                if remote_metadata
                else (previous or {}).get("gated")
            ),
            "description": (
                remote_metadata.description
                if remote_metadata
                else (previous or {}).get("description")
            ),
        }
        if entry.get("gated") is None:
            entry.pop("gated", None)
        if artifact_sha256 is not None:
            if remote_metadata and remote_metadata.revision != revision:
                raise ModelOrchestratorError(E_VERIFY, "Pinned model source revision mismatch")
            entry["artifact_sha256"] = artifact_sha256
            entry["artifact_digest_schema"] = ARTIFACT_DIGEST_SCHEMA
        await self.replace_registry_entry(req.model_id, entry)

        return DownloadResult(
            model_id=req.model_id,
            install_path=str(install_path),
            total_size=total_size,
            files_downloaded=len(files),
            duration_seconds=duration,
            status="success",
            error_message=None,
        )

    def validate_removal_artifact_path(self, model_id: str, model_dir: Path) -> None:
        """Reject unsafe/shared paths for both removal implementations."""
        try:
            root = self.models_root.resolve()
            target = model_dir.resolve()
            registry = self.registry_path.resolve()
            if (
                not model_dir.is_absolute() or model_dir != target
                or target == root or not target.is_relative_to(root)
                or registry.is_relative_to(target)
                or target.is_relative_to(registry)
                or any(part.startswith(".") for part in target.relative_to(root).parts)
            ):
                raise ValueError("Unsafe removal target")
            for other_id, other in self._load_registry().items():
                if other_id == model_id:
                    continue
                other_path = Path(other["install_path"]).resolve()
                if target.is_relative_to(other_path) or other_path.is_relative_to(target):
                    raise ValueError("Shared removal target")
        except (ValueError, OSError, RuntimeError) as exc:
            raise ModelOrchestratorError(
                E_INVALID, "Model artifact target is unsafe or shared"
            ) from exc

    async def remove_model(self, model_id: str, delete_files: bool = True, **_: Any) -> RemoveResult:
        entry = await self.snapshot_registry_entry(model_id)
        if entry is None:
            raise ModelOrchestratorError(E_NOT_FOUND, f"Model not found in local registry: {model_id}", {"model_id": model_id})

        if entry.get("pinned"):
            raise ModelOrchestratorError(E_PERM, "Pinned model cannot be removed")

        deleted_artifacts: List[str] = []
        warnings: List[str] = []

        install_path = entry.get("install_path")
        if delete_files and install_path:
            model_dir = Path(install_path)
            self.validate_removal_artifact_path(model_id, model_dir)
            try:
                try:
                    # lstat distinguishes a missing directory entry from a
                    # dangling symlink and does not hide permission failures.
                    await asyncio.to_thread(model_dir.lstat)
                except FileNotFoundError:
                    pass
                else:
                    deletion = asyncio.create_task(asyncio.to_thread(shutil.rmtree, model_dir))
                    cancelled = False
                    while not deletion.done():
                        try:
                            await asyncio.shield(deletion)
                        except asyncio.CancelledError:
                            # Do not release the caller's publication fence while
                            # the filesystem thread is still mutating artifacts.
                            cancelled = True
                    deletion.result()
                    if cancelled:
                        raise asyncio.CancelledError
                    deleted_artifacts.append(str(model_dir))
            except Exception as exc:
                # Keep the receipt for diagnosis/recovery even if rmtree
                # already removed some children. Do not report success.
                raise ModelOrchestratorError(
                    E_DISK,
                    "Model artifact removal failed; installation metadata retained",
                    {"model_id": model_id},
                ) from exc

        await self.replace_registry_entry(model_id, None)

        return RemoveResult(
            model_id=model_id,
            deleted_artifacts=deleted_artifacts,
            warnings=warnings,
            metadata={"delete_files": delete_files, "removed_from_registry": True},
        )

    # Backwards compatibility for existing synchronous callers.
    def run_model(
        self,
        model_id: str,
        input_data: Dict[str, Any],
        provider: Optional[str] = None,
        stream: bool = False,
    ) -> Dict[str, Any]:
        raise ModelOrchestratorError(
            E_COMPAT,
            "run_model is not implemented in ModelOrchestratorService; use the LLM orchestration pipeline",
            {"model_id": model_id, "provider": provider, "stream": stream, "input_keys": list(input_data.keys())},
        )

    def get_available_models(self, provider: Optional[str] = None) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for model_id, entry in self._registry.items():
            if provider and entry.get("storage_key") != provider:
                continue
            results.append(
                {
                    "id": model_id,
                    "provider": entry.get("storage_key"),
                    "name": model_id,
                    "revision": entry.get("revision"),
                }
            )
        return results


__all__ = [
    "ModelOrchestratorService",
    "ModelOrchestratorError",
    "ModelSummary",
    "ModelInfo",
    "DownloadRequest",
    "DownloadResult",
    "MigrationResult",
    "EnsureResult",
    "GCResult",
    "RemoveResult",
    "E_NET",
    "E_DISK",
    "E_PERM",
    "E_LICENSE",
    "E_VERIFY",
    "E_SCHEMA",
    "E_COMPAT",
    "E_QUOTA",
    "E_NOT_FOUND",
    "E_INVALID",
]
