"""Live PostgreSQL proof of recovery selection, not mutation authorization."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.platform.memory.postgres.belief_recovery import (
    reconcile_historical_belief_projections,
    replay_pending_profile_projections,
    replay_profile_projection_for_event,
)
from ai_karen_engine.platform.memory.postgres.ledger_models import (
    ConsentScope, MemoryAssertion, MemoryEvent,
)


pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_POSTGRES_MEMORY") != "1",
        reason="isolated PostgreSQL memory test database required",
    ),
]


async def test_recovery_filters_before_limit_and_dispatches_actual_event_owner():
    tenant, owner_a, owner_b, revoked_owner = (uuid.uuid4() for _ in range(4))
    now = datetime.utcnow()
    old = now - timedelta(days=2)
    event_ids = []
    consent_id = uuid.uuid4()
    projector = SimpleNamespace(project=AsyncMock(return_value={"profile_fact": True}))

    async def seed(
        owner, *, order, signal_type="preference", legacy=False,
        event_expired=False, assertion_expired=False, assertion_present=True,
        assertion_consent="granted",
    ):
        event_id, assertion_id = uuid.uuid4(), uuid.uuid4()
        event_ids.append(event_id)
        content = "My favorite color is green."
        semantics = {
            "signal_type": signal_type,
            "category": "preference",
            "attribute": "favorite_color",
            "normalized_value": "green",
        }
        custom = {"signal_semantics": semantics}
        if not legacy:
            custom["signal_type"] = signal_type
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            session.add(MemoryEvent(
                event_id=event_id, tenant_id=tenant, user_id=owner,
                source_type="chat_user", payload_hash=uuid.uuid4().hex,
                event_type="memory_persisted", confidence=0.95,
                payload={"content": content, "metadata": {"custom": custom},
                         "vault": {"consent_scope": "memory.write"}},
                consent_state="granted", valid_from=old,
                valid_to=now - timedelta(days=1) if event_expired else None,
                created_at=old + timedelta(seconds=order),
            ))
            await session.flush()
            if assertion_present:
                session.add(MemoryAssertion(
                    assertion_id=assertion_id, event_id=event_id,
                    tenant_id=tenant, user_id=owner, content=content,
                    consent_state=assertion_consent, valid_from=old,
                    valid_to=now - timedelta(days=1) if assertion_expired else None,
                ))
        return event_id, assertion_id

    try:
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            session.add(ConsentScope(
                scope_id=consent_id, tenant_id=tenant, user_id=revoked_owner,
                scope_name="memory.write", is_granted=False,
            ))
        rejected = []
        for order in range(3):
            event, _ = await seed(owner_a, order=order, signal_type="goal")
            rejected.append((event, owner_a))
        for order, kwargs in enumerate((
            {"event_expired": True}, {"assertion_expired": True},
            {"assertion_present": False}, {"assertion_consent": "revoked"},
        ), 3):
            event, _ = await seed(owner_a, order=order, **kwargs)
            rejected.append((event, owner_a))
        event, _ = await seed(revoked_owner, order=7)
        rejected.append((event, revoked_owner))
        eligible_a, assertion_a = await seed(owner_a, order=8, legacy=True)
        eligible_b, assertion_b = await seed(owner_b, order=9)

        # Actual database selection; the projector spy verifies dispatch
        # identity, not successful live mutation or idempotence.
        result = await replay_pending_profile_projections(
            projector, tenant_id=str(tenant), user_id=str(owner_a), batch_limit=1,
        )
        assert result["pending_scanned"] == result["replayed"] == 1
        call = projector.project.await_args.kwargs
        assert call["event_id"] == str(eligible_a)
        assert call["memory_id"] == str(assertion_a)
        assert call["user_id"] == str(owner_a)
        projector.project.reset_mock()
        result = await reconcile_historical_belief_projections(
            projector, tenant_id=str(tenant), batch_limit=2,
        )
        assert result["candidates_scanned"] == result["replayed"] == 2
        assert [
            (call.kwargs["event_id"], call.kwargs["user_id"], call.kwargs["memory_id"])
            for call in projector.project.await_args_list
        ] == [
            (str(eligible_a), str(owner_a), str(assertion_a)),
            (str(eligible_b), str(owner_b), str(assertion_b)),
        ]
        projector.project.reset_mock()
        for event, owner in rejected + [(eligible_a, owner_b)]:
            result = await replay_profile_projection_for_event(
                projector, tenant_id=str(tenant), user_id=str(owner),
                event_id=str(event),
            )
            assert result["outcome"] == "event_not_found"
        projector.project.assert_not_awaited()
    finally:
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(delete(MemoryEvent).where(
                MemoryEvent.tenant_id == tenant,
                MemoryEvent.event_id.in_(event_ids),
            ))
            await session.execute(delete(ConsentScope).where(
                ConsentScope.tenant_id == tenant,
                ConsentScope.scope_id == consent_id,
            ))


@pytest.mark.parametrize("case", ["revoked", "expired"])
async def test_projection_rechecks_authority_after_real_consent_lock_wait(monkeypatch, case):
    """Real PostgreSQL authorization contention; controlled clock for expiry."""
    import asyncio
    from sqlalchemy import select
    from ai_karen_engine.core.memory.signals import MemorySignal
    from ai_karen_engine.platform.memory.postgres import derived_projector as module
    from ai_karen_engine.platform.memory.postgres.consent_filter import lock_consent_authorization
    from ai_karen_engine.platform.memory.postgres.ledger_models import ProfileFact, ProjectionStatus

    tenant, owner, event_id, assertion_id = (uuid.uuid4() for _ in range(4))
    now = datetime.utcnow()
    expires = now + timedelta(minutes=1)
    clock = [now]

    class ControlledDateTime(datetime):
        @classmethod
        def utcnow(cls):
            return clock[0]

    monkeypatch.setattr(module, "datetime", ControlledDateTime)
    attempted = asyncio.Event()
    acquired = asyncio.Event()

    async def observe_lock(session, **kwargs):
        assert kwargs == {
            "tenant_id": tenant, "user_id": owner, "scope_name": "memory.write",
        }
        attempted.set()
        await lock_consent_authorization(session, **kwargs)
        acquired.set()

    monkeypatch.setattr(module, "lock_consent_authorization", observe_lock)
    semantic = {"category": "preference", "attribute": "favorite_color",
                "normalized_value": "green", "semantic_class": "preference"}
    content = "My favorite color is green."
    projector = module.PostgresDerivedMemoryProjector(None)

    async def project():
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await projector._project_profile_fact(
                session=session, tenant_uuid=tenant, user_uuid=owner,
                event_uuid=event_id, memory_id=str(assertion_id),
                signal=MemorySignal(text=content, signal_type="preference",
                                    confidence=0.95, metadata=semantic),
                confidence=0.95, source_type="chat_user", source_ref=None,
                metadata=semantic,
            )

    task = None
    try:
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            session.add(MemoryEvent(
                event_id=event_id, tenant_id=tenant, user_id=owner,
                source_type="chat_user", payload_hash=uuid.uuid4().hex,
                event_type="memory_persisted", confidence=0.95,
                payload={"content": content, "vault": {"consent_scope": "memory.write"}},
                consent_state="granted", valid_from=now - timedelta(minutes=1),
            ))
            await session.flush()
            session.add(MemoryAssertion(
                assertion_id=assertion_id, event_id=event_id,
                tenant_id=tenant, user_id=owner, content=content,
                consent_state="granted", valid_from=now - timedelta(minutes=1),
                valid_to=expires if case == "expired" else None,
            ))

        async with async_transaction_scope(tenant_id=str(tenant)) as blocker:
            await lock_consent_authorization(
                blocker, tenant_id=tenant, user_id=owner, scope_name="memory.write",
            )
            task = asyncio.create_task(project())
            await asyncio.wait_for(attempted.wait(), timeout=10)
            assert not acquired.is_set()
            if case == "revoked":
                blocker.add(ConsentScope(
                    tenant_id=tenant, user_id=owner,
                    scope_name="memory.write", is_granted=False,
                ))
            else:
                clock[0] = expires + timedelta(seconds=1)
        await asyncio.wait_for(task, timeout=10)
        assert acquired.is_set()
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            fact = (await session.execute(select(ProfileFact).where(
                ProfileFact.event_id == event_id,
            ))).scalar_one_or_none()
            assert fact is None
            status = (await session.execute(select(ProjectionStatus).where(
                ProjectionStatus.event_id == event_id,
                ProjectionStatus.target_store == "profile_fact",
            ))).scalar_one()
            assert status.status == "failed"
            assert status.last_error == "evidence_not_authorized_at_projection"
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(delete(MemoryEvent).where(MemoryEvent.event_id == event_id))
            await session.execute(delete(ConsentScope).where(
                ConsentScope.tenant_id == tenant, ConsentScope.user_id == owner,
            ))
