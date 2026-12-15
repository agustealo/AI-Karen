"""KPERSONAL-01H adversarial belief-lifecycle proof on real PostgreSQL.

Covers the mandated scenario matrix for the governed belief-conflict
lifecycle: conflict writing, multiple competing assertions, uncertainty,
idempotent replay, corrections, resolution decisions, stale/replay
protection, transaction recovery, historical reconciliation, isolation and
targeted-recall correctness with the 300 ms budget. No mocked completeness:
every assertion inspects actual database rows, receipts and recall output.

Run with: KAREN_TEST_POSTGRES_MEMORY=1 DATABASE_URL=... pytest tests/integration/test_live_belief_conflict_lifecycle.py
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select

from ai_karen_engine.core.memory.belief_resolution import (
    BeliefResolutionReason,
)
from ai_karen_engine.core.memory.formation.service import MemoryFormationService
from ai_karen_engine.core.memory.projections.base import ProjectionWorker
from ai_karen_engine.core.memory.projections.manager import ProjectionManager
from ai_karen_engine.core.memory.types import MemoryQuery
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.platform.memory.postgres.belief_conflict import (
    belief_conflict_identity,
)
from ai_karen_engine.platform.memory.postgres.belief_recovery import (
    reconcile_historical_belief_projections,
    replay_pending_profile_projections,
)
from ai_karen_engine.platform.memory.postgres.conflict_service import (
    BeliefConflictResolutionError,
    PostgresBeliefConflictService,
)
from ai_karen_engine.platform.memory.postgres.derived_projector import (
    PostgresDerivedMemoryProjector,
)
from ai_karen_engine.platform.memory.postgres.ledger_models import (
    ConsentScope,
    ContradictionEvent,
    MemoryAssertion,
    MemoryEvent,
    ProfileFact,
    ProjectionStatus,
)
from ai_karen_engine.platform.memory.postgres.profile_retriever import (
    PostgresProfileRecallRetriever,
)
from ai_karen_engine.platform.memory.postgres.vault import PostgresNeuroVault

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_POSTGRES_MEMORY") != "1",
        reason="requires isolated migrated PostgreSQL memory test database",
    ),
]


class _NoopWorker(ProjectionWorker):
    def __init__(self) -> None:
        super().__init__("noop_view")

    async def project(self, event_data, assertion_data=None) -> bool:
        return True


def _formation() -> MemoryFormationService:
    return MemoryFormationService(
        vault_factory=lambda t: PostgresNeuroVault(
            session_factory=lambda: async_transaction_scope(tenant_id=t)
        ),
        derived_projector=PostgresDerivedMemoryProjector(
            ProjectionManager({"noop_view": _NoopWorker()})
        ),
    )


def _conflict_service() -> PostgresBeliefConflictService:
    return PostgresBeliefConflictService(
        PostgresDerivedMemoryProjector(
            ProjectionManager({"noop_view": _NoopWorker()})
        )
    )


POLICY = {"allowed_capabilities": ["memory.write", "memory.read"]}


async def _provision(tenant_id: str, user_id: str) -> None:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        session.add(ConsentScope(
            tenant_id=uuid.UUID(tenant_id),
            user_id=uuid.UUID(user_id),
            scope_name="memory.write",
            is_granted=True,
        ))


async def _form(text: str, tenant_id: str, user_id: str, conversation: str) -> dict:
    return await _formation().process_interaction(
        text=text,
        tenant_id=tenant_id,
        user_id=user_id,
        source_type="chat_user",
        source_ref=conversation,
        metadata={"conversation_id": conversation, "session_id": conversation},
        session_id=conversation,
        conversation_id=conversation,
        actor_id=user_id,
        policy_context=POLICY,
    )


async def _open_conflicts(tenant_id: str) -> list[ContradictionEvent]:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        rows = (await session.execute(
            select(ContradictionEvent)
            .where(
                ContradictionEvent.tenant_id == uuid.UUID(tenant_id),
                ContradictionEvent.resolution_status.in_(("open", "deferred")),
            )
            .order_by(ContradictionEvent.created_at.asc())
        )).scalars().all()
        session.expunge_all()
        return list(rows)


async def _active_fact(tenant_id: str, user_id: str, attribute: str) -> ProfileFact | None:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ProfileFact).where(
                ProfileFact.tenant_id == uuid.UUID(tenant_id),
                ProfileFact.user_id == uuid.UUID(user_id),
                ProfileFact.attribute == attribute,
                ProfileFact.valid_to.is_(None),
            ).order_by(ProfileFact.updated_at.desc()).limit(1)
        )).scalar_one_or_none()
        if row is not None:
            session.expunge(row)
        return row


async def _statuses(tenant_id: str) -> dict[str, str]:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        rows = (await session.execute(
            select(ProjectionStatus).where(
                ProjectionStatus.target_store == "profile_fact",
            )
        )).scalars().all()
        mapping = {
            str(row.event_id): str(row.status) for row in rows
        }
        return mapping


async def _recall(tenant_id: str, user_id: str, text: str):
    return await PostgresProfileRecallRetriever().recall(MemoryQuery(
        tenant_id=tenant_id, user_id=user_id, text=text, top_k=10,
    ))


async def test_competing_assertion_records_attributable_open_conflict():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    r1 = await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    assert r1["status"] == "success" and r1["persisted"] == 1
    r2 = await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    assert r2["status"] == "success" and r2["persisted"] == 1

    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.resolution_status == "open"
    assert conflict.conflict_reason == BeliefResolutionReason.UNRESOLVED_CONFLICT.value
    assert conflict.attribute == "favorite_color"
    values = {str(item["value"]).casefold() for item in conflict.competing_assertions}
    assert values == {"black", "red"}
    roles = {str(item["role"]) for item in conflict.competing_assertions}
    assert roles == {"incoming", "active_belief"}
    # Ownership binding and idempotent identity are durable.
    assert str(conflict.tenant_id) == tenant_id and str(conflict.user_id) == user_id
    assert conflict.conflict_key == belief_conflict_identity(
        tenant_id=tenant_id, user_id=user_id,
        category=str(conflict.category), attribute="favorite_color",
        slot_qualifiers=dict(conflict.slot_qualifiers or {}),
        cardinality=str(conflict.cardinality),
        competing_values=["red", "black"],
    )

    statuses = await _statuses(tenant_id)
    assert statuses[str(conflict.event_id)] == "conflict_recorded"

    # The active belief is unchanged and disclosed, not silently certified.
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact is not None and fact.value["value"] == "black"

    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    entries = list(batch)
    assert entries, "recall must still answer from the last supported belief"
    assert all(
        getattr(entry.metadata, "contradiction_status", None) == "confirmed"
        for entry in entries
    )
    ids = set(getattr(entries[0].metadata, "conflicting_evidence_ids", None) or [])
    assert str(conflict.contradiction_id) in ids

    started = time.perf_counter()
    await _recall(tenant_id, user_id, "What is my favorite color?")
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert elapsed_ms < 300, f"targeted recall exceeded 300ms budget: {elapsed_ms:.1f}"


async def test_repeated_identical_evidence_is_idempotent_and_attributable():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    first = (await _open_conflicts(tenant_id))[0]

    # The same competing value asserted again through new governed evidence.
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))

    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 1, "the same evidence relationship must not duplicate rows"
    second = conflicts[0]
    assert second.contradiction_id == first.contradiction_id
    listed = {
        str(item["assertion_id"]) for item in second.competing_assertions
        if item.get("role") == "incoming"
    }
    assert len(listed) == 2, "every repeated assertion stays attributable"

    # Literal replay of the SAME event (idempotency of the writer itself).
    replay = await replay_pending_profile_projections(
        _conflict_service()._projector,
        tenant_id=tenant_id, user_id=user_id,
    )
    assert replay["replayed"] == 0
    conflicts_after = await _open_conflicts(tenant_id)
    assert len(conflicts_after) == 1
    assert len({
        str(item["assertion_id"]) for item in conflicts_after[0].competing_assertions
        if item.get("role") == "incoming"
    }) == 2


async def test_three_competing_assertions_all_remain_attributable():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    for color in ("black", "red", "blue"):
        await _form(f"My favorite color is {color}.", tenant_id, user_id, str(uuid.uuid4()))
    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 2, "each distinct competing relationship keeps its own row"
    attributed_values = {
        str(item["value"]).casefold()
        for conflict in conflicts
        for item in conflict.competing_assertions
    }
    assert attributed_values == {"black", "red", "blue"}, (
        "no competing assertion may be discarded by slot uniqueness"
    )
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact.value["value"] == "black"


async def test_uncertain_quarantine_records_no_conflict():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    result = await _form(
        "I think I might prefer blue.", tenant_id, user_id, str(uuid.uuid4()),
    )
    # Uncertain evidence may be committed for review without a conflict row.
    assert result["persisted"] in (0, 1)
    conflicts = await _open_conflicts(tenant_id)
    assert not conflicts, "uncertainty must not manufacture a contradiction record"
    statuses = await _statuses(tenant_id)
    uncertain = [status for status in statuses.values() if status == "quarantined_uncertain"]
    assert uncertain or result["persisted"] == 0
    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    assert all(
        getattr(entry.metadata, "contradiction_status", None) is None
        for entry in batch
    )


async def test_explicit_correction_supersedes_and_closes_conflicts():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    assert len(await _open_conflicts(tenant_id)) == 1

    r3 = await _form(
        "Actually, my favorite color is teal.", tenant_id, user_id, str(uuid.uuid4()),
    )
    assert r3["status"] == "success"
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact.value["value"] == "teal"
    conflicts = await _open_conflicts(tenant_id)
    assert not conflicts, "a trusted correction reconciles affected open conflicts"
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        resolved = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.tenant_id == uuid.UUID(tenant_id),
                ContradictionEvent.resolution_status == "resolved",
            )
        )).scalars().all()
        assert len(resolved) == 1
        assert resolved[0].resolution_decision == "superseded_by_correction"
        assert resolved[0].resolved_at is not None

    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    entries = list(batch)
    assert entries and entries[0].content == "favorite_color: teal"
    assert all(
        getattr(entry.metadata, "contradiction_status", None) is None
        for entry in entries
    )
    assert batch.complete is True


async def test_failure_between_persist_and_projection_is_pending_then_recoverable():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact is not None
    # Simulate the crash window: durable evidence exists, the belief
    # projection and its status are missing.
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        await session.execute(delete(ProfileFact).where(
            ProfileFact.tenant_id == uuid.UUID(tenant_id),
        ))
        await session.execute(delete(ProjectionStatus).where(
            ProjectionStatus.target_store == "profile_fact",
        ))

    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    health_receipt = getattr(batch, "source_receipt", {})
    assert health_receipt.get("projection_pending") is True, (
        "recall must distinguish missing projection from a confident missing answer"
    )
    assert list(batch) == []

    result = await replay_pending_profile_projections(
        _conflict_service()._projector,
        tenant_id=tenant_id, user_id=user_id,
    )
    assert result["replayed"] == 1
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact is not None and fact.value["value"] == "black"
    statuses = await _statuses(tenant_id)
    assert "completed" in set(statuses.values())

    # Retries are idempotent.
    result2 = await replay_pending_profile_projections(
        _conflict_service()._projector,
        tenant_id=tenant_id, user_id=user_id,
    )
    assert result2["replayed"] == 0


async def test_resolution_retain_existing_rejects_replay_and_stale_revision():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    service = _conflict_service()

    # Stale revision: the expected active fact does not match.
    with pytest.raises(BeliefConflictResolutionError) as stale:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="retain_existing", actor_id=user_id,
            expected_active_fact_id=str(uuid.uuid4()),
        )
    assert "stale_active_revision" in str(stale.value)

    resolved = await service.resolve_conflict(
        tenant_id=tenant_id, user_id=user_id,
        contradiction_id=str(conflict.contradiction_id),
        decision="retain_existing", actor_id=user_id,
        expected_active_fact_id=str(fact.fact_id),
        resolution_note="keeping black",
    )
    assert resolved["resolution_status"] == "resolved"
    assert resolved["belief_changed"] is False

    # Replay of the same resolution is rejected fail-closed.
    with pytest.raises(BeliefConflictResolutionError) as replay:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="retain_existing", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )
    assert "conflict_already_resolved" in str(replay.value)

    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact.value["value"] == "black"
    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    assert all(
        getattr(entry.metadata, "contradiction_status", None) is None
        for entry in batch
    )


async def test_resolution_confirm_incoming_promotes_competing_value():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    incoming = next(
        item for item in conflict.competing_assertions if item["role"] == "incoming"
    )

    result = await _conflict_service().resolve_conflict(
        tenant_id=tenant_id, user_id=user_id,
        contradiction_id=str(conflict.contradiction_id),
        decision="confirm_incoming", actor_id=user_id,
        expected_active_fact_id=str(fact.fact_id),
    )
    assert result["belief_changed"] is True
    assert result["confirmed_event_id"] == str(incoming["event_id"])

    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact.value["value"] == "red", "the owner-confirmed value becomes the belief"
    assert not await _open_conflicts(tenant_id)

    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    entries = list(batch)
    assert entries and entries[0].content == "favorite_color: red"
    assert batch.complete is True
    assert all(
        getattr(entry.metadata, "contradiction_status", None) is None
        for entry in entries
    )


async def test_resolution_correct_to_writes_through_neurovault():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    fact = await _active_fact(tenant_id, user_id, "favorite_color")

    result = await _conflict_service().resolve_conflict(
        tenant_id=tenant_id, user_id=user_id,
        contradiction_id=str(conflict.contradiction_id),
        decision="correct_to", actor_id=user_id,
        expected_active_fact_id=str(fact.fact_id),
        corrected_value="navy",
    )
    assert result["belief_changed"] is True and result["corrected_value"] == "navy"
    # The correction went through NeuroVault: a durable canonical event exists.
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        event = (await session.execute(
            select(MemoryEvent).where(
                MemoryEvent.event_id == uuid.UUID(result["correction_event_id"])
            )
        )).scalar_one_or_none()
        assert event is not None and event.source_type == "profile_correction"
        assertion = (await session.execute(
            select(MemoryAssertion).where(
                MemoryAssertion.event_id == event.event_id
            )
        )).scalars().all()
        assert assertion, "the durable correction keeps its canonical assertion"

    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact.value["value"] == "navy"
    assert not await _open_conflicts(tenant_id)


async def test_resolution_defer_and_cross_user_protection():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    other_user = str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    service = _conflict_service()

    with pytest.raises(BeliefConflictResolutionError) as denied:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=other_user,
            contradiction_id=str(conflict.contradiction_id),
            decision="retain_existing", actor_id=other_user,
            expected_active_fact_id=str(uuid.uuid4()),
        )
    assert "conflict_not_found" in str(denied.value) or "resolution_not_owner" in str(denied.value)

    result = await service.resolve_conflict(
        tenant_id=tenant_id, user_id=user_id,
        contradiction_id=str(conflict.contradiction_id),
        decision="defer", actor_id=user_id,
    )
    assert result["resolution_status"] == "deferred"
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.contradiction_id == conflict.contradiction_id
            )
        )).scalar_one()
        assert row.resolution_status == "deferred"
        assert row.resolution_decision == "defer"
        assert row.resolved_at is None, "deferral is not a durable resolution"


async def test_cross_tenant_isolation_enforced_by_rls():
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    user_a = str(uuid.uuid4())
    await _provision(tenant_a, user_a)
    await _form("My favorite color is black.", tenant_a, user_a, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_a, user_a, str(uuid.uuid4()))
    assert len(await _open_conflicts(tenant_a)) == 1

    # RLS: a non-superuser role scoped to tenant_b cannot see tenant_a rows.
    import psycopg2
    from urllib.parse import urlsplit, urlunsplit

    database_url = os.environ["DATABASE_URL"]

    def _uri_for(db: str) -> str:
        parts = urlsplit(database_url)
        return urlunsplit((parts.scheme, parts.netloc, "/" + db, parts.query, ""))

    admin = psycopg2.connect(database_url)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT rolname FROM pg_roles WHERE rolname = 'karen_rls_tester'")
            if cur.fetchone() is None:
                cur.execute(
                    "CREATE ROLE karen_rls_tester LOGIN PASSWORD 'rls_test'"
                )
            cur.execute("GRANT USAGE ON SCHEMA public TO karen_rls_tester")
            for table in (
                "contradiction_event", "memory_event", "memory_assertion",
                "profile_fact", "projection_status", "consent_scope",
            ):
                cur.execute(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO karen_rls_tester"
                )
    except psycopg2.Error:
        pytest.skip("database role management requires elevated test credentials")
    finally:
        admin.close()

    admin_parts = urlsplit(database_url)
    rls_target = urlunsplit((
        "postgresql", admin_parts.netloc, admin_parts.path, admin_parts.query, "",
    ))
    with psycopg2.connect(rls_target, user="karen_rls_tester", password="rls_test") as conn:
        with conn.cursor() as cur:
            cur.execute("SET app.current_tenant_id = %s", (tenant_b,))
            cur.execute("SELECT count(*) FROM contradiction_event")
            assert cur.fetchone()[0] == 0, "RLS must hide other tenants' conflicts"
            cur.execute("SET app.current_tenant_id = %s", (tenant_a,))
            cur.execute("SELECT count(*) FROM contradiction_event")
            assert cur.fetchone()[0] == 1, "own-tenant rows remain visible under RLS"


async def test_historical_reconciliation_backfills_governed_state():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    # Simulate a pre-lifecycle database: belief/conflict projections missing
    # while canonical evidence remains committed.
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        await session.execute(delete(ContradictionEvent).where(
            ContradictionEvent.tenant_id == uuid.UUID(tenant_id),
        ))
        await session.execute(delete(ProfileFact).where(
            ProfileFact.tenant_id == uuid.UUID(tenant_id),
        ))
        await session.execute(delete(ProjectionStatus).where(
            ProjectionStatus.target_store == "profile_fact",
        ))

    result = await reconcile_historical_belief_projections(
        _conflict_service()._projector,
        tenant_id=tenant_id, user_id=user_id,
    )
    assert result["replayed"] >= 1
    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 1, "historical competing evidence is reconciled into a conflict"
    values = {str(item["value"]).casefold() for item in conflicts[0].competing_assertions}
    assert values == {"black", "red"}, "stored semantics are preserved verbatim"
    statuses = await _statuses(tenant_id)
    assert set(statuses.values()) <= {"completed", "conflict_recorded"}

    # Idempotent second run.
    result2 = await reconcile_historical_belief_projections(
        _conflict_service()._projector,
        tenant_id=tenant_id, user_id=user_id,
    )
    assert result2["replayed"] == 0
    assert len(await _open_conflicts(tenant_id)) == 1


async def test_targeted_recall_conflict_values_when_no_fact_remains():
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        await session.execute(delete(ProfileFact).where(
            ProfileFact.fact_id == fact.fact_id,
        ))

    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    entries = list(batch)
    assert entries, "open conflicts must surface attributable values when no fact answers"
    contents = {entry.content for entry in entries}
    assert "favorite_color: black" in contents and "favorite_color: red" in contents
    assert all(
        getattr(entry.metadata, "contradiction_status", None) == "confirmed"
        for entry in entries
    )


async def test_concurrent_confirm_resolutions_exactly_one_wins():
    """BEL-01: the durable claim makes concurrent resolutions atomic.

    Two simultaneous confirm_incoming resolutions against the same expected
    revision must produce exactly one durable resolution receipt; the loser
    fails closed (in-progress or already-resolved) and the belief changes
    exactly once.
    """
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    service = _conflict_service()

    async def attempt():
        return await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )

    results = await asyncio.gather(attempt(), attempt(), return_exceptions=True)
    successes = [item for item in results if isinstance(item, dict)]
    failures = [
        item for item in results
        if isinstance(item, BeliefConflictResolutionError)
    ]
    assert len(successes) == 1, f"expected exactly one winner, got {results!r}"
    assert len(failures) == 1, f"expected exactly one fail-closed loser, got {results!r}"
    assert successes[0]["resolution_status"] == "resolved"
    assert successes[0]["belief_changed"] is True
    assert successes[0]["active_fact_id"]

    fact_after = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact_after.value["value"] == "red"
    assert str(fact_after.fact_id) == successes[0]["active_fact_id"]
    assert not await _open_conflicts(tenant_id)


async def test_expired_incoming_suppressed_and_failed_mutation_releases_claim():
    """BEL-06 + BEL-01 compensation on real PostgreSQL.

    Expiring the incoming assertion must (a) suppress its snapshot value
    from consumer reads immediately, (b) make confirm_incoming fail closed
    with no receipt, and (c) release the resolution claim so the conflict
    returns to a clean open state that can still be resolved later.
    """
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    conflict = (await _open_conflicts(tenant_id))[0]
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    service = _conflict_service()
    incoming = next(
        item for item in conflict.competing_assertions if item["role"] == "incoming"
    )
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        assertion = (await session.execute(
            select(MemoryAssertion).where(
                MemoryAssertion.assertion_id == uuid.UUID(str(incoming["assertion_id"]))
            )
        )).scalar_one()
        assertion.valid_to = datetime.utcnow() - timedelta(minutes=1)

    # (a) Consumer reads never surface the expired snapshot value, and the
    # current belief revision is exposed for optimistic binding.
    listed = await service.list_user_conflicts(tenant_id=tenant_id, user_id=user_id)
    assert listed["count"] == 1
    listed_conflict = listed["conflicts"][0]
    assert listed_conflict["active_fact_id"] == str(fact.fact_id)
    listed_values = {
        str(item["value"]).casefold()
        for item in listed_conflict["competing_values"]
    }
    assert listed_values == {"black"}, "expired incoming value must be suppressed"

    # Recall disclosure is bound by the same eligibility filter: the
    # expired incoming value must not appear in any disclosed payload.
    batch = await _recall(tenant_id, user_id, "What is my favorite color?")
    for entry in batch:
        for payload in entry.metadata.custom.get("profile_conflicts") or []:
            disclosed_values = {
                str(item["value"]).casefold()
                for item in payload.get("competing_values") or []
            }
            assert "red" not in disclosed_values
        assert entry.content != "favorite_color: red"

    # (b) Confirming ineligible evidence fails closed; no receipt is issued.
    with pytest.raises(BeliefConflictResolutionError):
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )

    # (c) The claim was released: clean open row, resolvable afterwards.
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.contradiction_id == conflict.contradiction_id
            )
        )).scalar_one()
        assert row.resolution_status == "open"
        assert row.resolution_decision is None
        assert not str(row.resolution_note or "").startswith("__claim__:")

    resolved = await service.resolve_conflict(
        tenant_id=tenant_id, user_id=user_id,
        contradiction_id=str(conflict.contradiction_id),
        decision="retain_existing", actor_id=user_id,
        expected_active_fact_id=str(fact.fact_id),
    )
    assert resolved["resolution_status"] == "resolved"
    assert resolved["active_fact_id"] == str(fact.fact_id)
    fact_after = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact_after.value["value"] == "black"
