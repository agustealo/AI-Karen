from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import copy
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from ai_karen_engine.core.intelligence.ml.contracts import (
    EncoderHealthStatus,
    SemanticEncoder,
    SemanticEncoding,
)
from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry
from ai_karen_engine.core.model_runtime.model_artifact_identity import (
    ArtifactObservation,
    CheckpointIntegrityError,
    VerifiedCheckpoint,
    observe_snapshot,
    snapshot_fingerprint,
)
from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorService

try:
    from ai_karen_engine.core.memory.signals.nlp_config import DistilBertConfig
except ImportError:
    from ai_karen_engine.core.intelligence.ml.distilbert_config import DistilBertConfig

try:
    from cachetools import TTLCache
except ImportError:
    class TTLCache(dict):
        def __init__(self, maxsize: int, ttl: float):
            super().__init__()
            self.maxsize = maxsize
            self.ttl = ttl
            self._expires: dict[Any, float] = {}

        def _purge_expired(self) -> None:
            now = time.time()
            expired = [key for key, deadline in self._expires.items() if deadline <= now]
            for key in expired:
                self._expires.pop(key, None)
                super().pop(key, None)

        def __contains__(self, key) -> bool:
            self._purge_expired()
            return super().__contains__(key)

        def __getitem__(self, key):
            self._purge_expired()
            return super().__getitem__(key)

        def get(self, key, default=None):
            self._purge_expired()
            return super().get(key, default)

        def __setitem__(self, key, value) -> None:
            self._purge_expired()
            if key not in self and len(self) >= self.maxsize:
                oldest_key = min(self._expires, key=self._expires.get)
                self._expires.pop(oldest_key, None)
                super().pop(oldest_key, None)
            self._expires[key] = time.time() + self.ttl
            super().__setitem__(key, value)

        def __len__(self) -> int:
            self._purge_expired()
            return super().__len__()

logger = logging.getLogger(__name__)

torch = None
AutoTokenizer = None
AutoModel = None
_TRANSFORMERS_STACK_STATUS: bool | None = None


def _ensure_transformers_stack() -> bool:
    global torch, AutoTokenizer, AutoModel, _TRANSFORMERS_STACK_STATUS
    if _TRANSFORMERS_STACK_STATUS is not None:
        return _TRANSFORMERS_STACK_STATUS
    try:
        torch = importlib.import_module("torch")
        transformers_module = importlib.import_module("transformers")
        AutoTokenizer = transformers_module.AutoTokenizer
        AutoModel = transformers_module.AutoModel
        _TRANSFORMERS_STACK_STATUS = True
    except Exception as exc:
        torch = None
        AutoTokenizer = None
        AutoModel = None
        _TRANSFORMERS_STACK_STATUS = False
        logger.info("Transformers stack unavailable; using fallback mode (%s)", exc)
    return _TRANSFORMERS_STACK_STATUS


def _default_huggingface_hub_dir() -> Path:
    return Path.home() / ".cache" / "huggingface" / "hub"


class DistilBertSemanticEncoder(SemanticEncoder):
    def __init__(self, config: DistilBertConfig | None = None, registry: MLModelRegistry | None = None) -> None:
        self.config = config or DistilBertConfig()
        self.registry = registry or MLModelRegistry()
        self.tokenizer = None
        self.model = None
        self._loaded_model_source: Path | None = None
        self._checkpoint_version = ""
        self._artifact_observation: ArtifactObservation | None = None
        self._verified_checkpoint: VerifiedCheckpoint | None = None
        self._checkpoint_metadata: dict[str, Any] = {}
        self._config_sha256 = ""
        self.device = None
        self.fallback_mode = False
        self.cache = TTLCache(maxsize=self.config.cache_size, ttl=self.config.cache_ttl)
        self.lock = threading.RLock()
        self._cache_hits = 0
        self._cache_misses = 0
        self._processing_times: list[float] = []
        self._error_count = 0
        self._last_error: str | None = None
        self._initialize()

    def _initialize(self) -> None:
        if not _ensure_transformers_stack():
            logger.info("DistilBERT encoder running in lightweight fallback mode")
            self.fallback_mode = True
            return
        try:
            self.device = self._setup_device()
            self.tokenizer, self.model = self._load_model()
            if self.tokenizer is None or self.model is None:
                self.fallback_mode = True
        except Exception as exc:
            logger.error("Failed to initialize DistilBERT encoder: %s", exc)
            self._last_error = str(exc)
            self._error_count += 1
            if self.config.enable_fallback:
                self.fallback_mode = True
            else:
                raise

    def _setup_device(self):
        if torch is None:
            return "cpu"
        try:
            if self.config.enable_gpu and torch.cuda.is_available():
                return torch.device("cuda")
        except Exception:
            pass
        return torch.device("cpu")

    def _load_model(self):
        try:
            checkpoint = ModelOrchestratorService.verify_local_checkpoint(self.config.model_name)
            resolved = (
                str(checkpoint.install_path) if checkpoint is not None else
                self._resolve_model_source(
                    self.config.model_name,
                    self.config.transformers_cache_dir,
                    self.config.hf_home,
                )
            )
            if resolved is None:
                logger.warning(
                    "DistilBERT local model unavailable; using configured fallback mode",
                    extra={
                        "model_name": self.config.model_name,
                        "local_model_root": self.config.local_model_root,
                    },
                )
                return None, None
            if AutoTokenizer is None or AutoModel is None:
                raise RuntimeError("Transformers library is unavailable")
            source = Path(resolved).absolute()
            observation = checkpoint.observation if checkpoint else None
            if checkpoint is None:
                try:
                    observation = observe_snapshot(source)
                except (OSError, CheckpointIntegrityError):
                    # Local HF-cache symlinks and unmanaged models may still
                    # execute, but have no verified checkpoint identity.
                    observation = None
            resolved = str(source.resolve(strict=True))
            config_sha256 = self._configuration_digest()
            tokenizer = AutoTokenizer.from_pretrained(
                resolved,
                local_files_only=True,
            )
            model = AutoModel.from_pretrained(
                resolved,
                local_files_only=True,
            )
            model.to(self.device)
            model.eval()
            for param in model.parameters():
                param.requires_grad = False
            if observation is not None and snapshot_fingerprint(source) != observation.fingerprint:
                raise CheckpointIntegrityError("Model artifact changed while loading")
            if self._configuration_digest() != config_sha256:
                raise CheckpointIntegrityError("Encoder configuration changed while loading")
            if checkpoint is not None:
                checkpoint = ModelOrchestratorService.revalidate_checkpoint_receipt(checkpoint)
            self._loaded_model_source = Path(resolved)
            self._verified_checkpoint = checkpoint
            self._artifact_observation = observation
            self._checkpoint_version = checkpoint.revision if checkpoint else ""
            self._config_sha256 = config_sha256
            self._checkpoint_metadata = {
                "checkpoint_provenance": checkpoint.provenance if checkpoint else "unverified",
                "repository_id": checkpoint.repository_id if checkpoint else "",
                "declared_upstream_revision": checkpoint.revision if checkpoint else "",
                "download_method": checkpoint.download_method if checkpoint else "",
                "artifact_sha256": observation.sha256 if observation else None,
                "artifact_digest_verified": checkpoint is not None,
                "config_sha256": config_sha256,
                "embedding_dimension": getattr(getattr(model, "config", None), "hidden_size", None),
                "pooling_strategy": self.config.pooling_strategy,
                "normalization": "l2",
                "revision_immutable": False,
            }
            return tokenizer, model
        except Exception as exc:
            logger.error("Failed to load local DistilBERT model: %s", exc)
            return None, None

    def _resolve_model_source(
        self,
        model_name: str,
        transformers_cache_dir: str,
        hf_home: str,
    ) -> str | None:
        huggingface_hub_dir = _default_huggingface_hub_dir()
        local_root = Path(self.config.local_model_root)
        # The canonical downloader publishes SHA-pinned revisions, not only
        # "main". Resolve exactly the model's owner/repository slot and prefer
        # an existing complete local snapshot. Never scan unrelated models.
        model_slot = model_name.replace("/", "--")
        slots = (
            [local_root / model_slot]
            if "/" in model_name
            else sorted(local_root.glob(f"*--{model_name}"))
        )
        orchestrator_matches = [
            revision
            for slot in slots
            if slot.is_dir() and not slot.is_symlink()
            for revision in sorted(slot.iterdir())
            if revision.is_dir()
            and not revision.is_symlink()
            and (revision / "config.json").is_file()
        ]
        candidate_dirs = [
            Path(self.config.local_model_root) / model_name,
            *orchestrator_matches,
            Path(transformers_cache_dir) / model_name if transformers_cache_dir else None,
            Path(transformers_cache_dir) / "models--" / model_name if transformers_cache_dir else None,
            Path(transformers_cache_dir) / "hub" / f"models--{model_name.replace('/', '--')}" if transformers_cache_dir else None,
            Path(hf_home) / "hub" / f"models--{model_name.replace('/', '--')}" if hf_home else None,
            huggingface_hub_dir / f"models--{model_name.replace('/', '--')}",
        ]
        for candidate in candidate_dirs:
            if candidate and candidate.exists():
                if (candidate / "config.json").exists():
                    return str(candidate)
                snapshots_dir = candidate / "snapshots"
                if snapshots_dir.exists():
                    for snapshot in sorted(snapshots_dir.iterdir()):
                        if (snapshot / "config.json").exists():
                            return str(snapshot)
        return None

    def _configuration_digest(self) -> str:
        # Reuse the canonical diagnostic configuration identity.
        from ai_karen_engine.core.intelligence.ml.evaluation.contracts import diagnostic_sha256

        return diagnostic_sha256(self.config.model_dump(mode="json"))

    def _ensure_identity_current(self) -> None:
        """Check cheap filesystem/config identity; never rehash weights per request."""
        with self.lock:
            if self.fallback_mode:
                return
            try:
                if self._config_sha256 and self._configuration_digest() != self._config_sha256:
                    raise CheckpointIntegrityError("Encoder configuration changed; reload required")
                if self._verified_checkpoint is not None:
                    self._verified_checkpoint = ModelOrchestratorService.revalidate_checkpoint_receipt(
                        self._verified_checkpoint
                    )
                if self._artifact_observation is not None and (
                    self._loaded_model_source is None
                    or snapshot_fingerprint(self._loaded_model_source) != self._artifact_observation.fingerprint
                ):
                    raise CheckpointIntegrityError("Model artifact changed; reload required")
            except (OSError, CheckpointIntegrityError):
                # Do not relabel old in-memory weights or cached observations
                # as a replacement model. Reload is an explicit lifecycle step.
                self.fallback_mode = True
                self._checkpoint_version = ""
                self._checkpoint_metadata = {}
                self._artifact_observation = None
                self._verified_checkpoint = None
                self.cache.clear()
                self._last_error = "encoder_identity_changed_reload_required"
                self._error_count += 1

    def _identity_metadata(self, fallback: bool = False) -> dict[str, Any]:
        if fallback:
            return {"checkpoint_provenance": "unavailable", "artifact_digest_verified": False}
        return dict(self._checkpoint_metadata)

    async def encode(self, text: str) -> SemanticEncoding:
        if not text or not text.strip():
            return SemanticEncoding(vector=[], dimensions=0, model_id="", model_version="", fallback_used=True,
                                    metadata=self._identity_metadata(fallback=True))
        self._ensure_identity_current()
        cache_key = self._get_cache_key(text)
        with self.lock:
            cached = self.cache.get(cache_key)
            # Legacy cache observations without their original receipt cannot
            # acquire the current loaded model identity. No new cache writer.
            if (
                not self.fallback_mode
                and isinstance(cached, SemanticEncoding)
                and self._checkpoint_version
                and not cached.fallback_used
                and cached.normalized
                and cached.model_id == self.config.model_name
                and cached.model_version == self._checkpoint_version
                and cached.metadata == self._identity_metadata()
                and cached.dimensions == len(cached.vector)
                and cached.dimensions > 0
            ):
                self._cache_hits += 1
                return copy.deepcopy(cached)
            self._cache_misses += 1

        start = time.time()
        try:
            if self.fallback_mode or not self.model:
                embedding = []
                used_fallback = True
                model_id = "unavailable"
            else:
                # The encoder owns this vector contract. Never label raw
                # pooled vectors as normalized, or emit invalid vectors.
                embedding = self._normalize_embedding(
                    await self._generate_embedding(text)
                )
                self._ensure_identity_current()
                if self.fallback_mode:
                    embedding = []
                    used_fallback = True
                    model_id = "unavailable"
                else:
                    expected_dimension = self._checkpoint_metadata.get("embedding_dimension")
                    if expected_dimension is not None and expected_dimension != len(embedding):
                        raise ValueError("Encoder embedding dimension differs from loaded model")
                    used_fallback = False
                    model_id = self.config.model_name
            latency = (time.time() - start) * 1000.0
            return SemanticEncoding(
                vector=embedding,
                dimensions=len(embedding),
                model_id=model_id,
                model_version="" if used_fallback else self._checkpoint_version,
                normalized=not used_fallback,
                fallback_used=used_fallback,
                latency_ms=latency,
                metadata=self._identity_metadata(fallback=used_fallback),
            )
        except Exception as exc:
            logger.error("Encode failed: %s", exc)
            self._error_count += 1
            self._last_error = str(exc)
            if not self.fallback_mode and self.config.enable_fallback:
                latency = (time.time() - start) * 1000.0
                return SemanticEncoding(
                    vector=[],
                    dimensions=0,
                    model_id="unavailable",
                    model_version="",
                    fallback_used=True,
                    latency_ms=latency,
                    metadata=self._identity_metadata(fallback=True),
                )
            raise

    async def encode_batch(self, texts: list[str]) -> list[SemanticEncoding]:
        return [await self.encode(text) for text in texts]

    async def _generate_embedding(self, text: str) -> list[float]:
        if self.tokenizer is None:
            raise RuntimeError("Tokenizer not initialized")
        inputs = self.tokenizer(text, truncation=True, padding=True, return_tensors="pt", max_length=self.config.max_length)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        loop = asyncio.get_event_loop()
        outputs = await loop.run_in_executor(None, self._model_forward, inputs)
        if self.config.pooling_strategy == "mean":
            embeddings = outputs.last_hidden_state.mean(dim=1).squeeze()
        elif self.config.pooling_strategy == "masked_mean":
            # Sentence-embedding models require attention-mask-aware pooling.
            hidden = outputs.last_hidden_state
            mask = inputs["attention_mask"].unsqueeze(-1).to(hidden.dtype)
            embeddings = (
                (hidden * mask).sum(dim=1)
                / mask.sum(dim=1).clamp(min=1e-9)
            ).squeeze(0)
        elif self.config.pooling_strategy == "cls":
            embeddings = outputs.last_hidden_state[:, 0, :].squeeze()
        elif self.config.pooling_strategy == "max":
            embeddings = outputs.last_hidden_state.max(dim=1)[0].squeeze()
        else:
            embeddings = outputs.last_hidden_state.mean(dim=1).squeeze()
        return embeddings.cpu().numpy().tolist()

    def _model_forward(self, inputs):
        if self.model is None:
            raise RuntimeError("Model not initialized")
        if torch is not None:
            with torch.no_grad():
                return self.model(**inputs)
        return self.model(**inputs)

    def _normalize_embedding(self, embedding: list[float]) -> list[float]:
        """Return a genuine unit vector or refuse invalid model output."""
        arr = np.asarray(embedding, dtype=np.float64)
        if arr.ndim != 1 or arr.size == 0 or not np.isfinite(arr).all():
            raise ValueError("DistilBERT embedding is malformed or non-finite")
        norm = float(np.linalg.norm(arr))
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("DistilBERT embedding cannot be normalized")
        return (arr / norm).tolist()

    def _get_cache_key(self, text: str) -> str:
        config_hash = self._config_sha256
        artifact_hash = self._checkpoint_metadata.get("artifact_sha256") or ""
        return f"distilbert:{config_hash}:{artifact_hash}:{hashlib.sha256(text.encode()).hexdigest()}"

    async def health(self) -> dict[str, Any]:
        self._ensure_identity_current()
        with self.lock:
            cache_total = self._cache_hits + self._cache_misses
            cache_hit_rate = self._cache_hits / cache_total if cache_total > 0 else 0.0
            avg_processing_time = sum(self._processing_times) / len(self._processing_times) if self._processing_times else 0.0
            status = EncoderHealthStatus.DEGRADED.value if self.fallback_mode else EncoderHealthStatus.READY.value
            return {
                "status": status,
                "model_loaded": self.model is not None,
                "fallback_mode": self.fallback_mode,
                "device": str(self.device) if self.device else "unknown",
                "cache_size": len(self.cache),
                "cache_hit_rate": cache_hit_rate,
                "avg_processing_time": avg_processing_time,
                "error_count": self._error_count,
                "last_error": self._last_error,
            }

    async def observe_artifact_sha256(self) -> str | None:
        """Hash the resolved local source on explicit diagnostic demand only.

        This is an observation of disk content, not an attestation of loaded
        weights or a guarantee against concurrent artifact replacement.
        """
        self._ensure_identity_current()
        source = self._loaded_model_source
        if source is None or self.model is None or self.fallback_mode:
            return None
        try:
            observed = await asyncio.to_thread(observe_snapshot, source)
        except (OSError, CheckpointIntegrityError):
            return None
        self._ensure_identity_current()
        return None if self.fallback_mode else observed.sha256

    async def metadata(self) -> dict[str, Any]:
        self._ensure_identity_current()
        return {
            "model_id": "unavailable" if self.fallback_mode else self.config.model_name,
            # Match the revision carried by encode() and encode_batch().
            # An unresolved checkpoint remains empty, never a synthetic version.
            "model_version": "" if self.fallback_mode else self._checkpoint_version,
            "fallback_used": self.fallback_mode,
            "device": str(self.device) if self.device else "unknown",
            **self._identity_metadata(fallback=self.fallback_mode),
        }

    def clear_cache(self) -> None:
        with self.lock:
            self.cache.clear()

    def reset_metrics(self) -> None:
        with self.lock:
            self._cache_hits = 0
            self._cache_misses = 0
            self._processing_times = []
            self._error_count = 0
            self._last_error = None
