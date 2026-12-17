from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional
from urllib.parse import quote

from ai_karen_engine.config.config_asset_loaders import (
    load_model_download_recommendations,
    load_model_runtime_discovery_config,
)
from ai_karen_engine.config.config_manager import update_config
from ai_karen_engine.core.model_runtime.model_download_lifecycle import project_model_download_lifecycle
from ai_karen_engine.config.model_download import (
    ModelDownloadWorkerSettings,
    load_model_download_settings as _load_orchestrator_settings,
    resolve_download_registry_path,
    load_model_download_worker_settings,
)
from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.runtime.platform_resource_service import (
    get_platform_resource_service,
)
from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import (
    DownloadRequest,
    E_DISK,
    E_INVALID,
    E_COMPAT,
    E_NET,
    E_QUOTA,
    E_NOT_FOUND,
    E_LICENSE,
    E_PERM,
    E_VERIFY,
    ModelOrchestratorError,
    ModelOrchestratorService,
    RemoveResult,
)
from ai_karen_engine.core.model_runtime.model_discovery_service import get_model_discovery_service
from ai_karen_engine.monitoring.model_storage_monitor import ModelStorageMonitor
from ai_karen_engine.core.model_runtime.model_download_publication_recovery import (
    ModelDownloadPublicationJournal,
    ModelDownloadPublicationRecoveryRequired,
    ModelDownloadPublicationRecoveryStore,
)
from ai_karen_engine.persistence.repositories.model_download_repository import (
    ModelDownloadRepository,
)

logger = get_logger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()




@dataclass(frozen=True)
class ModelDownloadPolicy:
    master_enabled: bool = True
    core_runtime_enabled: bool = True
    plugin_channels_enabled: bool = True
    image_channels_enabled: bool = True
    audio_channels_enabled: bool = True
    vision_channels_enabled: bool = True
    gguf_external_enabled: bool = True
    trust_remote_code: bool = False
    block_new_downloads: bool = False
    pause_active_downloads: bool = False
    quarantine_failed_models: bool = True
    require_license_acceptance: bool = True
    max_concurrent_downloads: int = 2

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModelDownloadChannel:
    id: str
    label: str
    group: str
    storage_key: str
    enabled: bool = True
    description: str = ""
    model_families: tuple[str, ...] = field(default_factory=tuple)
    modalities: tuple[str, ...] = field(default_factory=tuple)
    admin_only: bool = False

    def to_dict(self, *, locked_by_master: bool = False) -> dict[str, Any]:
        payload = asdict(self)
        payload["model_families"] = list(self.model_families)
        payload["modalities"] = list(self.modalities)
        payload["locked_by_master"] = locked_by_master
        payload["effective_enabled"] = bool(self.enabled and not locked_by_master)
        return payload


@dataclass
class ModelDownloadJob:
    """Public model-download job contract.

    Durable lifecycle metadata such as attempts and leases intentionally stays
    repository-internal so the existing HTTP schema remains stable.
    """

    job_id: str
    model_id: str
    revision: Optional[str] = None
    channel_id: str = "core_runtime_transformers"
    storage_key: Optional[str] = None
    status: str = "queued"
    progress: float = 0.0
    message: str = "Queued"
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)
    requested_by: Optional[str] = None
    tenant_id: Optional[str] = None
    trust_remote_code: bool = False
    license_accepted: bool = False
    include_patterns: Optional[list[str]] = None
    exclude_patterns: Optional[list[str]] = None
    pin: bool = False
    force_redownload: bool = False
    download_method: str = "hf_hub"
    pause_requested: bool = False
    cancel_requested: bool = False
    warnings: list[str] = field(default_factory=list)
    detected_runtime: Optional[str] = None
    detected_modality: Optional[str] = None
    install_path: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModelDownloadValidation:
    allowed: bool
    channel_id: str
    model_id: str
    revision: Optional[str] = None
    storage_key: Optional[str] = None
    install_path: Optional[str] = None
    detected_runtime: Optional[str] = None
    detected_modality: Optional[str] = None
    warnings: tuple[str, ...] = field(default_factory=tuple)
    blocking_reasons: tuple[str, ...] = field(default_factory=tuple)
    license_required: bool = False
    trust_remote_code_allowed: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["warnings"] = list(self.warnings)
        payload["blocking_reasons"] = list(self.blocking_reasons)
        return payload


class ModelDownloadControlService:
    """Model-download policy and execution authority over durable job truth."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        *,
        repository: Optional[ModelDownloadRepository] = None,
        worker_settings: Optional[ModelDownloadWorkerSettings] = None,
    ):
        base_config = dict(config or {})
        discovery_config = dict(load_model_runtime_discovery_config() or {})
        orchestrator_config = _load_orchestrator_settings()
        # Explicit constructor roots are trusted deployment/test overrides,
        # not the mutable persisted root used by the default service.
        self._explicit_models_root = bool(base_config.get("models_root"))

        self.models_root = self._resolve_root(
            base_config.get("models_root")
            or orchestrator_config.get("models_root")
            or os.getenv("KAREN_MODELS_ROOT")
            or "models"
        )
        self.runtime_registry_root = self._resolve_root(
            base_config.get("runtime_registry_root")
            or orchestrator_config.get("runtime_registry_root")
            or self.models_root / ".runtime_registry"
        )
        self.legacy_state_path = self.runtime_registry_root / "model_download_control.json"
        self.policy_path = self.runtime_registry_root / "model_download_policy.json"
        self.legacy_archive_path = self.runtime_registry_root / "model_download_control.json.migrated"

        self._discovery_config = discovery_config
        self._discovery_service = get_model_discovery_service()
        self._orchestrator = ModelOrchestratorService(
            {
                "models_root": str(self.models_root),
                "registry_path": str(resolve_download_registry_path(
                    orchestrator_config, {**base_config, "models_root": self.models_root},
                )),
                "max_concurrent_downloads": int(
                    base_config.get("max_concurrent_downloads")
                    or orchestrator_config.get("max_concurrent_downloads")
                    or 2
                ),
                "enable_license_tracking": bool(
                    base_config.get("enable_license_tracking")
                    if "enable_license_tracking" in base_config
                    else orchestrator_config.get("enable_license_tracking", True)
                ),
            }
        )
        self._repository = repository or ModelDownloadRepository()
        self._worker_settings = worker_settings or load_model_download_worker_settings()
        self._publication_recovery = ModelDownloadPublicationRecoveryStore()
        self._policy_lock = asyncio.Lock()
        self._initialize_lock = asyncio.Lock()
        self._initialized = False
        self._policy = ModelDownloadPolicy(
            max_concurrent_downloads=int(
                base_config.get("max_concurrent_downloads")
                or orchestrator_config.get("max_concurrent_downloads")
                or self._worker_settings.global_concurrency_default
            )
        )
        self._channels = self._build_channels()
        self._load_policy_state()

    @staticmethod
    def _resolve_root(value: Any) -> Path:
        path = Path(str(value or "models"))
        if not path.is_absolute():
            path = Path.cwd() / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _build_channels(self) -> dict[str, ModelDownloadChannel]:
        return {
            "core_runtime_transformers": ModelDownloadChannel(
                id="core_runtime_transformers",
                label="Transformers / vLLM",
                group="core_runtime",
                storage_key="transformers",
                description="General text-generation models, runtime-compatible with Transformers and vLLM.",
                model_families=("transformers", "causal-lm"),
                modalities=("text",),
            ),
            "core_spacy": ModelDownloadChannel(
                id="core_spacy",
                label="spaCy Language Models",
                group="core_runtime",
                storage_key="spacy",
                description="spaCy pipelines used by Karen's linguistic intelligence layer.",
                model_families=("spacy",),
                modalities=("text",),
            ),
            "core_embeddings": ModelDownloadChannel(
                id="core_embeddings",
                label="Embeddings",
                group="core_runtime",
                storage_key="embeddings",
                description="Embedding models and vector encoders.",
                model_families=("sentence-transformers", "embeddings"),
                modalities=("text",),
            ),
            "core_rerankers": ModelDownloadChannel(
                id="core_rerankers",
                label="Rerankers",
                group="core_runtime",
                storage_key="rerankers",
                description="Cross-encoders and ranking models.",
                model_families=("reranker", "cross-encoder"),
                modalities=("text",),
            ),
            "core_onnx": ModelDownloadChannel(
                id="core_onnx",
                label="ONNX",
                group="core_runtime",
                storage_key="onnx",
                description="ONNX-exported models and edge-compatible artifacts.",
                model_families=("onnx",),
                modalities=("text", "vision", "audio"),
            ),
            "core_gguf_external": ModelDownloadChannel(
                id="core_gguf_external",
                label="GGUF External Only",
                group="core_runtime",
                storage_key="local-gguf",
                description="External GGUF snapshots for local inference backends.",
                model_families=("gguf",),
                modalities=("text", "multimodal"),
            ),
            "plugin_image": ModelDownloadChannel(
                id="plugin_image",
                label="Image Generation",
                group="plugin",
                storage_key="diffusers",
                description="Diffusers, SD, FLUX, and other image generation stacks.",
                model_families=("diffusers", "stable-diffusion", "flux"),
                modalities=("image",),
            ),
            "plugin_audio": ModelDownloadChannel(
                id="plugin_audio",
                label="Audio",
                group="plugin",
                storage_key="audio",
                description="Speech-to-text and text-to-speech models.",
                model_families=("audio", "asr", "tts"),
                modalities=("audio",),
            ),
            "plugin_vision": ModelDownloadChannel(
                id="plugin_vision",
                label="Vision / OCR",
                group="plugin",
                storage_key="vision",
                description="Vision encoders, OCR, document understanding, and multimodal helpers.",
                model_families=("vision", "ocr", "vlm"),
                modalities=("vision", "multimodal"),
            ),
            "plugin_private": ModelDownloadChannel(
                id="plugin_private",
                label="Plugin Private Models",
                group="plugin",
                storage_key="plugins/private",
                description="Plugin-owned private artifacts staged under core policy.",
                model_families=("private",),
                modalities=("text", "image", "audio", "vision"),
                admin_only=True,
            ),
        }

    def _load_policy_state(self) -> None:
        source = self.policy_path if self.policy_path.exists() else self.legacy_state_path
        if not source.exists():
            self._persist_policy_sync()
            return
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
            policy_payload = raw.get("policy") if isinstance(raw.get("policy"), dict) else raw
            updates = {
                key: value
                for key, value in dict(policy_payload or {}).items()
                if key in self._policy.to_dict()
            }
            self._policy = replace(self._policy, **updates)
        except Exception as exc:  # pragma: no cover - recovery path
            logger.warning("Invalid model download policy state ignored: %s", exc)
        if not self.policy_path.exists():
            self._persist_policy_sync()

    def _persist_policy_sync(self, policy: Optional[ModelDownloadPolicy] = None) -> None:
        effective = policy or self._policy
        self.runtime_registry_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 2,
            "updated_at": _utc_now(),
            "policy": effective.to_dict(),
        }
        temp = self.policy_path.with_suffix(self.policy_path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        temp.replace(self.policy_path)

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._initialize_lock:
            if self._initialized:
                return
            global_limit = await self._repository.initialize_global_concurrency_limit(
                self._policy.max_concurrent_downloads
            )
            if global_limit != self._policy.max_concurrent_downloads:
                self._policy = replace(
                    self._policy,
                    max_concurrent_downloads=global_limit,
                )
                await asyncio.to_thread(self._persist_policy_sync)

            if self.legacy_state_path.exists():
                try:
                    raw = json.loads(self.legacy_state_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise RuntimeError("Legacy model download state is unreadable; refusing silent loss") from exc
                jobs = raw.get("jobs") or []
                if not isinstance(jobs, list):
                    raise RuntimeError("Legacy model download jobs payload is invalid")
                imported = await self._repository.import_legacy_jobs(
                    [item for item in jobs if isinstance(item, Mapping)],
                    max_attempts=self._worker_settings.max_attempts,
                )
                await asyncio.to_thread(self._archive_legacy_state)
                logger.info(
                    "model_download_legacy_cutover_complete imported=%s source_jobs=%s",
                    imported,
                    len(jobs),
                )
            self._initialized = True

    def _archive_legacy_state(self) -> None:
        if not self.legacy_state_path.exists():
            return
        self.runtime_registry_root.mkdir(parents=True, exist_ok=True)
        os.replace(self.legacy_state_path, self.legacy_archive_path)

    def _channel_locked(self, channel: ModelDownloadChannel) -> bool:
        if not self._policy.master_enabled:
            return True
        if channel.group == "core_runtime" and not self._policy.core_runtime_enabled:
            return True
        if channel.group == "plugin" and not self._policy.plugin_channels_enabled:
            return True
        if channel.id == "plugin_image" and not self._policy.image_channels_enabled:
            return True
        if channel.id == "plugin_audio" and not self._policy.audio_channels_enabled:
            return True
        if channel.id == "plugin_vision" and not self._policy.vision_channels_enabled:
            return True
        if channel.id == "core_gguf_external" and not self._policy.gguf_external_enabled:
            return True
        return False

    def _channel_payloads(self) -> list[dict[str, Any]]:
        return [
            channel.to_dict(locked_by_master=self._channel_locked(channel))
            for channel in self._channels.values()
        ]

    def _infer_channel(self, metadata: Mapping[str, Any]) -> ModelDownloadChannel:
        source_family = str(metadata.get("library") or metadata.get("library_name") or "").lower()
        tags = {str(tag).lower() for tag in (metadata.get("tags") or []) if str(tag).strip()}
        model_format = str(metadata.get("model_format") or "").lower()
        capabilities = {str(cap).lower() for cap in (metadata.get("capabilities") or []) if str(cap).strip()}
        if source_family == "spacy" or "spacy" in tags:
            return self._channels["core_spacy"]
        if model_format == "gguf" or "gguf" in tags:
            return self._channels["core_gguf_external"]
        if source_family in {"diffusers", "stable-diffusion", "flux"} or {"image-generation", "text-to-image"} & tags:
            return self._channels["plugin_image"]
        if {"asr", "speech-to-text", "text-to-speech", "tts", "audio"} & tags or "audio" in capabilities:
            return self._channels["plugin_audio"]
        if {"ocr", "vision", "vlm", "image-to-text", "document-question-answering"} & tags or "vlm_helper" in capabilities:
            return self._channels["plugin_vision"]
        if {"reranker", "cross-encoder"} & tags or "reranking" in capabilities:
            return self._channels["core_rerankers"]
        if {"embedding", "sentence-transformer", "sentence-transformers"} & tags or "embedding" in capabilities:
            return self._channels["core_embeddings"]
        if model_format == "onnx" or "onnx" in tags or "classification" in capabilities:
            return self._channels["core_onnx"]
        return self._channels["core_runtime_transformers"]

    def _build_install_path(self, channel: ModelDownloadChannel, model_id: str, revision: Optional[str]) -> Path:
        """Keep every publication in its intended model/revision namespace.

        A Hugging Face reference may contain slash-separated branch segments;
        none may be empty, a traversal component, absolute, or a Windows
        separator. This protects both the job's durable install_path and the
        worker's publication/rollback destination.
        """
        components = str(model_id).split("/")
        if (
            len(components) != 2
            or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", part)
                   or part in {".", ".."} for part in components)
        ):
            raise ModelOrchestratorError(E_INVALID, "Unsafe model identifier")
        owner, repo = components
        root = self.models_root / channel.storage_key
        if channel.id == "core_spacy":
            # SpacyAnalyzer resolves models/spacy/<pipeline-name> directly.
            candidate = root / repo
        else:
            named_revision = str(revision or "main")
            reference = named_revision.split("/")
            if any(
                not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", part)
                or part in {".", ".."}
                for part in reference
            ):
                raise ModelOrchestratorError(E_INVALID, "Unsafe model revision")
            candidate = root / f"{owner}--{repo}" / Path(*reference)
        # Guard pre-existing symlink ancestors as well as lexical escapes.
        if not candidate.resolve().is_relative_to(root.resolve()):
            raise ModelOrchestratorError(E_INVALID, "Model installation path escapes root")
        return candidate

    def _job_payload(self, row: Mapping[str, Any]) -> dict[str, Any]:
        payload = dict(row)
        for key in ("created_at", "updated_at"):
            value = payload.get(key)
            if isinstance(value, datetime):
                payload[key] = value.isoformat()
        channel = self._channels.get(str(payload.get("channel_id") or ""))
        payload["lifecycle"] = project_model_download_lifecycle(payload)
        payload["channel"] = channel.to_dict(
            locked_by_master=self._channel_locked(channel)
        ) if channel is not None else None
        return payload

    async def get_policy(self) -> dict[str, Any]:
        await self.initialize()
        payload = self._policy.to_dict()
        payload["max_concurrent_downloads"] = await self.get_global_concurrency_limit()
        return payload

    async def get_global_concurrency_limit(self) -> int:
        await self.initialize()
        return await self._repository.get_global_concurrency_limit()

    async def update_policy(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        await self.initialize()
        async with self._policy_lock:
            updates = {key: payload[key] for key in self._policy.to_dict() if key in payload}
            current_limit = await self._repository.get_global_concurrency_limit()
            candidate = replace(
                self._policy,
                **updates,
            )
            if "max_concurrent_downloads" not in updates:
                candidate = replace(candidate, max_concurrent_downloads=current_limit)
            if candidate.max_concurrent_downloads < 1 or candidate.max_concurrent_downloads > 8:
                raise ModelOrchestratorError(E_INVALID, "max_concurrent_downloads must be between 1 and 8")

            limit_changed = candidate.max_concurrent_downloads != current_limit
            if limit_changed:
                await self._repository.set_global_concurrency_limit(
                    candidate.max_concurrent_downloads
                )
            try:
                await asyncio.to_thread(self._persist_policy_sync, candidate)
            except BaseException:
                if limit_changed:
                    try:
                        await self._repository.set_global_concurrency_limit(current_limit)
                    except Exception:
                        logger.exception(
                            "model_download_policy_concurrency_rollback_failed old_limit=%s new_limit=%s",
                            current_limit,
                            candidate.max_concurrent_downloads,
                        )
                raise

            self._policy = candidate
            return self._policy.to_dict()

    async def get_channels(self) -> dict[str, Any]:
        return {
            "policy": await self.get_policy(),
            "channels": self._channel_payloads(),
        }

    async def list_jobs(self, status: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        await self.initialize()
        rows = await self._repository.list_jobs(status=status, limit=limit)
        return [self._job_payload(row) for row in rows]

    async def list_completed_model_installations(
        self, *, tenant_id: str, model_id: str, revision: str,
        channel_id: str, limit: int = 128,
    ) -> list[dict[str, Any]]:
        """Trusted host-only installation evidence, never a consumer job list.

        The database filters exact tenant/model/revision/channel, completed
        status, license acceptance, and safe-code policy *before* pagination.
        Legacy jobs without tenant identity are not implicitly shared.
        PluginService remains responsible for RBAC admission to the caller.
        """
        try:
            uuid.UUID(tenant_id)
        except (ValueError, TypeError, AttributeError):
            raise ModelOrchestratorError(
                E_PERM, "Verified model installation tenant required"
            ) from None
        if not model_id or not revision or not channel_id:
            raise ModelOrchestratorError(
                E_INVALID, "Model installation identity required"
            )
        if not 1 <= limit <= 128:
            raise ModelOrchestratorError(E_INVALID, "Invalid installation candidate limit")
        await self.initialize()
        return await self._repository.list_completed_model_installations(
            tenant_id=tenant_id,
            model_id=model_id,
            revision=revision,
            channel_id=channel_id,
            limit=limit,
        )

    async def record_completed_license_acceptance(
        self, *, user: Mapping[str, Any], model_id: str,
        revision: Optional[str] = None, channel_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Record license acceptance for completed, tenant-owned installs.

        KPERSONAL-02/Pocket: a model whose files completed through a flow
        that did not persist acceptance could never satisfy the governed
        local-synthesis snapshot gate, and the UI's acceptance switch could
        not record anything after installation. The record is fail-closed
        on tenant ownership and completed status, and the audit payload
        carries the actual actor and time — never a backdated claim.
        """
        tenant_id = str(user.get("tenant_id") or "").strip()
        if not tenant_id or tenant_id == "default":
            raise ModelOrchestratorError(
                E_PERM, "Verified tenant context required to record license acceptance"
            )
        accepted_by = str(
            user.get("user_id") or user.get("username") or "unknown"
        ).strip() or "unknown"
        model_key = str(model_id or "").strip()
        if not model_key:
            raise ModelOrchestratorError(E_INVALID, "Model id required")
        revision_key = (
            str(revision).strip() if revision and str(revision).strip() else None
        )
        channel_key = (
            str(channel_id).strip() if channel_id and str(channel_id).strip() else None
        )
        await self.initialize()
        recorded = await self._repository.record_license_acceptance(
            tenant_id=tenant_id,
            model_id=model_key,
            revision=revision_key,
            channel_id=channel_key,
            accepted_by=accepted_by,
        )
        if not recorded:
            raise ModelOrchestratorError(
                E_NOT_FOUND,
                "No completed tenant-owned installation found for this model",
            )
        logger.info(
            "model_download_license_acceptance_recorded model_id=%s jobs=%s",
            model_key, len(recorded),
        )
        return recorded

    async def list_owned_jobs(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Privacy-safe owner projection, without admin paths or lease data."""
        await self.initialize()
        rows = await self._repository.list_owned_jobs(
            tenant_id=tenant_id, user_id=user_id, limit=limit
        )
        return [
            {
                **row,
                "lifecycle": project_model_download_lifecycle(row),
                "created_at": row["created_at"].isoformat()
                if isinstance(row.get("created_at"), datetime)
                else row.get("created_at"),
                "updated_at": row["updated_at"].isoformat()
                if isinstance(row.get("updated_at"), datetime)
                else row.get("updated_at"),
            }
            for row in rows
        ]

    async def get_owned_job(
        self, *, job_id: str, tenant_id: str, user_id: str
    ) -> Optional[dict[str, Any]]:
        """Never reveal shared worker paths or another tenant's job."""
        await self.initialize()
        row = await self._repository.get_owned_job(
            job_id=job_id, tenant_id=tenant_id, user_id=user_id
        )
        if row is None:
            return None
        return {
            **row,
            "lifecycle": project_model_download_lifecycle(row),
            "created_at": row["created_at"].isoformat()
            if isinstance(row.get("created_at"), datetime)
            else row.get("created_at"),
            "updated_at": row["updated_at"].isoformat()
            if isinstance(row.get("updated_at"), datetime)
            else row.get("updated_at"),
        }

    async def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        await self.initialize()
        row = await self._repository.get_job(job_id)
        return self._job_payload(row) if row is not None else None

    async def validate_download(
        self,
        *,
        model_id: str,
        revision: Optional[str] = None,
        channel_id: Optional[str] = None,
        trust_remote_code: bool = False,
        accept_license: bool = False,
        include_patterns: Optional[Iterable[str]] = None,
        exclude_patterns: Optional[Iterable[str]] = None,
    ) -> ModelDownloadValidation:
        model_id = str(model_id or "").strip()
        if "/" not in model_id:
            raise ModelOrchestratorError(E_INVALID, "model_id must use owner/repo form", {"model_id": model_id})

        channel = self._channels.get(channel_id or "") if channel_id else None
        metadata: dict[str, Any] = {}
        warnings: list[str] = []
        blocking: list[str] = []

        # Metadata is consumer and policy truth, not merely a channel-inference aid.
        # Resolve it even when the caller explicitly selected a channel so license,
        # size, description, and popularity stay visible and enforceable.
        try:
            info = await self._orchestrator.get_model_info(
                model_id,
                revision,
                refresh_remote=self._policy.require_license_acceptance,
            )
            metadata = {
                "storage_key": info.storage_key,
                "tags": info.tags,
                "license": info.license,
                "gated": bool(info.gated),
                "resolved_revision": info.revision or revision or "main",
                "license_url": (
                    f"https://huggingface.co/{model_id}/tree/"
                    f"{quote(str(info.revision or revision or 'main'), safe='')}"
                    if info.license or info.gated
                    else None
                ),
                "description": info.description,
                "total_size": info.total_size,
                "downloads": info.downloads,
                "likes": info.likes,
                "last_modified": (
                    info.last_modified.isoformat()
                    if info.last_modified is not None
                    else None
                ),
            }
        except Exception as exc:
            warnings.append(f"Remote model metadata unavailable: {exc}")
            if self._policy.require_license_acceptance:
                blocking.append(
                    "Model access metadata could not be verified; retry when license/gating metadata is available"
                )

        if channel is None:
            channel = self._infer_channel(metadata | {"model_id": model_id})

        if self._policy.block_new_downloads:
            blocking.append("New downloads are blocked by policy")
        if not self._policy.master_enabled:
            blocking.append("Master downloads switch is off")
        if self._channel_locked(channel):
            blocking.append(f"Channel {channel.label} is disabled by policy")
        if channel.admin_only:
            warnings.append("Channel is admin-only")
        if trust_remote_code and not self._policy.trust_remote_code:
            blocking.append("trust_remote_code is disabled by policy")
        if include_patterns and exclude_patterns:
            warnings.append("Both include and exclude patterns are set; include rules win in the executor")

        license_required = (
            bool(metadata.get("license") or metadata.get("gated"))
            if self._policy.require_license_acceptance
            else False
        )
        if license_required and not accept_license:
            blocking.append("License acceptance is required for this model")

        install_path = self._build_install_path(channel, model_id, revision)
        runtime_by_channel = {
            "core_spacy": "spacy",
            "core_gguf_external": "local_gguf",
            "core_embeddings": "transformers_direct",
            "core_rerankers": "transformers_direct",
            "core_onnx": "transformers_direct",
        }
        detected_runtime = runtime_by_channel.get(channel.id, "vllm")
        detected_modality = next(iter(channel.modalities), "text")
        return ModelDownloadValidation(
            allowed=not blocking,
            channel_id=channel.id,
            model_id=model_id,
            revision=revision,
            storage_key=channel.storage_key,
            install_path=str(install_path),
            detected_runtime=detected_runtime,
            detected_modality=detected_modality,
            warnings=tuple(warnings),
            blocking_reasons=tuple(blocking),
            license_required=license_required,
            trust_remote_code_allowed=self._policy.trust_remote_code,
            metadata=metadata,
        )

    async def start_download(self, request: Mapping[str, Any], user: Mapping[str, Any]) -> dict[str, Any]:
        await self.initialize()
        if (
            not str(user.get("tenant_id") or "").strip()
            or str(user.get("tenant_id")).strip() == "default"
            or not str(user.get("user_id") or "").strip()
        ):
            raise ModelOrchestratorError(
                E_PERM, "Verified download tenant and owner required"
            )
        if not self._policy.master_enabled or self._policy.block_new_downloads:
            raise ModelOrchestratorError(
                E_PERM,
                "Downloads are blocked by policy",
                {
                    "master_enabled": self._policy.master_enabled,
                    "block_new_downloads": self._policy.block_new_downloads,
                },
            )
        download_method = str(request.get("download_method") or "hf_hub").strip()
        if download_method not in {"hf_hub", "direct_https"}:
            raise ModelOrchestratorError(E_INVALID, "Unsupported model download method")
        if download_method == "direct_https":
            # Direct transfer is allowed only for exact reviewed source revisions
            # and explicit file selection. This does not relax license validation.
            reviewed = str(request.get("validated_revision") or "").strip()
            if not re.fullmatch(r"[a-fA-F0-9]{40}", reviewed):
                raise ModelOrchestratorError(E_VERIFY, "Direct HTTPS requires a pinned reviewed revision")
            if not request.get("include_patterns"):
                raise ModelOrchestratorError(E_VERIFY, "Direct HTTPS requires explicit curated file patterns")
        model_id = str(request.get("model_id") or "").strip()
        revision = request.get("revision")
        reviewed_revision = str(
            request.get("validated_revision") or ""
        ).strip() or None
        validation_revision = reviewed_revision or revision
        validation = await self.validate_download(
            model_id=model_id,
            revision=validation_revision,
            channel_id=request.get("channel_id"),
            trust_remote_code=bool(request.get("trust_remote_code", False)),
            accept_license=bool(request.get("accept_license", False)),
            include_patterns=request.get("include_patterns"),
            exclude_patterns=request.get("exclude_patterns"),
        )
        if validation.blocking_reasons:
            raise ModelOrchestratorError(
                E_LICENSE if validation.license_required else E_PERM,
                "; ".join(validation.blocking_reasons),
                validation.to_dict(),
            )
        resolved_revision = (
            str(validation.metadata.get("resolved_revision") or "").strip()
            or validation_revision
        )
        if reviewed_revision and resolved_revision != reviewed_revision:
            raise ModelOrchestratorError(
                E_VERIFY,
                "Validated model revision changed before queueing",
                {
                    "reviewed_revision": reviewed_revision,
                    "resolved_revision": resolved_revision,
                },
            )
        install_channel = self._channels[validation.channel_id]
        # A reviewed revision is an explicit immutable selection, even when
        # the optional caller "revision" was omitted. Do not queue a pinned
        # model into the shared "main" publication slot: it can otherwise
        # overwrite a different reviewed revision without changing the job's
        # recorded revision. Preserve legacy main-slot behavior only for
        # unreviewed requests that never supplied a revision.
        installation_revision = reviewed_revision or revision
        expected_root = self.models_root
        install_path = self._build_install_path(
            install_channel,
            model_id,
            installation_revision,
        )

        def validate_target() -> None:
            self._require_current_library_root(expected_root)
            if self._build_install_path(install_channel, model_id, installation_revision) != install_path:
                raise ModelOrchestratorError(E_COMPAT, "Model installation target changed; retry download")
        job = ModelDownloadJob(
            job_id=f"mdl-{uuid.uuid4()}",
            model_id=model_id,
            revision=resolved_revision,
            channel_id=validation.channel_id,
            storage_key=validation.storage_key,
            requested_by=str(user.get("user_id") or user.get("username") or "unknown"),
            tenant_id=str(user.get("tenant_id") or "").strip() or None,
            trust_remote_code=bool(request.get("trust_remote_code", False)),
            license_accepted=bool(request.get("accept_license", False)),
            include_patterns=list(request.get("include_patterns") or []) or None,
            exclude_patterns=list(request.get("exclude_patterns") or []) or None,
            pin=bool(request.get("pin", False)),
            force_redownload=bool(request.get("force_redownload", False)),
            download_method=download_method,
            detected_runtime=validation.detected_runtime,
            detected_modality=validation.detected_modality,
            install_path=str(install_path),
            message="Queued for download",
        )
        row = await self._repository.create_job(
            job.to_dict(),
            max_attempts=self._worker_settings.max_attempts,
            validate_target=validate_target,
        )
        logger.info("model_download_job_queued job_id=%s model_id=%s", job.job_id, model_id)
        return self._job_payload(row)

    def _require_current_library_root(self, expected_root: Path) -> None:
        """Reject stale service configuration rather than silently retarget work."""
        if self.models_root != expected_root or self._orchestrator.models_root != expected_root:
            raise ModelOrchestratorError(E_COMPAT, "Model library changed; retry with current settings")
        if not self._explicit_models_root:
            configured = _load_orchestrator_settings()
            root = Path(str(
                configured.get("models_root") or os.getenv("KAREN_MODELS_ROOT") or "models"
            ))
            if not root.is_absolute():
                root = Path.cwd() / root
            if root != expected_root:
                raise ModelOrchestratorError(
                    E_COMPAT, "Model library configuration changed; reload runtime settings",
                )

    def _validated_removal_target(
        self, model_id: str, entry: Mapping[str, Any],
    ) -> str:
        """Match the stored installation alias, not the remote resolved revision."""
        path = Path(str(entry.get("install_path") or ""))
        channel = next(
            (item for item in self._channels.values()
             if item.storage_key == entry.get("storage_key")),
            None,
        )
        try:
            if channel is None or not path.is_absolute() or path != path.resolve():
                raise ValueError("Unverified target")
            root = self.models_root / channel.storage_key
            if channel.id == "core_spacy":
                expected = self._build_install_path(channel, model_id, None)
            else:
                namespace = self._build_install_path(channel, model_id, None).parent
                revision = path.relative_to(namespace).as_posix()
                expected = self._build_install_path(channel, model_id, revision)
            if path != expected or not path.is_relative_to(root):
                raise ValueError("Unverified target")
        except (ValueError, OSError, RuntimeError) as exc:
            raise ModelOrchestratorError(
                E_INVALID, "Model installation target cannot be verified"
            ) from exc
        return str(path)

    async def _reserve_native_installation_reference(
        self, *, reference_id: str, runtime_owner_id: str,
        model_id: str, selected_path: str,
    ) -> dict[str, Any]:
        """Bind a native selection to the current governed installation.

        Internal admission prerequisite only. RuntimePolicy must separately
        authorize the exact target. Do not invoke from a live loader until
        reference release and all installation writers are qualified.
        """
        if not isinstance(selected_path, str) or not selected_path:
            raise ModelOrchestratorError(E_INVALID, "Native installation identity required")
        expected_root = self.models_root
        expected = await self._orchestrator.snapshot_registry_entry(model_id)
        if expected is None:
            raise ModelOrchestratorError(E_NOT_FOUND, "Model installation not found")

        def validate(entry: Mapping[str, Any]) -> None:
            self._require_current_library_root(expected_root)
            if (
                entry.get("storage_key") != self._channels["core_runtime_transformers"].storage_key
                or entry.get("model_id", model_id) != model_id
            ):
                raise ModelOrchestratorError(E_COMPAT, "Native installation identity changed")
            target = self._validated_removal_target(model_id, entry)
            if selected_path != target:
                raise ModelOrchestratorError(E_INVALID, "Native installation target cannot be verified")
            path = Path(target)
            try:
                if path.resolve(strict=True) != path or not path.is_dir():
                    raise ValueError("Native installation directory unavailable")
            except (OSError, ValueError, RuntimeError) as exc:
                raise ModelOrchestratorError(
                    E_INVALID, "Native installation directory unavailable",
                ) from exc
            self._orchestrator.validate_removal_artifact_path(model_id, path)

        validate(expected)

        async def read_current_receipt() -> Optional[Mapping[str, Any]]:
            # The repository owns the cross-process mutation fence here.
            current = await self._orchestrator.snapshot_registry_entry(model_id)
            if current is not None:
                validate(current)
            return current

        return await self._repository.reserve_installation_reference(
            reference_id=reference_id, runtime_owner_id=runtime_owner_id,
            model_id=model_id, install_path=selected_path,
            installation_receipt=expected, read_current_receipt=read_current_receipt,
        )

    async def remove_model(
        self, *, model_id: str, delete_files: bool = True,
    ) -> RemoveResult:
        """Trusted runtime-admin lifecycle entry; no fabricated download lease."""
        await self.initialize()
        entry = await self._orchestrator.snapshot_registry_entry(model_id)
        if entry is None:
            raise ModelOrchestratorError(E_NOT_FOUND, "Model installation not found")
        # Metadata-only detach is allowed for historical installation receipts
        # even after a model-library change. It does not touch the filesystem.
        # Keep the stored identity for the same durable lifecycle fence.
        install_path = (
            self._validated_removal_target(model_id, entry)
            if delete_files else entry["install_path"]
        )
        async with self._repository.removal_guard(
            model_id=model_id, install_path=install_path,
        ) as available:
            if not available:
                raise ModelOrchestratorError(
                    E_COMPAT, "Model installation has outstanding lifecycle work"
                )
            current = await self._orchestrator.snapshot_registry_entry(model_id)
            # JSON encoding distinguishes booleans from numbers; Python
            # mapping equality alone cannot bind the exact receipt.
            if current is None or json.dumps(current, sort_keys=True) != json.dumps(entry, sort_keys=True):
                raise ModelOrchestratorError(
                    E_COMPAT, "Model installation changed; retry removal"
                )
            if delete_files:
                self._validated_removal_target(model_id, current)
            return await self._orchestrator.remove_model(
                model_id=model_id, delete_files=delete_files,
            )

    async def _reconcile_removal_operation(
        self, *, operation_id: str, actor_id: str, tenant_id: str,
        request_restore: bool = False,
    ) -> str:
        """Internal recovery slice, not an API or inference admission grant.

        Production activation requires separately qualified authorization and
        active-reference exclusion. Every milestone retains its reservation.
        A restoration decision commits before any reverse filesystem move.
        """
        async with self._repository.removal_recovery_guard(
            operation_id=operation_id, actor_id=actor_id, tenant_id=tenant_id,
        ) as recovery:
            if recovery is None:
                raise ModelOrchestratorError(E_COMPAT, "Removal recovery unavailable")
            operation = recovery.operation
            model_id = operation["model_id"]
            prior = operation["prior_registry_entry"]
            if operation["delete_files"] is not True:
                raise ModelOrchestratorError(E_INVALID, "Artifact recovery requires destructive removal intent")
            target = self._validated_removal_target(model_id, prior)
            self._orchestrator.validate_removal_artifact_path(model_id, Path(target))
            current = await self._orchestrator.snapshot_registry_entry(model_id)
            matches = current is not None and (
                json.dumps(current, sort_keys=True) == json.dumps(prior, sort_keys=True)
            )
            if current is not None and not matches:
                raise ModelOrchestratorError(E_COMPAT, "Removal registry evidence changed")
            state = operation["state"]
            store = self._publication_recovery

            async def filesystem(action, **kwargs):
                # A cancelled await cannot release the database fence while
                # the blocking filesystem operation is still running.
                task = asyncio.create_task(asyncio.to_thread(
                    action, operation=operation, models_root=self.models_root, **kwargs,
                ))
                cancelled = False
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        cancelled = True
                task.result()
                if cancelled:
                    raise asyncio.CancelledError

            if request_restore:
                if state not in ("quarantined", "restore_requested", "restored"):
                    raise ModelOrchestratorError(E_COMPAT, "Removal is not ready for restoration")
                if state == "quarantined":
                    if current is not None:
                        raise ModelOrchestratorError(E_COMPAT, "Removal registry is not detached")
                    await filesystem(store.verify_removal_artifacts, restored=False)
                    await recovery.advance("restore_requested")
                    return "restore_requested"
                # A lost response must not execute a new direction in the
                # restoration-request transaction.
                return state

            if state == "prepared":
                if current is None:
                    # An absent receipt can only be a replay of detachment
                    # after a proven quarantine. Never move a fresh source.
                    await filesystem(store.verify_removal_artifacts, restored=False)
                else:
                    await filesystem(store.quarantine_removal_artifacts)
                # Rewrite even when absent to settle a prior registry fsync
                # error before recording the durable milestone.
                await self._orchestrator.replace_registry_entry(model_id, None)
                await recovery.advance("quarantined")
                return "quarantined"
            if state == "restore_requested":
                await filesystem(store.restore_removal_artifacts)
                await self._orchestrator.replace_registry_entry(model_id, prior)
                await recovery.advance("restored")
                return "restored"
            if state == "quarantined" and current is None:
                await filesystem(store.verify_removal_artifacts, restored=False)
                return state
            if state == "restored" and matches:
                await filesystem(store.verify_removal_artifacts, restored=True)
                return state
            raise ModelOrchestratorError(E_COMPAT, "Removal recovery evidence is ambiguous")

    async def _require_mutable_job(self, job_id: str, action: str) -> dict[str, Any]:
        row = await self._repository.get_job(job_id)
        if row is None:
            raise ModelOrchestratorError(E_INVALID, "Job not found", {"job_id": job_id})
        raise ModelOrchestratorError(
            E_PERM,
            f"Job cannot be {action}",
            {"job_id": job_id, "status": row.get("status")},
        )

    async def control_owned_job(
        self, *, action: str, job_id: str, tenant_id: str, user_id: str
    ) -> Optional[dict[str, Any]]:
        """Use the canonical worker state transitions with SQL-atomic ownership."""
        if action not in ("cancel", "pause", "resume"):
            raise ValueError("Unsupported model job action")
        if not job_id or not tenant_id or tenant_id == "default" or not user_id:
            raise PermissionError("verified_model_download_owner_required")
        await self.initialize()
        transition = {
            "cancel": self._repository.cancel_job,
            "pause": self._repository.pause_job,
            "resume": self._repository.resume_job,
        }[action]
        updated = await transition(job_id, tenant_id=tenant_id, user_id=user_id)
        if updated is None:
            return None
        return await self.get_owned_job(
            job_id=job_id, tenant_id=tenant_id, user_id=user_id
        )

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        await self.initialize()
        row = await self._repository.cancel_job(job_id)
        return self._job_payload(row) if row is not None else await self._require_mutable_job(job_id, "cancelled")

    async def pause_job(self, job_id: str) -> dict[str, Any]:
        await self.initialize()
        row = await self._repository.pause_job(job_id)
        return self._job_payload(row) if row is not None else await self._require_mutable_job(job_id, "paused")

    async def resume_job(self, job_id: str) -> dict[str, Any]:
        await self.initialize()
        row = await self._repository.resume_job(job_id)
        return self._job_payload(row) if row is not None else await self._require_mutable_job(job_id, "resumed")

    async def claim_publication_recovery(self, worker_id: str) -> Optional[dict[str, Any]]:
        """Claim interrupted publication work regardless of new-download policy switches."""
        await self.initialize()
        return await self._repository.claim_expired_promotion_for_recovery(
            worker_id=worker_id,
            lease_seconds=self._worker_settings.lease_seconds,
        )

    async def claim_next_job(self, worker_id: str) -> Optional[dict[str, Any]]:
        await self.initialize()
        if (
            not self._policy.master_enabled
            or self._policy.block_new_downloads
            or self._policy.pause_active_downloads
        ):
            return None
        return await self._repository.claim_next(
            worker_id=worker_id,
            lease_seconds=self._worker_settings.lease_seconds,
            retry_base_seconds=self._worker_settings.retry_base_seconds,
        )

    async def heartbeat_claim(self, job_id: str, lease_token: str) -> bool:
        return await self._repository.heartbeat(
            job_id=job_id,
            lease_token=lease_token,
            lease_seconds=self._worker_settings.lease_seconds,
        )

    async def release_claim_for_shutdown(self, job_id: str, lease_token: str) -> None:
        await self._repository.release_for_shutdown(
            job_id=job_id,
            lease_token=lease_token,
            retry_delay_seconds=self._worker_settings.retry_base_seconds,
        )

    async def fail_claim(self, job_id: str, lease_token: str, error: BaseException) -> None:
        await self._repository.fail_or_retry(
            job_id=job_id,
            lease_token=lease_token,
            error=f"{type(error).__name__}: {error}",
            retry_base_seconds=self._worker_settings.retry_base_seconds,
        )

    async def defer_publication_recovery_retry(
        self,
        job_id: str,
        lease_token: str,
        error: BaseException,
    ) -> None:
        released = await self._repository.defer_publication_recovery_retry(
            job_id=job_id,
            lease_token=lease_token,
            error=f"{type(error).__name__}: {error}",
            retry_base_seconds=self._worker_settings.retry_base_seconds,
        )
        if not released:
            logger.warning(
                "model_download_publication_recovery_defer_rejected job_id=%s",
                job_id,
            )

    async def execute_claimed_job(self, claim: Mapping[str, Any]) -> None:
        job_id = str(claim["job_id"])
        lease_token = str(claim["lease_token"])
        stage_root = self._stage_root(job_id, lease_token)
        stage_models_root = stage_root / "models"
        stage_registry = stage_root / "llm_registry.json"
        await asyncio.to_thread(stage_models_root.mkdir, parents=True, exist_ok=True)

        staging_orchestrator = ModelOrchestratorService(
            {
                "models_root": str(stage_models_root),
                "registry_path": str(stage_registry),
                "max_concurrent_downloads": 1,
                "enable_license_tracking": True,
            }
        )
        request = DownloadRequest(
            model_id=str(claim["model_id"]),
            revision=claim.get("revision"),
            include_patterns=claim.get("include_patterns"),
            exclude_patterns=claim.get("exclude_patterns"),
            pin=bool(claim.get("pin", False)),
            force_redownload=bool(claim.get("force_redownload", False)),
            download_method=str(claim.get("download_method") or "hf_hub"),
            storage_key=claim.get("storage_key"),
        )
        started = time.perf_counter()
        try:
            result = await staging_orchestrator.download_model(request)
        except asyncio.CancelledError:
            logger.warning("model_download_execution_cancelled job_id=%s", job_id)
            raise
        except Exception:
            await asyncio.to_thread(self._safe_remove_tree, stage_root)
            raise

        if not await self._repository.lease_is_valid(job_id=job_id, lease_token=lease_token):
            await asyncio.to_thread(self._safe_remove_tree, stage_root)
            logger.warning("model_download_promotion_fenced job_id=%s", job_id)
            return

        staged_path = Path(result.install_path)
        final_path = Path(str(claim.get("install_path") or ""))
        if not str(claim.get("install_path") or "").strip():
            channel = self._channels[str(claim["channel_id"])]
            final_path = self._build_install_path(channel, str(claim["model_id"]), claim.get("revision"))

        result_payload = {
            "model_id": result.model_id,
            "install_path": str(final_path),
            "total_size": result.total_size,
            "files_downloaded": result.files_downloaded,
            "duration_seconds": max(result.duration_seconds, time.perf_counter() - started),
            "status": result.status,
            "download_method": request.download_method,
        }

        journal: Optional[ModelDownloadPublicationJournal] = None
        completed_inside_transaction = False
        handled_error: Optional[BaseException] = None
        try:
            async with self._repository.publication_guard(
                job_id=job_id,
                lease_token=lease_token,
                install_path=str(final_path),
            ) as publication:
                if publication is None:
                    await asyncio.to_thread(self._safe_remove_tree, stage_root)
                    logger.warning("model_download_publication_fenced job_id=%s", job_id)
                    return

                prior_registry = await self._orchestrator.snapshot_registry_entry(str(claim["model_id"]))
                staging_entry = await staging_orchestrator.snapshot_registry_entry(str(claim["model_id"]))
                if not staging_entry:
                    raise RuntimeError(
                        f"Staging registry entry missing for promoted model: {claim['model_id']}"
                    )
                if staging_entry.get("artifact_sha256"):
                    # Bind the same installation evidence to the existing durable
                    # completed-job result and its publication recovery journal.
                    result_payload.update({
                        "revision": staging_entry["revision"],
                        "artifact_sha256": staging_entry["artifact_sha256"],
                        "artifact_digest_schema": staging_entry["artifact_digest_schema"],
                    })
                journal = await asyncio.to_thread(
                    self._publication_recovery.create_journal,
                    stage_root=stage_root,
                    staged_path=staged_path,
                    final_path=final_path,
                    job_id=job_id,
                    source_lease_token=lease_token,
                    model_id=str(claim["model_id"]),
                    result_payload=result_payload,
                    prior_registry_entry=prior_registry,
                    base_registry_entry=staging_entry,
                )
                try:
                    await asyncio.to_thread(
                        self._publication_recovery.promote,
                        journal=journal,
                        staged_path=staged_path,
                    )
                    await self._orchestrator.replace_registry_entry(
                        journal.model_id,
                        journal.expected_registry_entry,
                    )
                    await publication.complete(result_payload)
                    completed_inside_transaction = True
                except BaseException as exc:
                    compensated = await self._compensate_publication(journal, stage_root)
                    if not compensated:
                        raise ModelDownloadPublicationRecoveryRequired(
                            f"Publication compensation requires durable recovery for {job_id}"
                        ) from exc
                    await publication.abort_for_retry(
                        error=f"{type(exc).__name__}: {exc}",
                        retry_base_seconds=self._worker_settings.retry_base_seconds,
                    )
                    handled_error = exc
        except ModelDownloadPublicationRecoveryRequired as exc:
            await self._defer_publication_recovery(job_id, lease_token, exc)
            raise
        except BaseException as exc:
            if completed_inside_transaction:
                recovery_error = ModelDownloadPublicationRecoveryRequired(
                    f"Publication transaction did not commit for {job_id}: {type(exc).__name__}: {exc}"
                )
                await self._defer_publication_recovery(job_id, lease_token, recovery_error)
                raise recovery_error from exc
            raise

        if handled_error is not None:
            logger.warning(
                "model_download_publication_compensated job_id=%s error_type=%s",
                job_id,
                type(handled_error).__name__,
            )
            if isinstance(handled_error, asyncio.CancelledError):
                raise handled_error
            return

        if journal is None:
            raise RuntimeError(f"Publication journal missing after completed transaction: {job_id}")
        await self._cleanup_committed_publication(journal, stage_root)
        await self._refresh_discovery(job_id)
        logger.info("model_download_job_completed job_id=%s install_path=%s", job_id, final_path)

    async def recover_interrupted_publication(self, claim: Mapping[str, Any]) -> None:
        job_id = str(claim["job_id"])
        recovery_lease = str(claim["lease_token"])
        source_lease = str(claim.get("interrupted_lease_token") or "")
        install_path = str(claim.get("install_path") or "")
        model_id = str(claim.get("model_id") or "")
        stage_root = self._stage_root(job_id, source_lease)
        completed_inside_transaction = False
        journal: Optional[ModelDownloadPublicationJournal] = None

        try:
            try:
                journal = await asyncio.to_thread(self._publication_recovery.load_journal, stage_root)
            except Exception as exc:
                logger.error(
                    "model_download_publication_recovery_receipt_missing job_id=%s source_lease=%s",
                    job_id,
                    source_lease,
                )
                raise ModelDownloadPublicationRecoveryRequired(
                    f"Publication recovery receipt unavailable for {job_id}: {type(exc).__name__}: {exc}"
                ) from exc

            if (
                journal.job_id != job_id
                or journal.source_lease_token != source_lease
                or journal.model_id != model_id
                or journal.install_path != install_path
            ):
                logger.error(
                    "model_download_publication_recovery_identity_mismatch job_id=%s source_lease=%s",
                    job_id,
                    source_lease,
                )
                raise ModelDownloadPublicationRecoveryRequired(
                    f"Publication recovery receipt does not match durable job identity: {job_id}"
                )

            async with self._repository.publication_guard(
                job_id=job_id,
                lease_token=recovery_lease,
                install_path=install_path,
            ) as publication:
                if publication is None:
                    return
                current_registry = await self._orchestrator.snapshot_registry_entry(model_id)
                final_matches = await asyncio.to_thread(
                    self._publication_recovery.marker_matches_final,
                    journal,
                )
                registry_matches = self._publication_recovery.registry_entry_matches(
                    current_registry,
                    journal,
                )
                if final_matches and registry_matches:
                    await publication.complete(journal.result_payload)
                    completed_inside_transaction = True
                else:
                    compensated = await self._compensate_publication(journal, stage_root)
                    if not compensated:
                        raise ModelDownloadPublicationRecoveryRequired(
                            f"Interrupted publication compensation is unsafe for {job_id}"
                        )
                    await publication.abort_for_retry(
                        error=(
                            "Interrupted publication evidence was incomplete; "
                            "compensated=True; queued for clean retry"
                        ),
                        retry_base_seconds=self._worker_settings.retry_base_seconds,
                    )
                    logger.warning(
                        "model_download_publication_recovery_requeued job_id=%s final_matches=%s registry_matches=%s compensated=True",
                        job_id,
                        final_matches,
                        registry_matches,
                    )
                    return
        except BaseException as exc:
            if completed_inside_transaction:
                recovery_error = ModelDownloadPublicationRecoveryRequired(
                    f"Recovered publication transaction did not commit for {job_id}: {type(exc).__name__}: {exc}"
                )
                await self._defer_publication_recovery(job_id, recovery_lease, recovery_error)
                raise recovery_error from exc
            raise

        if journal is None:
            return
        await self._cleanup_committed_publication(journal, stage_root)
        await self._refresh_discovery(job_id)
        logger.info(
            "model_download_publication_recovered job_id=%s source_lease=%s",
            job_id,
            source_lease,
        )

    async def _compensate_publication(
        self,
        journal: ModelDownloadPublicationJournal,
        stage_root: Path,
    ) -> bool:
        current_registry = await self._orchestrator.snapshot_registry_entry(journal.model_id)
        registry_safe = False
        if self._publication_recovery.registry_entry_matches(current_registry, journal):
            await self._orchestrator.replace_registry_entry(
                journal.model_id,
                journal.prior_registry_entry,
            )
            registry_safe = True
        elif current_registry == journal.prior_registry_entry:
            registry_safe = True

        filesystem_safe = await asyncio.to_thread(
            self._publication_recovery.rollback_filesystem,
            journal=journal,
            stage_root=stage_root,
        )
        return registry_safe and filesystem_safe

    async def _cleanup_committed_publication(
        self,
        journal: ModelDownloadPublicationJournal,
        stage_root: Path,
    ) -> None:
        try:
            await asyncio.to_thread(
                self._publication_recovery.cleanup_committed,
                journal=journal,
                stage_root=stage_root,
            )
        except Exception as exc:
            logger.warning(
                "model_download_publication_cleanup_degraded job_id=%s error=%s",
                journal.job_id,
                exc,
            )

    async def _defer_publication_recovery(
        self,
        job_id: str,
        lease_token: str,
        error: BaseException,
    ) -> None:
        try:
            released = await self._repository.release_publication_for_recovery(
                job_id=job_id,
                lease_token=lease_token,
                error=f"{type(error).__name__}: {error}",
            )
        except Exception:
            logger.exception("model_download_publication_recovery_release_failed job_id=%s", job_id)
            return
        if not released:
            logger.warning("model_download_publication_recovery_release_rejected job_id=%s", job_id)

    async def _refresh_discovery(self, job_id: str) -> None:
        try:
            await self._discovery_service.refresh_model_discovery()
        except Exception as exc:  # pragma: no cover - cache refresh only
            logger.warning("model_download_discovery_refresh_failed job_id=%s error=%s", job_id, exc)

    def _stage_root(self, job_id: str, lease_token: str) -> Path:
        return self.models_root / ".staging" / "model-downloads" / job_id / lease_token

    @staticmethod
    def _safe_remove_tree(path: Path) -> None:
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _recommendation_verification_error(error: Exception, source: str) -> str:
        """Actionable, redacted source diagnostics without weakening license gates."""
        if source == "model_registry":
            return "Local model registry metadata is unavailable or invalid. Repair the registry and retry."
        if not isinstance(error, ModelOrchestratorError):
            return "Model source metadata connectivity unavailable. Check backend network, DNS, TLS and retry."
        if error.code == E_COMPAT:
            return "Model metadata dependency is missing. Install huggingface_hub in the backend environment and restart."
        if error.code == E_PERM:
            return "Model source rejected access. Check Hugging Face credentials and repository permissions."
        if error.code == E_NOT_FOUND:
            return "Model repository or revision was not found. Verify the configured model ID."
        if error.code == E_QUOTA:
            return "Model source rate limit reached (HTTP 429). Retry later or configure authenticated Hugging Face access."
        if error.code == E_NET:
            detail = str(error.details.get("error_type") or "")
            http_status = error.details.get("http_status")
            if detail == "OfflineModeIsEnabled":
                return (
                    "Backend Hugging Face Hub offline mode is enabled. Set HF_HUB_OFFLINE=0 "
                    "(and DISABLE_HUGGINGFACE_HUB=0) for the API service and restart it."
                )
            if detail in {"ConnectTimeout", "ReadTimeout", "TimeoutException", "Timeout"}:
                return "Model source metadata request timed out. Check backend proxy and source reachability."
            if detail in {"SSLError", "SSLCertVerificationError", "SSLCertError"}:
                return "Model source TLS certificate validation failed. Check backend CA certificates and TLS proxy."
            if http_status in {500, 502, 503, 504}:
                return f"Model source returned HTTP {http_status}. Retry when the upstream service recovers."
            return "Model metadata request failed. Check backend internet access, proxy, DNS and TLS configuration."
        return "Model access terms could not be verified. Inspect backend model-download logs and retry."

    async def get_recommendations(
        self, *, tenant_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Return curated recommendations with tenant-qualified plugin installs.

        Ordinary core recommendations retain the model-registry projection.
        Pinned plugin models require a completed, licensed, safe-code download
        for the current tenant, never another tenant's shared registry entry.
        This is acquisition evidence only; the plugin/VoiceRuntime alone can
        confirm actual inference readiness.
        """
        config = load_model_download_recommendations()
        recommendations: list[dict[str, Any]] = []
        for raw in config.get("recommendations") or []:
            if not isinstance(raw, Mapping):
                continue
            item = dict(raw)
            model_id = str(item.get("model_id") or "").strip()
            if not model_id:
                continue

            entry = await self._orchestrator.snapshot_registry_entry(model_id)
            install_path = str((entry or {}).get("install_path") or "")
            # A stale registry entry or empty directory is not a published model.
            installed = bool(
                entry
                and install_path
                and not Path(install_path).is_symlink()
                and Path(install_path).is_dir()
                and any(
                    child.name != ".cache" and not child.is_symlink()
                    for child in Path(install_path).iterdir()
                )
            )

            lookup_source = (
                "remote_model_metadata"
                if self._policy.require_license_acceptance or entry is None
                else "model_registry"
            )

            # Enrich curated recommendations with the same canonical metadata
            # authority used by validation. Config provides the curated model
            # choice; remote/local model metadata provides license and gating truth.
            try:
                # A curated plugin model may require an exact upstream commit.
                # Never turn that pin into a moving branch-head recommendation.
                pinned_revision = str(item.get("revision") or "").strip() or None
                lookup_kwargs: dict[str, Any] = {
                    "refresh_remote": self._policy.require_license_acceptance,
                }
                if pinned_revision:
                    lookup_kwargs["revision"] = pinned_revision
                info = await self._orchestrator.get_model_info(
                    model_id, **lookup_kwargs
                )
                if pinned_revision and info.revision != pinned_revision:
                    raise ModelOrchestratorError(
                        E_VERIFY,
                        "Curated pinned model revision could not be verified",
                        {"model_id": model_id},
                    )
                item["metadata_verified"] = True
                item["verification_state"] = "verified"
                item["verification_source"] = lookup_source
                item["verification_error"] = None
                item["license"] = info.license
                resolved_revision = info.revision or "main"
                item["resolved_revision"] = resolved_revision
                item["license_url"] = (
                    f"https://huggingface.co/{model_id}/tree/"
                    f"{quote(str(resolved_revision), safe='')}"
                    if info.license or info.gated
                    else None
                )
                item["gated"] = bool(info.gated)
            except Exception as exc:
                logger.info(
                    "model_download_recommendation_metadata_unavailable model_id=%s error_type=%s",
                    model_id,
                    type(exc).__name__,
                )
                # A curated license label is not proof of current remote access
                # terms. Never promote it to a verified result after an outage.
                item["metadata_verified"] = False
                item["verification_state"] = "unavailable"
                item["verification_source"] = lookup_source
                item["verification_error"] = self._recommendation_verification_error(
                    exc, lookup_source
                )
                item["gated"] = bool(item.get("gated", False))
                item["resolved_revision"] = None

            pinned_revision = str(item.get("revision") or "").strip()
            plugin_channel = str(item.get("channel_id") or "").strip()
            if plugin_channel.startswith("plugin_") and pinned_revision:
                # Registry metadata is shared; it does not establish a
                # tenant-approved Pocket installation. Reuse the exact scoped
                # durable download receipt authority consumed by Pocket itself.
                installed = False
                install_path = ""
                if tenant_id:
                    receipts = await self.list_completed_model_installations(
                        tenant_id=tenant_id,
                        model_id=model_id,
                        revision=pinned_revision,
                        channel_id=plugin_channel,
                    )
                    root = Path(self.models_root)
                    if root.is_dir() and not root.is_symlink():
                        root = root.resolve()
                        for receipt in receipts:
                            snapshot = Path(str(receipt.get("install_path") or ""))
                            if (
                                receipt.get("status") != "completed"
                                or receipt.get("license_accepted") is not True
                                or receipt.get("trust_remote_code") is True
                                or not str(receipt.get("install_path") or "")
                                or snapshot.is_symlink()
                                or not snapshot.is_dir()
                            ):
                                continue
                            try:
                                if not snapshot.resolve().is_relative_to(root):
                                    continue
                            except (OSError, RuntimeError, ValueError):
                                continue
                            installed = True
                            install_path = str(snapshot)
                            break

            item["installed"] = installed
            item["install_path"] = install_path or None
            item["status"] = "installed" if installed else "available"
            # Supported transfer options come from runtime authority, not UI.
            methods = ["hf_hub"]
            if (
                isinstance(item.get("include_patterns"), list)
                and bool(item["include_patterns"])
                and re.fullmatch(r"[a-fA-F0-9]{40}", str(item.get("resolved_revision") or ""))
            ):
                methods.append("direct_https")
            item["download_methods"] = methods
            recommendations.append(item)
        essential = [item for item in recommendations if item.get("tier") == "essential"]
        return {
            "recommendations": recommendations,
            "essential_ready": bool(essential) and all(item["installed"] for item in essential),
            "essential_installed": sum(1 for item in essential if item["installed"]),
            "essential_total": len(essential),
        }

    async def get_runtime_telemetry(self) -> dict[str, Any]:
        """Compose model-download telemetry from canonical platform and model owners."""
        await self.initialize()

        resource_snapshot = await asyncio.to_thread(
            get_platform_resource_service().snapshot,
            disk_path=self.models_root,
        )
        storage_monitor = ModelStorageMonitor(self.models_root)
        storage_summary = await asyncio.to_thread(storage_monitor.get_storage_summary)
        jobs = await self._repository.list_jobs(limit=200)

        active_statuses = {
            "queued",
            "running",
            "promoting",
            "paused",
            "pause_requested",
        }
        active_jobs = [
            row for row in jobs if str(row.get("status") or "") in active_statuses
        ]
        failed_jobs = [
            row for row in jobs if str(row.get("status") or "") == "failed"
        ]
        concurrency_limit = await self.get_global_concurrency_limit()

        return {
            "resources": resource_snapshot.as_dict(),
            "storage": storage_summary,
            "workers": {
                "active_jobs": len(active_jobs),
                "failed_jobs": len(failed_jobs),
                "max_concurrent_downloads": concurrency_limit,
                "available_slots": max(0, concurrency_limit - len(active_jobs)),
            },
            "security": {
                "runtime_admin_required": True,
                "trust_remote_code": self._policy.trust_remote_code,
                "require_license_acceptance": self._policy.require_license_acceptance,
                "quarantine_failed_models": self._policy.quarantine_failed_models,
            },
        }

    async def get_storage_settings(self) -> dict[str, Any]:
        return {
            "models_root": str(self.models_root),
            "runtime_registry_root": str(self.runtime_registry_root),
            "registry_path": str(self._orchestrator.registry_path),
            "env_override": bool(os.getenv("KAREN_MODELS_ROOT")),
        }

    async def update_models_root(self, requested_root: str) -> dict[str, Any]:
        """Change the canonical model library for future downloads safely."""
        value = str(requested_root or "").strip()
        if not value:
            raise ModelOrchestratorError(E_INVALID, "Model library folder is required")

        expected_root = self.models_root
        async with self._repository.library_configuration_guard() as available:
            if not available:
                raise ModelOrchestratorError(
                    E_PERM, "Model library folder cannot change while installation work or references are outstanding",
                )
            self._require_current_library_root(expected_root)
            target = Path(value).expanduser().resolve()
            try:
                target.mkdir(parents=True, exist_ok=True)
                # Do not overwrite or remove an existing file at a fixed
                # probe name. A unique exclusive probe belongs to this call.
                probe = target / f".karen-write-test-{uuid.uuid4().hex}"
                with probe.open("x", encoding="utf-8") as handle:
                    handle.write("ok")
                probe.unlink()
            except OSError as exc:
                raise ModelOrchestratorError(
                    E_DISK, "Model library folder is not writable",
                    {"path": str(target), "error": str(exc)},
                ) from exc

            # Persist before projecting the new path. A failed write must
            # not advertise the requested root as the live local root.
            # A post-replace failure remains ambiguous; stale defaults fail
            # closed on their next admission via the persisted snapshot.
            try:
                update_config(
                    {
                        "model_download": {
                            **_load_orchestrator_settings(),
                            "models_root": str(target),
                            "runtime_registry_root": str(self.runtime_registry_root),
                            "registry_path": str(self._orchestrator.registry_path),
                            "max_concurrent_downloads": self._policy.max_concurrent_downloads,
                        }
                    }
                )
            except Exception as exc:
                raise ModelOrchestratorError(
                    E_DISK, "Model library settings could not be persisted",
                ) from exc
            self.models_root = target
            self._orchestrator.models_root = target
            if hasattr(self._discovery_service, "set_primary_root"):
                self._discovery_service.set_primary_root(target)
            logger.info("model_download_root_updated models_root=%s", target)
        return await self.get_storage_settings()

    async def get_installed_models(self, force_refresh: bool = False) -> dict[str, Any]:
        models = await self._discovery_service.discover_all_models(force_refresh=force_refresh)
        return {
            "models": [model.to_dict() for model in models],
            "total": len(models),
            "statistics": self._discovery_service.get_discovery_statistics(),
        }

    async def get_discovery_snapshot(self, force_refresh: bool = False) -> dict[str, Any]:
        if force_refresh:
            await self._discovery_service.refresh_model_discovery()
        return {
            "progress": asdict(self._discovery_service.get_discovery_progress()),
            "statistics": self._discovery_service.get_discovery_statistics(),
        }

    async def cleanup_finished_jobs(self, max_age_seconds: int = 86400) -> int:
        await self.initialize()
        return await self._repository.cleanup_finished_jobs(max_age_seconds=max_age_seconds)


_MODEL_DOWNLOAD_CONTROL_SERVICE: Optional[ModelDownloadControlService] = None


def get_model_download_control_service() -> ModelDownloadControlService:
    global _MODEL_DOWNLOAD_CONTROL_SERVICE
    if _MODEL_DOWNLOAD_CONTROL_SERVICE is None:
        _MODEL_DOWNLOAD_CONTROL_SERVICE = ModelDownloadControlService()
    return _MODEL_DOWNLOAD_CONTROL_SERVICE


def initialize_model_download_control_service(
    config: Optional[Dict[str, Any]] = None,
) -> ModelDownloadControlService:
    global _MODEL_DOWNLOAD_CONTROL_SERVICE
    _MODEL_DOWNLOAD_CONTROL_SERVICE = ModelDownloadControlService(config)
    return _MODEL_DOWNLOAD_CONTROL_SERVICE


__all__ = [
    "ModelDownloadPolicy",
    "ModelDownloadChannel",
    "ModelDownloadJob",
    "ModelDownloadValidation",
    "ModelDownloadControlService",
    "get_model_download_control_service",
    "initialize_model_download_control_service",
]
