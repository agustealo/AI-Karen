"""Targeted NeuroRecall strategy for exact personal predicates.

An exact predicate (e.g. favorite_color) must be certifiable by the
profile-predicate source alone: its SQL filters by attribute before LIMIT
and emits a batch-completeness receipt. Unrelated slow/failing sources
must not invalidate that evidence, while every non-exact question keeps
the full composition. Sufficiency stays fail-closed whenever the
targeted batch itself is incomplete.
"""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from ai_karen_engine.core.context.contracts import (
    ContextEvidence, EvidenceContradiction, EvidenceContradictionStatus,
    EvidenceFactSemantics, EvidenceScope, EvidenceSource,
    EvidenceTemporalContext,
)
from ai_karen_engine.core.memory.retrieval.neuro_recall import (
    NeuroRecall, RecallRequest,
)
from ai_karen_engine.core.memory.semantic_contract import FactCardinality
from ai_karen_engine.core.memory.types import (
    MemoryEntry, MemoryMetadata, RecallCandidateBatch,
)
from ai_karen_engine.core.runtime.evidence_sufficiency import (
    EvidenceSufficiencyStatus, evaluate_personal_evidence,
)
from ai_karen_engine.platform.memory.postgres import profile_retriever

TENANT = "tenant-1"
USER = "user-1"


class _ProfileSource:
    """Fake profile-predicate source with the canonical targeted marker."""

    PREDICATE_SOURCE = "profile_fact"

    def __init__(self, memories):
        self.memories = memories
        self.calls = 0

    async def recall(self, query):
        self.calls += 1
        return RecallCandidateBatch(list(self.memories), complete=True)


class _SlowSource:
    def __init__(self):
        self.calls = 0

    async def recall(self, query):
        self.calls += 1
        await asyncio.sleep(0.3)
        return []


def _favorite_color_memory() -> MemoryEntry:
    fact_id = "fact-color-1"
    return MemoryEntry(
        id=fact_id,
        content="favorite_color: black",
        relevance=0.55,
        confidence=0.9,
        importance=7.0,
        metadata=MemoryMetadata(
            tenant_id=TENANT,
            user_id=USER,
            source="postgres_profile_fact",
            custom={
                "source_store": "postgres",
                "memory_class": "semantic",
                "profile_fact_id": fact_id,
                "event_id": "event-1",
                "attribute": "favorite_color",
                "cardinality": "singleton",
                "semantic_scope": {},
                "provenance": {
                    "store": "postgres",
                    "record_type": "profile_fact",
                    "fact_id": fact_id,
                    "event_id": "event-1",
                    "source_type": "chat_user",
                    "source_ref": "source-1",
                },
            },
        ),
    )


@pytest.mark.asyncio
async def test_exact_predicate_skips_unrelated_slow_source_without_degrading():
    profile = _ProfileSource([_favorite_color_memory()])
    slow = _SlowSource()
    service = NeuroRecall(retrievers=(slow, profile))
    result = await service.recall(
        RecallRequest(
            query="What's my favorite color?",
            tenant_id=TENANT,
            user_id=USER,
            latency_budget_ms=50,
        )
    )
    assert slow.calls == 0
    assert profile.calls == 1
    assert result.retrieval_strategy == "targeted_profile"
    assert result.degraded is False
    assert [memory.id for memory in result.memories] == ["fact-color-1"]
    by_name = {row["retriever"]: row for row in result.source_health}
    assert by_name["_SlowSource"]["status"] == "skipped"
    assert by_name["_ProfileSource"]["status"] == "success"
    assert by_name["_ProfileSource"]["candidate_batch_complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "Who am I?",
    "What was my favorite color last year?",
    "What were we working on yesterday?",
])
async def test_non_exact_questions_keep_full_composition(query):
    profile = _ProfileSource([])
    slow = _SlowSource()
    service = NeuroRecall(retrievers=(slow, profile))
    result = await service.recall(
        RecallRequest(query=query, tenant_id=TENANT, user_id=USER,
                      latency_budget_ms=30)
    )
    assert slow.calls == 1
    assert result.retrieval_strategy == "full"
    assert result.degraded is True
    assert result.degradation_reason == "recall_deadline_exceeded"


@pytest.mark.asyncio
async def test_favorite_food_absence_is_truthful_not_degraded():
    profile = _ProfileSource([])
    slow = _SlowSource()
    service = NeuroRecall(retrievers=(slow, profile))
    result = await service.recall(
        RecallRequest(
            query="What's my favorite food?",
            tenant_id=TENANT,
            user_id=USER,
            latency_budget_ms=50,
        )
    )
    assert slow.calls == 0
    assert result.memories == ()
    assert result.degraded is False
    assert result.retrieval_strategy == "targeted_profile"


def _context_with_color_fact(health, *, status="success"):
    item = ContextEvidence(
        evidence_id="fact-color-1",
        source=EvidenceSource.MEMORY,
        content="favorite_color: black",
        scope=EvidenceScope(tenant_id=TENANT, user_id=USER),
        temporal=EvidenceTemporalContext(),
        contradiction=EvidenceContradiction(
            status=EvidenceContradictionStatus.NONE
        ),
        fact_semantics=EvidenceFactSemantics(
            attribute="favorite_color", cardinality=FactCardinality.SINGLETON,
        ),
    )
    return SimpleNamespace(
        tenant_id=TENANT, user_id=USER,
        authorized_sources=["memory"], denied_sources=[], unresolved_sources=[],
        evidence=[item],
        metadata={
            "memory_recall_status": status,
            "memory_degraded": status == "degraded",
            "memory_retrieval_health": {"source_health": health},
        },
    )


def test_targeted_receipt_certifies_exact_predicate_in_sufficiency():
    ctx = _context_with_color_fact([
        {"retriever": "PostgresProfileRecallRetriever", "status": "success",
         "candidate_count": 1, "candidate_batch_complete": True},
        {"retriever": "HybridRetrievalRouter", "status": "skipped",
         "candidate_count": 0, "reason": "targeted_profile_strategy"},
    ])
    result = evaluate_personal_evidence(
        ctx, tenant_id=TENANT, user_id=USER, attribute="favorite_color",
    )
    assert result.status is EvidenceSufficiencyStatus.SUPPORTED
    assert result.value == "black"


def test_incomplete_targeted_batch_still_fails_closed():
    ctx = _context_with_color_fact([
        {"retriever": "PostgresProfileRecallRetriever", "status": "timeout",
         "candidate_count": 0},
    ], status="degraded")
    result = evaluate_personal_evidence(
        ctx, tenant_id=TENANT, user_id=USER, attribute="favorite_color",
    )
    assert result.status is EvidenceSufficiencyStatus.AMBIGUOUS
    assert result.reason == "incomplete_memory_retrieval"
    assert not result.may_assert


class _CapturingSession:
    def __init__(self):
        # Conflict-aware recall issues additional bounded reads after the
        # fact query; contract assertions target the fact query (first).
        self.statements: list = []

    async def execute(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(
            all=lambda: [], scalars=lambda: SimpleNamespace(all=lambda: []),
        )

    @property
    def statement(self):
        return self.statements[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("text, filtered", [
    ("What's my favorite color?", True),
    ("Who am I?", False),
])
async def test_profile_recall_filters_exact_attribute_before_limit(
    monkeypatch, text, filtered,
):
    session = _CapturingSession()

    @asynccontextmanager
    async def scoped_session(*, tenant_id):
        yield session

    monkeypatch.setattr(
        profile_retriever, "async_transaction_scope", scoped_session,
    )
    query = SimpleNamespace(
        text=text, tenant_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()),
        top_k=5,
    )
    await profile_retriever.PostgresProfileRecallRetriever().recall(query)
    compiled = session.statement.compile(dialect=postgresql.dialect())
    sql = str(compiled).lower()
    # The consent subquery has its own ORDER BY; the main ordering is last.
    where_sql = sql.rsplit(" order by ", 1)[0]
    if filtered:
        assert "attribute =" in where_sql
        assert "favorite_color" in compiled.params.values()
    else:
        assert "attribute =" not in where_sql
