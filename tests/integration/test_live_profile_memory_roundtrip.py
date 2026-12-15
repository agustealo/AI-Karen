"""Opt-in live PostgreSQL memory read-after-write proof.

Run against an isolated, migrated PostgreSQL test database:
    KAREN_TEST_POSTGRES_MEMORY=1 pytest tests/integration/test_live_profile_memory_roundtrip.py -q

Never enable this against production. No fake stores or monkeypatched sessions.
"""

import os
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from ai_karen_engine.core.memory.signals import MemorySignal
from ai_karen_engine.persistence.postgres import get_postgres_engine
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.platform.memory.postgres.derived_projector import PostgresDerivedMemoryProjector
from ai_karen_engine.platform.memory.postgres.ledger_models import MemoryAssertion, MemoryEvent, ProfileFact
from ai_karen_engine.platform.memory.postgres.profile_retriever import PostgresProfileRecallRetriever


pytestmark = [
    # Module-scoped loop: the shared asyncpg engine binds to the first event
    # loop; mixing function-scoped loops with module-scoped suites in one
    # pytest process reuses pooled connections across closed loops.
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_POSTGRES_MEMORY") != "1",
        reason="Requires an explicitly enabled, isolated migrated PostgreSQL test database",
    ),
]


@pytest_asyncio.fixture(autouse=True)
async def retire_postgres_connections_on_owner_loop():
    """Retire the shared test pool before pytest closes its owning event loop."""
    try:
        yield
    finally:
        await get_postgres_engine().async_engine.dispose()


async def test_live_profile_name_roundtrip_scope_and_consent():
    tenant_id, other_tenant = uuid.uuid4(), uuid.uuid4()
    user_id, other_user = uuid.uuid4(), uuid.uuid4()
    event_id = uuid.uuid4()
    assertion_id = uuid.uuid4()
    value = "RoundtripTestName"
    signal = MemorySignal(
        text=f"My name is {value}",
        signal_type="identity_fact",
        confidence=0.98,
        scope="user",
        metadata={
            "category": "identity",
            "attribute": "preferred_name",
            "normalized_value": value,
        },
    )
    retriever = PostgresProfileRecallRetriever()

    def query(tenant, user):
        return SimpleNamespace(
            text="What's my name?",
            tenant_id=str(tenant),
            user_id=str(user),
            top_k=1,
            conversation_id=str(uuid.uuid4()),
            session_id=str(uuid.uuid4()),
        )

    try:
        # Insert an independently consented event through the real transaction
        # boundary. Profile projection requires this committed event provenance.
        async with async_transaction_scope(tenant_id=str(tenant_id)) as session:
            session.add(
                MemoryEvent(
                    event_id=event_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    source_type="integration_test",
                    payload_hash=uuid.uuid4().hex,
                    event_type="assertion",
                    payload={"text": signal.text},
                    consent_state="granted",
                )
            )
            await session.flush()
            # BEL-09: the projector's mutation boundary revalidates the
            # actual committed (assertion, event) pair, so the caller must
            # supply the real canonical assertion identity.
            session.add(
                MemoryAssertion(
                    assertion_id=assertion_id,
                    event_id=event_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    content=signal.text,
                    confidence=0.98,
                    consent_state="granted",
                )
            )

        projector = PostgresDerivedMemoryProjector(projection_manager=None)
        async with async_transaction_scope(tenant_id=str(tenant_id)) as session:
            await projector._project_profile_fact(
                session=session,
                tenant_uuid=tenant_id,
                user_uuid=user_id,
                event_uuid=event_id,
                memory_id=str(assertion_id),
                signal=signal,
                confidence=0.98,
                source_type="integration_test",
                source_ref=None,
                metadata=dict(signal.metadata),
            )

        # Separate transactions and conversation/session IDs: real read-after-write.
        found = await retriever.recall(query(tenant_id, user_id))
        assert len(found) == 1
        assert found[0].content == f"preferred_name: {value}"

        assert await retriever.recall(query(tenant_id, other_user)) == []
        assert await retriever.recall(query(other_tenant, user_id)) == []

        async with async_transaction_scope(tenant_id=str(tenant_id)) as session:
            event = (
                await session.execute(select(MemoryEvent).where(MemoryEvent.event_id == event_id))
            ).scalar_one()
            event.consent_state = "revoked"

        assert await retriever.recall(query(tenant_id, user_id)) == []
    finally:
        # Only delete rows created by this test. Do not touch user-owned records.
        async with async_transaction_scope(tenant_id=str(tenant_id)) as session:
            await session.execute(delete(ProfileFact).where(ProfileFact.event_id == event_id))
            await session.execute(delete(MemoryAssertion).where(MemoryAssertion.assertion_id == assertion_id))
            await session.execute(delete(MemoryEvent).where(MemoryEvent.event_id == event_id))

async def test_live_memory_infrastructure_readiness_and_connection_failure():
    """Real backing infrastructure only, without memory writes or test identities."""
    from redis.asyncio import Redis
    from ai_karen_engine.core.memory.memory_runtime_manager import MemoryRuntimeManager
    from ai_karen_engine.platform.memory.redis.redis_connection_manager import RedisConnectionManager
    from ai_karen_engine.platform.memory.redis.stm_adapter import RedisSTMAdapter

    # This file runs only with the existing explicit isolated PG proof opt-in.
    # Redis is the isolated service from that same workflow.
    assert os.environ.get("REDIS_URL"), "isolated Redis endpoint required"
    redis = RedisConnectionManager(redis_url=os.environ["REDIS_URL"])
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    redis._client = client
    manager = MemoryRuntimeManager(stm=RedisSTMAdapter(redis_manager=redis))
    try:
        result = await manager.operational_readiness()
        assert result["ready"] is True, result
        assert result["checks"] == {
            "components": True, "ledger_schema": True, "stm_connection": True,
        }
        assert result["scope"] == "memory_infrastructure_only"
        assert "durable_formation" in result["unverified_operations"]
        # Retire the test connection; no global service state is changed.
        await client.aclose()
        redis._client = None
        failed = await manager.operational_readiness()
        assert failed["ready"] is False
        assert failed["reason"] == "memory_stm_connection_unavailable"
        replacement = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
        redis._client = replacement
        try:
            recovered = await manager.operational_readiness()
            assert recovered["ready"] is True, recovered
        finally:
            await replacement.aclose()
            redis._client = None
    finally:
        await client.aclose()
        redis._client = None




@pytest.mark.parametrize("connected", [False, True], ids=["unavailable", "connected"])
async def test_live_formation_reports_actual_stm_projection_outcome(connected):
    """Real governed PostgreSQL formation; distinguish Redis publication from fallback."""
    from redis.asyncio import Redis
    from ai_karen_engine.core.memory.formation.service import MemoryFormationService
    from ai_karen_engine.core.memory.projections import HotStateWorker, ProjectionManager
    from ai_karen_engine.core.memory.stm import STMScope, STMSlot
    from ai_karen_engine.platform.memory.postgres.ledger_models import (
        MemoryAssertion, MemoryEpisode, ProjectionStatus,
    )
    from ai_karen_engine.platform.memory.postgres.vault import PostgresNeuroVault
    from ai_karen_engine.platform.memory.redis.redis_connection_manager import RedisConnectionManager
    from ai_karen_engine.platform.memory.redis.stm_adapter import RedisSTMAdapter

    tenant, user = uuid.uuid4(), uuid.uuid4()
    session_id, conversation_id = str(uuid.uuid4()), str(uuid.uuid4())
    scope = STMScope(str(tenant), str(user), session_id)
    name = "AureliaMemoryProof"
    url = os.environ["REDIS_URL"]
    redis = RedisConnectionManager(redis_url=url)
    observer = RedisConnectionManager(redis_url=url)
    client = Redis.from_url(url, decode_responses=True)
    observer_client = Redis.from_url(url, decode_responses=True)
    observer._client = observer_client
    redis._client = client if connected else None
    stm = RedisSTMAdapter(redis_manager=redis)
    independent_stm = RedisSTMAdapter(redis_manager=observer)
    projection = ProjectionManager({"stm": HotStateWorker(stm)})
    formation = MemoryFormationService(
        vault_factory=lambda _tenant: PostgresNeuroVault(
            session_factory=lambda: async_transaction_scope(tenant_id=str(tenant)),
        ),
        derived_projector=PostgresDerivedMemoryProjector(projection),
    )

    try:
        assert await client.ping() is True
        assert await observer_client.ping() is True
        result = await formation.process_interaction(
            text=f"My name is {name}.",
            tenant_id=str(tenant), user_id=str(user),
            source_type="chat_user", source_ref=conversation_id,
            session_id=session_id, conversation_id=conversation_id,
            actor_id=str(user), request_id=str(uuid.uuid4()),
            correlation_id=str(uuid.uuid4()),
            policy_context={
                "memory_write_authorized": True,
                "allowed_capabilities": ["memory.write"],
                "authorized_tenant_id": str(tenant),
                "authorized_user_id": str(user),
                "authorized_session_id": session_id,
            },
        )
        assert result["persisted"] > 0, result
        assert result["persistence_failures"] == 0, result
        assert result["projection_failures"] == (0 if connected else result["persisted"]), result
        if not connected:
            assert result["status"] == "degraded"
        assert all(receipt["projection_results"] == {"stm": connected}
                   for receipt in result["receipts"])
        event_ids = {uuid.UUID(receipt["event_id"]) for receipt in result["receipts"]}
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            rows = (await session.execute(select(ProjectionStatus).where(
                ProjectionStatus.event_id.in_(event_ids),
                ProjectionStatus.target_store == "stm",
            ))).scalars().all()
            assert {row.event_id for row in rows} == event_ids
            assert all(row.status == ("completed" if connected else "failed") for row in rows)
            assert all(row.last_error == (None if connected else "projection_returned_false")
                       for row in rows)

        # Independently connected observer, not the writer's local cache.
        observed = await independent_stm.get_slot(scope=scope, slot=STMSlot.RECENT_CONTEXT)
        if connected:
            assert observed is not None
            assert uuid.UUID(observed["latest"]["event_id"]) in event_ids
        else:
            assert observed is None
            assert await stm.get_slot(scope=scope, slot=STMSlot.RECENT_CONTEXT) is None

        # Durable SQL recall survives a failed shared STM projection.
        retriever = PostgresProfileRecallRetriever()
        query = SimpleNamespace(
            text="What's my name?", tenant_id=str(tenant), user_id=str(user),
            top_k=5, session_id=str(uuid.uuid4()), conversation_id=str(uuid.uuid4()),
        )
        assert any(item.content == f"preferred_name: {name}"
                   for item in await retriever.recall(query))
        query.user_id = str(uuid.uuid4())
        assert await retriever.recall(query) == []
        query.user_id = str(user)
        query.tenant_id = str(uuid.uuid4())
        assert await retriever.recall(query) == []
    finally:
        try:
            await independent_stm.delete_slot(scope=scope, slot=STMSlot.RECENT_CONTEXT)
        finally:
            await client.aclose()
            await observer_client.aclose()
            redis._client = observer._client = None
            async with async_transaction_scope(tenant_id=str(tenant)) as session:
                event_ids = select(MemoryEvent.event_id).where(
                    MemoryEvent.tenant_id == tenant, MemoryEvent.user_id == user,
                )
                for model in (ProfileFact, MemoryEpisode, ProjectionStatus, MemoryAssertion):
                    await session.execute(delete(model).where(model.event_id.in_(event_ids)))
                await session.execute(delete(MemoryEvent).where(
                    MemoryEvent.tenant_id == tenant, MemoryEvent.user_id == user,
                ))
