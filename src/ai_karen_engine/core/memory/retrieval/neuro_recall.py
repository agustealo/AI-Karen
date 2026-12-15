"""Canonical async NeuroRecall service.

NeuroRecall owns memory-retrieval strategy, candidate governance, fusion,
deduplication, final ranking, and selection. Source retrievers only produce
scoped candidates. NeuroRecall does not persist memory, select providers/models,
build prompts, or execute tools.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.memory.neuro import (
    MemoryCandidate,
    MemoryClass,
    classify_memory_candidate,
    evaluate_guardrails,
)
from ai_karen_engine.core.memory.neuro.scoring import blended_score
from ai_karen_engine.core.memory.types import MemoryEntry, MemoryQuery, RecallCandidateBatch

logger = get_logger(__name__)

DEFAULT_RECALL_LATENCY_BUDGET_MS = 300
MAX_RECALL_LATENCY_BUDGET_MS = 5_000


class RecallScopeError(ValueError):
    """Raised when a recall request lacks mandatory isolation scope."""


@dataclass(frozen=True, slots=True)
class RecallRequest:
    query: str
    tenant_id: str
    user_id: str
    top_k: int = 10
    conversation_id: str | None = None
    session_id: str | None = None
    correlation_id: str | None = None
    request_id: str | None = None
    namespaces: tuple[str, ...] = ()
    latency_budget_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        resolved_tenant = str(self.tenant_id or "").strip()
        if not resolved_tenant or resolved_tenant == "default":
            raise RecallScopeError(
                "explicit non-default tenant_id is required for memory recall"
            )
        if not str(self.user_id or "").strip():
            raise RecallScopeError("user_id is required for memory recall")
        if not str(self.query or "").strip():
            raise RecallScopeError("query is required for memory recall")
        if self.top_k < 1:
            raise RecallScopeError("top_k must be greater than zero")
        if self.latency_budget_ms is not None and self.latency_budget_ms < 1:
            raise RecallScopeError("latency_budget_ms must be greater than zero")

    def resolved_latency_budget_ms(self) -> int:
        """Return a bounded deadline while preserving legacy metadata callers."""
        raw_budget: Any = self.latency_budget_ms
        if raw_budget is None:
            raw_budget = self.metadata.get("latency_budget_ms")
        if raw_budget is None:
            return DEFAULT_RECALL_LATENCY_BUDGET_MS
        try:
            budget = int(raw_budget)
        except (TypeError, ValueError):
            return DEFAULT_RECALL_LATENCY_BUDGET_MS
        return min(max(budget, 1), MAX_RECALL_LATENCY_BUDGET_MS)


@dataclass(frozen=True, slots=True)
class RecallResult:
    memories: tuple[MemoryEntry, ...]
    tenant_id: str
    user_id: str
    query: str
    latency_ms: float
    degraded: bool = False
    degradation_reason: str | None = None
    provenance: tuple[dict[str, Any], ...] = ()
    # Diagnostic metadata only: no query text, retrieved contents or exception messages.
    source_health: tuple[dict[str, Any], ...] = ()
    retrieval_strategy: str = "full"


@runtime_checkable
class RecallRetriever(Protocol):
    async def recall(self, query: MemoryQuery) -> list[MemoryEntry]: ...


@runtime_checkable
class SourceLineageAuthorizer(Protocol):
    """Live source ACL authority, never metadata-provided permission claims."""

    async def authorize(self, memory: MemoryEntry, request: RecallRequest) -> bool: ...


class NeuroRecall:
    """Single production recall strategy and selection authority."""

    def __init__(
        self,
        retriever: RecallRetriever | None = None,
        *,
        retrievers: Sequence[RecallRetriever] | None = None,
        source_authorizer: SourceLineageAuthorizer | None = None,
    ) -> None:
        if retriever is not None and retrievers is not None:
            raise TypeError("provide retriever or retrievers, not both")

        if retrievers is not None:
            selected = tuple(retrievers)
        elif retriever is not None:
            selected = (retriever,)
        else:
            from .retrieval_router import get_retrieval_router

            selected = (get_retrieval_router(),)

        if not selected:
            raise ValueError("NeuroRecall requires at least one retriever")
        for candidate in selected:
            if not hasattr(candidate, "recall"):
                raise TypeError(
                    "every NeuroRecall retriever must provide async recall(query)"
                )
        self._retrievers = selected
        self._source_authorizer = source_authorizer

    async def recall(self, request: RecallRequest) -> RecallResult:
        request.validate()
        persona_filter = request.metadata.get("persona_filter")
        if persona_filter is not None and (
            not isinstance(persona_filter, str) or not persona_filter.strip()
        ):
            raise RecallScopeError("persona_filter must be a nonempty string")
        started = time.perf_counter()
        effective_top_k = min(max(int(request.top_k), 1), 100)
        latency_budget_ms = request.resolved_latency_budget_ms()

        query = MemoryQuery(
            text=request.query,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            conversation_id=request.conversation_id,
            session_id=request.session_id,
            top_k=effective_top_k,
        )

        # Targeted strategy: an exact personal predicate (one resolved
        # attribute, no unsupported historical/unresolved context) is
        # certified by the profile-predicate source alone, whose SQL filters
        # by attribute before LIMIT and emits a batch-completeness receipt.
        # Running every composed retriever for such a question only adds
        # pool/graph/STM contention under the shared deadline, and an
        # unrelated slow source must not invalidate independently sufficient
        # evidence. All other questions use the full composition unchanged.
        retrieval_strategy = "full"
        active_indices = list(range(len(self._retrievers)))
        try:
            from ai_karen_engine.core.intelligence.profile_attribute import (
                requested_profile_query,
            )

            intent = requested_profile_query(request.query)
        except Exception:
            intent = None
        if intent is not None:
            # KPERSONAL-01H: the retrieval authority resolves the governed
            # predicate once and shares it with retrievers through the
            # MemoryQuery contract. Profile retrieval consumes this resolved
            # interpretation instead of reclassifying the query text.
            query.resolved_profile_query = {
                "attribute": intent.attribute,
                "qualifiers": [list(pair) for pair in (intent.qualifiers or [])],
                "unsupported_context": getattr(intent, "unsupported_context", None),
            }
        if (
            intent is not None
            and intent.attribute
            and not intent.unsupported_context
        ):
            targeted = [
                index
                for index, retriever in enumerate(self._retrievers)
                if getattr(retriever, "PREDICATE_SOURCE", None) == "profile_fact"
            ]
            if targeted:
                active_indices = targeted
                retrieval_strategy = "targeted_profile"

        tasks_by_index = {
            index: asyncio.create_task(self._retrievers[index].recall(query))
            for index in active_indices
        }
        tasks = [tasks_by_index[index] for index in active_indices]
        done, pending = await asyncio.wait(
            tasks,
            timeout=latency_budget_ms / 1000.0,
        )
        deadline_exceeded = bool(pending)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            logger.warning(
                "memory.neuro_recall.deadline_exceeded",
                extra={
                    "tenant_id": request.tenant_id,
                    "user_id": request.user_id,
                    "correlation_id": request.correlation_id,
                    "request_id": request.request_id,
                    "retriever_count": len(self._retrievers),
                    "timed_out_retriever_count": len(pending),
                    "retrieval_strategy": retrieval_strategy,
                    "latency_budget_ms": latency_budget_ms,
                    "latency_ms": (time.perf_counter() - started) * 1000,
                },
            )

        failures: list[BaseException] = []
        raw_candidates: list[MemoryEntry] = []
        source_health: list[dict[str, Any]] = []
        for index, retriever in enumerate(self._retrievers):
            source = {
                "index": index,
                "retriever": type(retriever).__name__,
            }
            task = tasks_by_index.get(index)
            if task is None:
                # Not run under the targeted strategy; neither a failure nor
                # evidence. Recorded so health receipts stay exhaustive.
                source_health.append({
                    **source, "status": "skipped", "candidate_count": 0,
                    "reason": "targeted_profile_strategy",
                })
                continue
            if task not in done:
                source_health.append({**source, "status": "timeout", "candidate_count": 0})
                continue
            try:
                value = task.result()
            except RecallScopeError:
                raise
            except BaseException as exc:
                failures.append(exc)
                source_health.append({
                    **source,
                    "status": "failed",
                    "candidate_count": 0,
                    "error_type": type(exc).__name__,
                })
                logger.warning(
                    "memory.neuro_recall.retriever_failed",
                    extra={
                        "tenant_id": request.tenant_id,
                        "user_id": request.user_id,
                        "correlation_id": request.correlation_id,
                        "request_id": request.request_id,
                        "retriever_index": index,
                        "retriever_type": type(self._retrievers[index]).__name__,
                        "error_type": type(exc).__name__,
                    },
                )
                continue
            source_health.append({
                **source, "status": "success", "candidate_count": len(value),
                **({"candidate_batch_complete": value.complete}
                   if isinstance(value, RecallCandidateBatch) else {}),
                **(
                    dict(getattr(value, "source_receipt", {}) or {})
                    if isinstance(value, RecallCandidateBatch)
                    and getattr(value, "source_receipt", None)
                    else {}
                ),
            })
            raw_candidates.extend(value)

        if not raw_candidates and (failures or deadline_exceeded):
            reason = (
                "recall_deadline_exceeded"
                if deadline_exceeded
                else "retrieval_unavailable"
            )
            return RecallResult(
                memories=(),
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                query=request.query,
                latency_ms=(time.perf_counter() - started) * 1000,
                degraded=True,
                degradation_reason=reason,
                provenance=(),
                source_health=tuple(source_health),
                retrieval_strategy=retrieval_strategy,
            )

        selected_by_id: dict[str, MemoryEntry] = {}
        provenance_by_id: dict[str, dict[str, Any]] = {}
        rejected_count = 0

        for memory in raw_candidates:
            metadata = getattr(memory, "metadata", None)
            memory_tenant = (
                getattr(metadata, "tenant_id", None) if metadata else None
            )
            memory_user = getattr(metadata, "user_id", None) if metadata else None
            if str(memory_tenant or "") != request.tenant_id:
                rejected_count += 1
                continue
            if str(memory_user or "") != request.user_id:
                rejected_count += 1
                continue

            # A persona filter is a strict eligibility boundary, not a hint:
            # unattributed legacy memories have no proof of permission to
            # enter this persona. Explicit sharing requires separately
            # authorized source grants and must not reuse this filter as ACL.
            if persona_filter is not None:
                custom_metadata = getattr(metadata, "custom", {}) if metadata else {}
                tagged_persona = (
                    custom_metadata.get("persona_id")
                    if isinstance(custom_metadata, dict) else None
                )
                if tagged_persona != persona_filter:
                    rejected_count += 1
                    continue

            # Derived source lineage is a security claim, not an ordinary
            # relevance hint. A stored assertion of authorization cannot prove
            # that its source grant remains valid at recall time. Until the
            # governed source-ACL verifier is connected, exclude explicitly
            # source-derived entries rather than reuse revoked/stale content.
            custom_metadata = getattr(metadata, "custom", {}) if metadata else {}
            custom_metadata = (
                custom_metadata if isinstance(custom_metadata, dict) else {}
            )
            graph_provenance = custom_metadata.get("provenance")
            ledger_candidate = getattr(metadata, "source", None) == "postgres_memory_ledger"
            if ledger_candidate and (
                not isinstance(graph_provenance, dict)
                or graph_provenance.get("store") != "postgres"
                or graph_provenance.get("record_type") != "memory_assertion"
                or graph_provenance.get("assertion_id") != str(memory.id)
                or not isinstance(graph_provenance.get("event_id"), str)
                or not graph_provenance["event_id"].strip()
                or not isinstance(graph_provenance.get("source_type"), str)
                or not graph_provenance["source_type"].strip()
            ):
                # A durable assertion requires its canonical event source
                # identity. Missing origin never falls back to direct chat.
                rejected_count += 1
                continue
            ledger_external_source = bool(
                ledger_candidate
                and graph_provenance["source_type"] not in {"chat", "chat_user", "conversation"}
            )
            if ledger_external_source and not str(
                graph_provenance.get("source_ref") or ""
            ).strip():
                rejected_count += 1
                continue
            profile_candidate = getattr(metadata, "source", None) == "postgres_profile_fact"
            if profile_candidate and (
                not isinstance(graph_provenance, dict)
                or graph_provenance.get("store") != "postgres"
                or graph_provenance.get("record_type") != "profile_fact"
                or graph_provenance.get("fact_id") != str(memory.id)
                or graph_provenance.get("event_id") != custom_metadata.get("event_id")
                or not isinstance(graph_provenance.get("event_id"), str)
                or not graph_provenance["event_id"].strip()
                or not isinstance(graph_provenance.get("source_type"), str)
                or not graph_provenance["source_type"].strip()
            ):
                # A rebuildable profile fact must prove its canonical event origin.
                rejected_count += 1
                continue
            profile_external_source = bool(
                profile_candidate
                and graph_provenance["source_type"]
                not in {"chat", "chat_user", "conversation"}
            )
            if profile_external_source and not str(
                graph_provenance.get("source_ref") or ""
            ).strip():
                rejected_count += 1
                continue
            projection_receipts = {
                "postgres_procedure": ("memory_procedure", "procedure_id", "source_event_id"),
                "postgres_user_goal": ("memory_user_goal", "goal_id", "event_id"),
                "postgres_open_loop": ("memory_open_loop", "open_loop_id", "event_id"),
                "postgres_prospective_memory": (
                    "memory_prospective_item", "prospective_id", "event_id"
                ),
            }
            projection_spec = projection_receipts.get(getattr(metadata, "source", None))
            projection_candidate = projection_spec is not None
            if projection_candidate:
                record_type, identity_key, event_key = projection_spec
                if (
                    not isinstance(graph_provenance, dict)
                    or graph_provenance.get("store") != "postgres"
                    or graph_provenance.get("record_type") != record_type
                    or graph_provenance.get(identity_key) != str(memory.id)
                    or graph_provenance.get(event_key) != custom_metadata.get(event_key)
                    or not isinstance(graph_provenance.get(event_key), str)
                    or not graph_provenance[event_key].strip()
                    or not isinstance(graph_provenance.get("source_type"), str)
                    or not graph_provenance["source_type"].strip()
                ):
                    rejected_count += 1
                    continue
            projection_external_source = bool(
                projection_candidate
                and graph_provenance["source_type"]
                not in {"chat", "chat_user", "conversation"}
            )
            if projection_external_source and not str(
                graph_provenance.get("source_ref") or ""
            ).strip():
                rejected_count += 1
                continue
            stm_candidate = getattr(metadata, "source", None) == "stm"
            stm_provenance = graph_provenance if isinstance(graph_provenance, dict) else {}
            stm_event_candidate = bool(
                stm_candidate and (
                    custom_metadata.get("stm_slot") == "recent_context"
                    or "event_id" in custom_metadata
                    or any(
                        key in stm_provenance
                        for key in ("event_id", "source_type", "source_ref", "record_type")
                    )
                )
            )
            if stm_event_candidate and (
                not isinstance(graph_provenance, dict)
                or graph_provenance.get("store") != "stm"
                or graph_provenance.get("record_type") != "memory_event"
                or graph_provenance.get("stm_slot") != custom_metadata.get("stm_slot")
                or graph_provenance.get("event_id") != custom_metadata.get("event_id")
                or not isinstance(graph_provenance.get("event_id"), str)
                or not graph_provenance["event_id"].strip()
                or not isinstance(graph_provenance.get("source_type"), str)
                or not graph_provenance["source_type"].strip()
            ):
                rejected_count += 1
                continue
            stm_external_source = bool(
                stm_event_candidate
                and graph_provenance["source_type"]
                not in {"chat", "chat_user", "conversation"}
            )
            if stm_external_source and not str(
                graph_provenance.get("source_ref") or ""
            ).strip():
                rejected_count += 1
                continue
            graph_candidate = (
                custom_metadata.get("source_store") == "postgres_graph"
                or getattr(metadata, "source", None) == "postgres_graph"
            )
            if graph_candidate and (
                not isinstance(graph_provenance, dict)
                or graph_provenance.get("store") != "postgres"
                or graph_provenance.get("record_type") != "memory_event"
                or graph_provenance.get("event_id") != str(memory.id)
            ):
                # An unproved graph event must never slip through by omitting
                # its lineage keys. Canonical graph source emits this receipt.
                rejected_count += 1
                continue
            graph_external_source = bool(
                graph_candidate
                and graph_provenance.get("source_type") != "conversation"
            )
            if graph_external_source and not str(
                graph_provenance.get("source_ref") or ""
            ).strip():
                # A live verifier cannot authorize an unidentified source.
                rejected_count += 1
                continue
            if (
                "source_lineage" in custom_metadata
                or "derived_source_ids" in custom_metadata
                or graph_external_source
                or ledger_external_source
                or profile_external_source
                or projection_external_source
                or stm_external_source
            ):
                # A source authority must independently recheck the complete
                # source set against current ACL/revocation state. Missing or
                # failing authorization denies recall without leaking details.
                if self._source_authorizer is None:
                    rejected_count += 1
                    continue
                lineage = custom_metadata.get("source_lineage")
                source_ids = custom_metadata.get("derived_source_ids")
                if "source_lineage" in custom_metadata and (
                    not isinstance(lineage, dict) or not lineage
                ):
                    rejected_count += 1
                    continue
                if "derived_source_ids" in custom_metadata and (
                    not isinstance(source_ids, list)
                    or not source_ids
                    or any(not isinstance(source_id, str) or not source_id.strip()
                           for source_id in source_ids)
                    or len(set(source_ids)) != len(source_ids)
                ):
                    rejected_count += 1
                    continue
                try:
                    authorized = await self._source_authorizer.authorize(memory, request)
                except Exception as exc:
                    logger.warning(
                        "memory.neuro_recall.source_authorization_failed",
                        extra={"error_type": type(exc).__name__,
                               "correlation_id": request.correlation_id},
                    )
                    rejected_count += 1
                    continue
                if authorized is not True:
                    rejected_count += 1
                    continue

            candidate = self._to_candidate(memory, request)
            guard = evaluate_guardrails(candidate)
            if guard.outcome.value in {"reject", "quarantine"}:
                rejected_count += 1
                continue

            memory.relevance = blended_score(candidate)
            custom = getattr(metadata, "custom", {}) if metadata else {}
            if isinstance(custom, dict):
                custom["memory_class"] = candidate.memory_class.value
                custom["reason_selected"] = "neuro_recall_rank"
                custom["used_in_prompt"] = False
                custom["guard_outcome"] = guard.outcome.value
                if guard.reasons:
                    custom["guard_reasons"] = list(guard.reasons)

            memory_id = str(memory.id)
            previous = selected_by_id.get(memory_id)
            if previous is None or self._sort_key(memory) > self._sort_key(previous):
                selected_by_id[memory_id] = memory
                provenance = (
                    custom.get("provenance", {})
                    if isinstance(custom, dict)
                    else {}
                )
                provenance_by_id[memory_id] = {
                    "memory_id": memory_id,
                    "source": (
                        getattr(metadata, "source", None) if metadata else None
                    ),
                    "source_store": (
                        custom.get("source_store")
                        if isinstance(custom, dict)
                        else None
                    ),
                    "memory_class": candidate.memory_class.value,
                    "provenance": (
                        provenance if isinstance(provenance, dict) else {}
                    ),
                    "correlation_id": request.correlation_id,
                }

        ranked = sorted(
            selected_by_id.values(),
            key=self._sort_key,
            reverse=True,
        )
        selected = ranked[:effective_top_k]
        provenance = tuple(
            provenance_by_id[str(item.id)] for item in selected
        )

        degraded = bool(failures or deadline_exceeded)
        if deadline_exceeded:
            degradation_reason = "recall_deadline_exceeded"
        elif failures:
            degradation_reason = "partial_retrieval_failure"
        else:
            degradation_reason = None

        logger.info(
            "memory.neuro_recall.completed",
            extra={
                "tenant_id": request.tenant_id,
                "user_id": request.user_id,
                "correlation_id": request.correlation_id,
                "request_id": request.request_id,
                "retriever_count": len(self._retrievers),
                "failed_retriever_count": len(failures),
                "timed_out_retriever_count": len(pending),
                "raw_candidate_count": len(raw_candidates),
                "rejected_candidate_count": rejected_count,
                "deduped_candidate_count": len(ranked),
                "result_count": len(selected),
                "degraded": degraded,
                "latency_budget_ms": latency_budget_ms,
                "retrieval_strategy": retrieval_strategy,
            },
        )
        return RecallResult(
            memories=tuple(selected),
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            query=request.query,
            latency_ms=(time.perf_counter() - started) * 1000,
            degraded=degraded,
            degradation_reason=degradation_reason,
            provenance=provenance,
            source_health=tuple(source_health),
            retrieval_strategy=retrieval_strategy,
        )

    @staticmethod
    def _to_candidate(
        memory: MemoryEntry,
        request: RecallRequest,
    ) -> MemoryCandidate:
        metadata = memory.metadata
        custom = (
            metadata.custom
            if metadata and isinstance(metadata.custom, dict)
            else {}
        )
        source = str(
            custom.get("source_store")
            or (metadata.source if metadata else "unknown")
        )
        provenance = custom.get("provenance", {})
        candidate = MemoryCandidate(
            id=str(memory.id),
            text=str(memory.content or ""),
            memory_class=MemoryClass.EPISODIC,
            source=source,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            confidence=float(memory.confidence or 0.0),
            importance=float(memory.importance or 0.0) / 10.0,
            freshness=float(custom.get("freshness", 1.0) or 1.0),
            provenance=provenance if isinstance(provenance, dict) else {},
            created_at=memory.created_at,
            updated_at=memory.updated_at,
            expires_at=memory.expires_at,
            metadata=custom,
        )
        candidate.memory_class = classify_memory_candidate(candidate)
        candidate.metadata["memory_class"] = candidate.memory_class.value
        candidate.metadata["memory_class_weight"] = {
            "stm": 1.0,
            "episodic": 0.95,
            "semantic": 1.0,
            "procedural": 0.9,
            "lesson": 0.8,
            "quarantine": 0.2,
        }.get(candidate.memory_class.value, 1.0)
        return candidate

    @staticmethod
    def _sort_key(item: MemoryEntry) -> tuple[float, float, float]:
        timestamp = getattr(item, "timestamp", None)
        try:
            timestamp_value = (
                float(timestamp.timestamp()) if timestamp is not None else 0.0
            )
        except (AttributeError, OSError, OverflowError, TypeError, ValueError):
            timestamp_value = 0.0
        return (
            float(getattr(item, "relevance", 0.0) or 0.0),
            float(getattr(item, "confidence", 0.0) or 0.0),
            timestamp_value,
        )


__all__ = [
    "DEFAULT_RECALL_LATENCY_BUDGET_MS",
    "MAX_RECALL_LATENCY_BUDGET_MS",
    "NeuroRecall",
    "RecallRequest",
    "RecallResult",
    "RecallRetriever",
    "RecallScopeError",
]
