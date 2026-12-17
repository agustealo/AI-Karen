"""Canonical memory runtime manager.

Runtime owns execution and dependency composition. NeuroRecall owns recall
selection. MemoryFormationService turns canonical evaluations into durable
candidates, NeuroVault is the only durable mutation boundary, and
MemoryControlService owns operator/governance access. Core services receive
backend-neutral contracts; platform implementations are wired here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.runtime.resilience import get_feature_flags

from .compat import export_promoted_artifacts, get_metrics, update_memory
from .control import MemoryControlService
from .episodic import EventSegmenter
from .formation import MemoryFormationEvaluator, MemoryFormationService
from .retrieval.neuro_recall import (
    NeuroRecall,
    RecallRequest,
    RecallScopeError,
    SourceLineageAuthorizer,
)
from .shadow_evaluator import MemoryShadowEvaluator
from .telemetry import memory_metrics

logger = get_logger(__name__)


class MemoryRuntimeManager:
    """Canonical memory execution and dependency-composition authority."""

    def __init__(
        self,
        retrieval_adapter: Any | None = None,
        consolidation_adapter: Any | None = None,
        recall_service: Any | None = None,
        formation_service: MemoryFormationService | None = None,
        control_service: MemoryControlService | None = None,
        stm: Any | None = None,
        formation_evaluator: MemoryFormationEvaluator | None = None,
        shadow_evaluator: MemoryShadowEvaluator | None = None,
        source_authorizer: SourceLineageAuthorizer | None = None,
    ) -> None:
        if retrieval_adapter is not None:
            logger.warning(
                "memory.retrieval_adapter_ignored",
                extra={"replacement": "NeuroRecall"},
            )

        if source_authorizer is not None:
            if not callable(getattr(source_authorizer, "authorize", None)):
                raise TypeError("source_authorizer must provide authorize(memory, request)")
            if recall_service is not None:
                raise ValueError(
                    "source_authorizer cannot be combined with an externally composed "
                    "recall_service; configure its NeuroRecall authority directly"
                )

        self.flags = get_feature_flags()
        self._consolidation_adapter = consolidation_adapter
        needs_default_stm = recall_service is None or formation_service is None
        self._stm = stm or (self._build_stm() if needs_default_stm else None)
        self._formation_evaluator = formation_evaluator or MemoryFormationEvaluator()
        self._neuro_recall = recall_service or self._build_neuro_recall(
            self._stm, **({"source_authorizer": source_authorizer} if source_authorizer is not None else {})
        )
        self._formation_service = formation_service or self._build_formation_service(
            self._stm,
            self._formation_evaluator,
        )
        self._control_service = control_service or self._build_control_service()
        self._shadow_evaluator = shadow_evaluator or MemoryShadowEvaluator(
            self._formation_evaluator
        )
        # Readiness evidence must describe the actual composed adapters. A
        # replaced or injected service cannot borrow the default PG proof.
        self._readiness_components = (
            (self._neuro_recall, self._formation_service, self._control_service)
            if recall_service is None and formation_service is None and control_service is None
            else None
        )

    @property
    def control_service(self) -> MemoryControlService:
        return self._control_service

    def readiness_status(self) -> dict[str, Any]:
        """Component construction status only, not operational health."""
        components = {
            "control_service": self._control_service is not None,
            "recall_service": self._neuro_recall is not None,
            "formation_service": self._formation_service is not None,
        }
        ready = all(components.values())
        missing = [name for name, ok in components.items() if not ok]
        return {
            "ready": ready,
            "components": components,
            "scope": "component_initialization_only",
            "reason": None if ready else f"missing_memory_components:{','.join(missing)}",
        }

    async def operational_readiness(self) -> dict[str, Any]:
        """Observe backing infrastructure without user data or memory mutations.

        This is a necessary readiness gate, not a proof of scoped recall,
        formation, writeback, consent, projection recovery or deletion.
        Those operations require their own authorized executable journeys.
        """
        from ai_karen_engine.platform.memory.postgres.readiness import (
            probe_memory_ledger_schema,
        )

        initialization = self.readiness_status()
        checks = {"components": initialization["ready"], "ledger_schema": False,
                  "stm_connection": False}
        def report(reason: str | None) -> dict[str, Any]:
            return {
                "ready": reason is None and all(checks.values()),
                "scope": "memory_infrastructure_only",
                "checks": dict(checks),
                "reason": reason,
                "unverified_operations": [
                    "authorized_recall", "durable_formation", "writeback",
                    "projection_recovery", "consent_enforcement", "deletion",
                ],
            }

        if not initialization["ready"]:
            return report(initialization["reason"])
        composed = self._readiness_components
        if composed is None or any(
            actual is not expected
            for actual, expected in zip(
                (self._neuro_recall, self._formation_service, self._control_service), composed,
            )
        ):
            return report("memory_adapter_readiness_unverified")
        stm = self._stm
        probe_stm = getattr(stm, "probe_connection_readiness", None)
        if not callable(probe_stm):
            return report("memory_stm_readiness_unavailable")

        async def observe(probe: Any) -> bool:
            try:
                # Same short dependency-observation budget as Redis durability.
                async with asyncio.timeout(3.0):
                    return await probe() is True
            except Exception as exc:
                logger.debug("memory_infrastructure_probe_failed", extra={
                    "error_type": type(exc).__name__,
                })
                return False

        checks["ledger_schema"], checks["stm_connection"] = await asyncio.gather(
            observe(probe_memory_ledger_schema), observe(probe_stm),
        )
        # A compatibility setter or backing replacement during observation
        # invalidates the result rather than publishing stale readiness.
        if self._stm is not stm or any(
            actual is not expected
            for actual, expected in zip(
                (self._neuro_recall, self._formation_service, self._control_service), composed,
            )
        ):
            return report("memory_adapter_readiness_unverified")
        if not checks["ledger_schema"]:
            return report("memory_ledger_schema_unavailable")
        if not checks["stm_connection"]:
            return report("memory_stm_connection_unavailable")
        return report(None)

    @staticmethod
    def _build_stm() -> Any:
        """Build the one bounded-memory adapter shared by recall and formation."""
        from ai_karen_engine.platform.memory.redis import RedisSTMAdapter

        return RedisSTMAdapter()

    @staticmethod
    def _build_neuro_recall(
        stm: Any, *, source_authorizer: SourceLineageAuthorizer | None = None
    ) -> NeuroRecall:
        """Compose canonical retrievers with an optional trusted live ACL authority.

        Absent an issuer-composed authorizer, NeuroRecall rejects all explicitly
        source-derived and non-conversation graph evidence. Do not create or
        infer grants from persisted lineage metadata.
        """
        if stm is None:
            raise RuntimeError("STM adapter is required to compose NeuroRecall")

        from ai_karen_engine.platform.memory.postgres import (
            PostgresProfileRecallRetriever,
            PostgresProceduralRecallRetriever,
            PostgresRecallRetriever,
            PostgresUserStateRecallRetriever,
        )
        from ai_karen_engine.platform.memory.postgres.entity_resolver import (
            PostgresEntityResolver,
        )
        from ai_karen_engine.platform.memory.postgres.event_source import PostgresEventSource

        from .graph.service import get_leangraph_service
        from .retrieval.retrieval_router import HybridRetrievalRouter

        source_router = HybridRetrievalRouter(
            stm=stm,
            graph=get_leangraph_service(),
            event_source=PostgresEventSource(),
            entity_resolver=PostgresEntityResolver(),
        )
        return NeuroRecall(
            retrievers=(
                PostgresRecallRetriever(),
                PostgresProfileRecallRetriever(),
                PostgresUserStateRecallRetriever(),
                PostgresProceduralRecallRetriever(),
                source_router,
            ),
            source_authorizer=source_authorizer,
        )

    @staticmethod
    def _build_formation_service(
        stm: Any,
        evaluator: MemoryFormationEvaluator,
    ) -> MemoryFormationService:
        """Compose governed writes around the one formation evaluator."""
        if stm is None:
            raise RuntimeError("STM adapter is required to compose memory formation")

        from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
        from ai_karen_engine.platform.memory.postgres.derived_projector import (
            PostgresDerivedMemoryProjector,
        )
        from ai_karen_engine.platform.memory.postgres.vault import PostgresNeuroVault

        from .projections import HotStateWorker, MemoryGraphWorker, ProjectionManager

        projection_manager = ProjectionManager(
            {
                "stm": HotStateWorker(stm),
                "memory_graph": MemoryGraphWorker(),
            }
        )

        def vault_factory(tenant_id: str) -> PostgresNeuroVault:
            return PostgresNeuroVault(
                session_factory=lambda: async_transaction_scope(tenant_id=tenant_id)
            )

        return MemoryFormationService(
            vault_factory=vault_factory,
            derived_projector=PostgresDerivedMemoryProjector(projection_manager),
            evaluator=evaluator,
            episode_state_store=stm,
            event_segmenter=EventSegmenter(),
        )

    @staticmethod
    def _build_control_service() -> MemoryControlService:
        """Compose governed operator/control access over canonical PostgreSQL."""
        from ai_karen_engine.platform.memory.postgres import (
            PostgresMemoryControlRepository,
        )

        return MemoryControlService(PostgresMemoryControlRepository())

    def set_recall_service(self, service: Any) -> None:
        if service is None or not hasattr(service, "recall"):
            raise TypeError("recall service must provide async recall(request)")
        self._neuro_recall = service

    def set_formation_service(self, service: MemoryFormationService) -> None:
        if service is None or not hasattr(service, "process_interaction"):
            raise TypeError("formation service must provide async process_interaction(...)")
        self._formation_service = service

    def set_control_service(self, service: MemoryControlService) -> None:
        if service is None or not hasattr(service, "inspect_memory_state"):
            raise TypeError("control service must provide memory control operations")
        self._control_service = service

    async def _commit_to_ledger(self, *args: Any, **kwargs: Any) -> None:
        """Reject the retired direct-ledger mutation path."""
        del args, kwargs
        raise RuntimeError(
            "direct memory ledger writes are retired; use MemoryFormationService/NeuroVault"
        )

    async def process_interaction(
        self,
        text: str,
        tenant_id: str,
        user_id: str,
        source_type: str = "chat",
        source_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
        actor_id: str | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
        policy_context: Mapping[str, Any] | None = None,
        private_execution: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Process observations through governed formation or shadow evaluation."""
        shadow_mode = self.flags.is_enabled(
            "memory_shadow_mode_enabled", tenant_id, user_id
        )
        learning_enabled = self.flags.is_enabled(
            "memory_learning_enabled", tenant_id, user_id
        )

        merged_metadata = dict(metadata or {})
        # Persona metadata is provenance, never a source of permission or
        # memory-scope authority. ChatRuntime owns the authorized identity and
        # RuntimePolicy decision supplied separately in policy_context.
        if "persona_id" in merged_metadata:
            persona_id = merged_metadata["persona_id"]
            if not isinstance(persona_id, str) or not persona_id.strip() or len(persona_id) > 64:
                raise ValueError("persona_id metadata must be a nonempty identifier")
        for forbidden in ("persona_tenant_id", "persona_user_id", "persona_policy_context",
                          "persona_memory_write", "persona_consent_granted"):
            if forbidden in merged_metadata:
                raise ValueError("Persona metadata cannot override memory authority")
        if session_id:
            merged_metadata.setdefault("session_id", session_id)
        if conversation_id:
            merged_metadata.setdefault("conversation_id", conversation_id)

        memory_metrics.increment("interactions_processed")
        if shadow_mode or not learning_enabled:
            result = await self._shadow_evaluator.evaluate(
                text=text,
                tenant_id=tenant_id,
                user_id=user_id,
            )
            memory_metrics.increment(
                "signals_extracted", int(result.get("extracted") or 0)
            )
            memory_metrics.increment(
                "signals_admitted", int(result.get("admitted") or 0)
            )
            memory_metrics.increment("shadow_mode_runs")
            result["learning_enabled"] = bool(learning_enabled)
            result["write_authority"] = "disabled_or_shadow"
            return result

        result = await self._formation_service.process_interaction(
            text=text,
            tenant_id=tenant_id,
            user_id=user_id,
            source_type=source_type,
            source_ref=source_ref,
            metadata=merged_metadata,
            request_id=request_id or kwargs.get("request_id"),
            correlation_id=correlation_id or kwargs.get("correlation_id"),
            actor_id=actor_id or kwargs.get("actor_id"),
            session_id=session_id or kwargs.get("session_id"),
            conversation_id=conversation_id or kwargs.get("conversation_id"),
            policy_context=policy_context or kwargs.get("policy_context"),
            **({"private_execution": private_execution} if private_execution is not None else {}),
        )
        memory_metrics.increment("signals_extracted", int(result.get("extracted") or 0))
        memory_metrics.increment("signals_admitted", int(result.get("admitted") or 0))
        memory_metrics.increment("ledger_writes", int(result.get("persisted") or 0))
        memory_metrics.increment(
            "projection_failures", int(result.get("projection_failures") or 0)
        )
        result["write_authority"] = "neurovault"
        return result

    async def recall_context(
        self,
        user_id: Any,
        query: str,
        top_k: int = 10,
        tiers: Sequence[str] | None = None,
        tenant_id: str | None = None,
        include_embeddings: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        memory_metrics.increment("recall_requests")

        resolved_user_id = user_id
        if isinstance(user_id, dict):
            resolved_user_id = user_id.get("user_id") or user_id.get("id")

        resolved_tenant = str(tenant_id or "").strip()
        if not resolved_tenant or resolved_tenant == "default":
            raise RecallScopeError("explicit non-default tenant_id is required for memory recall")
        if not str(resolved_user_id or "").strip():
            raise RecallScopeError("user_id is required for memory recall")

        request = RecallRequest(
            query=str(query or ""),
            tenant_id=resolved_tenant,
            user_id=str(resolved_user_id),
            top_k=int(top_k or 10),
            conversation_id=kwargs.get("conversation_id"),
            session_id=kwargs.get("session_id"),
            correlation_id=kwargs.get("correlation_id"),
            request_id=kwargs.get("request_id"),
            namespaces=tuple(str(tier) for tier in (tiers or ())),
            metadata={
                "include_embeddings": bool(include_embeddings),
                "latency_budget_ms": kwargs.get("latency_budget_ms"),
                "persona_filter": kwargs.get("persona_filter"),
            },
        )
        result = await self._neuro_recall.recall(request)

        formatted: list[dict[str, Any]] = []
        for item in result.memories:
            payload = item.to_dict()
            formatted.append(
                {
                    "id": item.id,
                    "content": item.content,
                    "metadata": payload.get("metadata", {}),
                    "timestamp": item.timestamp.timestamp(),
                    "expires_at": payload.get("expires_at"),
                    "updated_at": payload.get("updated_at"),
                    "similarity_score": item.relevance,
                    "memory_type": item.memory_type.value,
                    "result": item.content,
                }
            )

        memory_metrics.increment("recall_hits", len(formatted))
        source_health = [dict(item) for item in result.source_health]
        return {
            "results": formatted,
            "status": "degraded" if result.degraded else "success",
            "count": len(formatted),
            "source": "neuro_recall",
            "degraded": result.degraded,
            "degradation_reason": result.degradation_reason,
            "provenance": list(result.provenance),
            "latency_ms": result.latency_ms,
            "retrieval_health": {
                "available": True,
                "authority": "neuro_recall",
                "storage": "postgres_pgvector_fts",
                "status": "degraded" if result.degraded else "healthy",
                "latency_ms": result.latency_ms,
                "result_count": len(formatted),
                "retriever_count": len(source_health),
                "failed_retriever_count": sum(
                    item["status"] == "failed" for item in source_health
                ),
                "timed_out_retriever_count": sum(
                    item["status"] == "timeout" for item in source_health
                ),
                "source_health": source_health,
                "retrieval_strategy": result.retrieval_strategy,
                "provenance": list(result.provenance),
                "hnsw_reported": False,
                "vector_drift_reported": False,
            },
        }

    async def inspect_memory_state(self, **kwargs: Any) -> dict[str, Any]:
        return await self._control_service.inspect_memory_state(**kwargs)

    @staticmethod
    def _validate_explicit_scope(tenant_id: str | None, user_id: str | None) -> tuple[str, str]:
        resolved_tenant = str(tenant_id or "").strip()
        resolved_user = str(user_id or "").strip()
        if not resolved_tenant or resolved_tenant == "default":
            raise RecallScopeError("explicit non-default tenant_id is required for memory operation")
        if not resolved_user:
            raise RecallScopeError("user_id is required for memory operation")
        return resolved_tenant, resolved_user

    def _vault_for_tenant(self, tenant_id: str) -> Any:
        factory = getattr(self._formation_service, "_vault_factory", None)
        if not callable(factory):
            raise RuntimeError("canonical NeuroVault factory unavailable")
        return factory(tenant_id)

    async def _invalidate_stm_scope(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str | None = None,
    ) -> None:
        if self._stm is None:
            return
        clear_fn = getattr(self._stm, "clear_session", None)
        if callable(clear_fn) and session_id:
            try:
                await clear_fn(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
            except Exception:
                logger.debug("stm_session_invalidation_skipped", exc_info=True)

    _EXPLICIT_PROHIBITED_PII_TYPES = frozenset({
        "ssn",
        "credit_card",
        "phone",
        "email",
        "address",
        "ip_address",
    })
    _EXPLICIT_SECRET_PATTERNS = (
        r"\b(?:password|passphrase|secret\s+key|api\s*key|access\s+token|private\s+key|"
        r"recovery\s+code|seed\s+phrase|social\s+security\s+number|pin\s+code)\b",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b",
    )

    def _enforce_explicit_memory_privacy(self, text: str) -> str:
        """Enforce canonical privacy/secret rules on explicit memory writes.

        Returns the sensitivity classification ('confidential' or 'normal'), or
        raises PermissionError when prohibited credentials or high-risk PII are
        present.
        """
        import re as _re

        classifier = getattr(self._formation_evaluator, "_privacy_classifier", None)
        pii_types: set[str] = set()
        if classifier is not None and callable(getattr(classifier, "extract_safe_metadata", None)):
            meta = classifier.extract_safe_metadata(text) or {}
            pii_types = {
                str(item).casefold()
                for item in list(meta.get("pii_types") or [])
                if str(item).strip()
            }
        prohibited = sorted(pii_types & self._EXPLICIT_PROHIBITED_PII_TYPES)
        if prohibited:
            raise PermissionError(
                f"explicit_memory_privacy_prohibited:{','.join(prohibited)}"
            )
        for pattern in self._EXPLICIT_SECRET_PATTERNS:
            if _re.search(pattern, text, _re.IGNORECASE):
                raise PermissionError("explicit_memory_privacy_prohibited:secret_or_credential")
        return "confidential" if "name" in pii_types else "normal"

    async def commit_explicit_memory(
        self,
        *,
        tenant_id: str,
        user_id: str,
        text: str,
        tags: Sequence[str] | None = None,
        importance: int = 5,
        decay: str = "short",
        source_type: str = "chat_user",
        source_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        actor_id: str | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
        policy_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Governed explicit memory commit routed through NeuroVault."""
        import uuid as _uuid
        from ai_karen_engine.core.memory.protocols import VaultContext
        from ai_karen_engine.core.memory.types import (
            MemoryEntry,
            MemoryMetadata,
            MemoryNamespace,
            MemoryType,
        )

        resolved_tenant, resolved_user = self._validate_explicit_scope(tenant_id, user_id)
        cleaned = str(text or "").strip()
        if not cleaned:
            raise ValueError("memory text must not be empty")

        shadow_mode = self.flags.is_enabled(
            "memory_shadow_mode_enabled", resolved_tenant, resolved_user
        )
        learning_enabled = self.flags.is_enabled(
            "memory_learning_enabled", resolved_tenant, resolved_user
        )
        if shadow_mode or not learning_enabled:
            return {
                "id": "",
                "success": False,
                "persisted": False,
                "shadowed": True,
                "message": "Memory learning is in shadow mode; no durable write was performed",
                "write_authority": "disabled_or_shadow",
            }

        sensitivity = self._enforce_explicit_memory_privacy(cleaned)

        req_id = str(request_id or _uuid.uuid4())
        corr_id = str(correlation_id or req_id)
        effective_policy = dict(policy_context or {})

        custom_meta = dict(metadata or {})
        custom_meta.setdefault("source_type", source_type)
        custom_meta.setdefault("source_ref", source_ref or conversation_id or session_id or req_id)
        custom_meta["decay_tier"] = str(decay or "short")
        custom_meta.setdefault("consent_scope", "memory.write")
        custom_meta.setdefault("scope", "user")
        custom_meta.setdefault("sensitivity_class", sensitivity)

        entry = MemoryEntry(
            id=str(_uuid.uuid4()),
            content=cleaned,
            memory_type=MemoryType.SEMANTIC,
            namespace=MemoryNamespace.LONG_TERM,
            importance=float(importance),
            confidence=0.95,
            metadata=MemoryMetadata(
                user_id=resolved_user,
                tenant_id=resolved_tenant,
                session_id=session_id,
                conversation_id=conversation_id,
                source=source_type,
                tags=list(tags or []),
                custom=custom_meta,
            ),
        )
        vault_ctx = VaultContext(
            tenant_id=resolved_tenant,
            user_id=resolved_user,
            request_id=req_id,
            correlation_id=corr_id,
            actor_id=str(actor_id or resolved_user),
            session_id=session_id,
            conversation_id=conversation_id,
            policy_context=effective_policy,
        )
        vault = self._vault_for_tenant(resolved_tenant)
        receipt = await vault.persist(entry, context=vault_ctx)
        memory_metrics.increment("ledger_writes", 1 if receipt.persisted else 0)
        return {
            "id": receipt.memory_id,
            "event_id": receipt.metadata.get("event_id"),
            "success": bool(receipt.persisted),
            "persisted": bool(receipt.persisted),
            "deduplicated": bool(receipt.metadata.get("deduplicated", False)),
            "version": receipt.version,
            "message": (
                "Memory already persisted (deduplicated)"
                if receipt.metadata.get("deduplicated")
                else "Memory committed successfully"
            ),
            "write_authority": "neurovault",
        }

    async def update_memory(
        self,
        memory_id: str,
        *,
        tenant_id: str,
        user_id: str,
        text: str | None = None,
        tags: Sequence[str] | None = None,
        importance: int | None = None,
        decay: str | None = None,
        correlation_id: str | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
        session_id: str | None = None,
        policy_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Governed atomic memory update: tombstone and replace in one transaction."""
        import uuid as _uuid
        from ai_karen_engine.core.memory.protocols import VaultContext
        from ai_karen_engine.core.memory.types import (
            MemoryEntry,
            MemoryMetadata,
            MemoryNamespace,
            MemoryType,
        )

        resolved_tenant, resolved_user = self._validate_explicit_scope(tenant_id, user_id)
        shadow_mode = self.flags.is_enabled(
            "memory_shadow_mode_enabled", resolved_tenant, resolved_user
        )
        learning_enabled = self.flags.is_enabled(
            "memory_learning_enabled", resolved_tenant, resolved_user
        )
        if shadow_mode or not learning_enabled:
            return {
                "success": False,
                "found": False,
                "persisted": False,
                "shadowed": True,
                "memory_id": memory_id,
                "message": "Memory learning is in shadow mode; no durable write was performed",
                "write_authority": "disabled_or_shadow",
            }

        if text is not None:
            cleaned_override = str(text).strip()
            if not cleaned_override:
                raise ValueError("Updated memory content must not be empty")
            self._enforce_explicit_memory_privacy(cleaned_override)

        req_id = str(request_id or _uuid.uuid4())
        corr_id = str(correlation_id or req_id)
        effective_policy = dict(policy_context or {})

        vault_ctx = VaultContext(
            tenant_id=resolved_tenant,
            user_id=resolved_user,
            request_id=req_id,
            correlation_id=corr_id,
            actor_id=str(actor_id or resolved_user),
            session_id=session_id,
            policy_context=effective_policy,
        )
        vault = self._vault_for_tenant(resolved_tenant)

        def _build_replacement(prior_content: str | None) -> MemoryEntry:
            new_content = (
                str(text).strip()
                if text is not None
                else str(prior_content or "").strip()
            )
            if not new_content:
                raise ValueError("Updated memory content is required")
            sensitivity = self._enforce_explicit_memory_privacy(new_content)
            custom_meta: dict[str, Any] = {
                "source_type": "chat_user",
                "api_operation": "memory_update",
                "source_ref": memory_id,
                "consent_scope": "memory.write",
                "scope": "user",
                "supersedes": memory_id,
                "sensitivity_class": sensitivity,
            }
            if decay is not None:
                custom_meta["decay_tier"] = str(decay)
            return MemoryEntry(
                id=str(_uuid.uuid4()),
                parent_id=memory_id,
                content=new_content,
                memory_type=MemoryType.SEMANTIC,
                namespace=MemoryNamespace.LONG_TERM,
                importance=float(importance if importance is not None else 5),
                confidence=0.95,
                metadata=MemoryMetadata(
                    user_id=resolved_user,
                    tenant_id=resolved_tenant,
                    session_id=session_id,
                    source="chat_user",
                    tags=list(tags or []),
                    custom=custom_meta,
                ),
            )

        receipt = await vault.replace(
            memory_id,
            _build_replacement,
            reason="superseded_by_user_update",
            context=vault_ctx,
        )
        if not receipt.persisted:
            return {
                "success": False,
                "found": False,
                "memory_id": memory_id,
                "message": "Memory not found in authorized scope",
            }
        await self._invalidate_stm_scope(
            tenant_id=resolved_tenant, user_id=resolved_user, session_id=session_id,
        )
        return {
            "success": True,
            "found": True,
            "memory_id": receipt.memory_id,
            "superseded_memory_id": memory_id,
            "event_id": receipt.metadata.get("event_id"),
            "message": f"Memory {memory_id} updated successfully",
            "write_authority": "neurovault",
        }

    async def delete_memory(
        self,
        memory_id: str,
        *,
        tenant_id: str,
        user_id: str,
        hard_delete: bool = False,
        reason: str = "user_requested_delete",
        correlation_id: str | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
        session_id: str | None = None,
        policy_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Governed memory tombstone (soft delete) or hard delete via NeuroVault."""
        import uuid as _uuid
        from ai_karen_engine.core.memory.protocols import VaultContext

        resolved_tenant, resolved_user = self._validate_explicit_scope(tenant_id, user_id)
        req_id = str(request_id or _uuid.uuid4())
        corr_id = str(correlation_id or req_id)
        effective_policy = dict(policy_context or {})

        vault_ctx = VaultContext(
            tenant_id=resolved_tenant,
            user_id=resolved_user,
            request_id=req_id,
            correlation_id=corr_id,
            actor_id=str(actor_id or resolved_user),
            session_id=session_id,
            policy_context=effective_policy,
        )
        vault = self._vault_for_tenant(resolved_tenant)
        if hard_delete:
            receipt = await vault.delete(memory_id, reason=reason, context=vault_ctx)
        else:
            receipt = await vault.tombstone(memory_id, reason=reason, context=vault_ctx)

        if receipt.persisted:
            await self._invalidate_stm_scope(
                tenant_id=resolved_tenant, user_id=resolved_user, session_id=session_id,
            )
        return {
            "success": bool(receipt.persisted),
            "found": bool(receipt.persisted),
            "tombstoned": bool(receipt.tombstoned),
            "hard_deleted": bool(hard_delete and receipt.persisted),
            "memory_id": memory_id,
            "event_id": receipt.metadata.get("event_id"),
            "write_authority": "neurovault",
        }

    async def list_consent_scopes(self, **kwargs: Any) -> dict[str, Any]:
        return await self._control_service.list_consent_scopes(**kwargs)

    async def set_consent_scope(self, **kwargs: Any) -> dict[str, Any]:
        return await self._control_service.set_consent_scope(**kwargs)

    async def list_retention_policies(self, **kwargs: Any) -> dict[str, Any]:
        return await self._control_service.list_retention_policies(**kwargs)

    async def set_retention_policy(self, **kwargs: Any) -> dict[str, Any]:
        return await self._control_service.set_retention_policy(**kwargs)

    async def close(self) -> None:
        """Canonical manager currently owns no base-level background tasks."""
        return None


memory_manager = MemoryRuntimeManager()


def get_memory_manager() -> MemoryRuntimeManager:
    return memory_manager


def get_memory_control_service() -> MemoryControlService:
    return memory_manager.control_service


def init_memory() -> MemoryRuntimeManager:
    logger.info("Initializing canonical memory runtime manager")
    return memory_manager


async def close() -> None:
    await memory_manager.close()


async def recall_context(
    *,
    user_id: Any,
    tenant_id: str,
    query: str,
    conversation_id: str | None = None,
    session_id: str | None = None,
    top_k: int = 10,
    correlation_id: str | None = None,
    activation: Any | None = None,
    tiers: Sequence[str] | None = None,
    include_embeddings: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    del activation
    return await memory_manager.recall_context(
        user_id=user_id,
        tenant_id=tenant_id,
        query=query,
        conversation_id=conversation_id,
        session_id=session_id,
        top_k=top_k,
        correlation_id=correlation_id,
        tiers=tiers,
        include_embeddings=include_embeddings,
        **kwargs,
    )


__all__ = [
    "MemoryRuntimeManager",
    "close",
    "export_promoted_artifacts",
    "get_memory_control_service",
    "get_memory_manager",
    "get_metrics",
    "init_memory",
    "memory_manager",
    "recall_context",
    "update_memory",
]
