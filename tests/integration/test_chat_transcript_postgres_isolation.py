from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    ConversationTextSearchQuery, Message,
)
from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
    PostgresConversationRepository,
)


pytestmark = pytest.mark.asyncio


def _context(
    *,
    tenant_id: str,
    user_id: str,
    session_id: str,
    request_id: str,
    conversation_id: str | None = None,
) -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id=tenant_id,
        user_id=user_id,
        session_id=session_id,
        conversation_id=conversation_id,
        request_id=request_id,
        correlation_id=f"correlation-{request_id}",
    )


async def test_real_postgres_rejects_cross_tenant_transcript_read_append_and_replay() -> None:
    """Burn the canonical repository against real PostgreSQL tenant boundaries."""

    database_url = os.environ["CHAT_TEST_DATABASE_URL"]
    engine = create_async_engine(database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as connection:
        await connection.execute(text("DROP TABLE IF EXISTS messages CASCADE"))
        await connection.execute(text("DROP TABLE IF EXISTS conversations CASCADE"))
        await connection.execute(
            text(
                """
                CREATE TABLE conversations (
                    conversation_id UUID PRIMARY KEY,
                    user_id UUID NOT NULL,
                    title TEXT,
                    conversation_metadata JSONB DEFAULT '{}'::jsonb,
                    is_active BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMP DEFAULT now(),
                    updated_at TIMESTAMP DEFAULT now(),
                    session_id TEXT,
                    ui_context JSONB DEFAULT '{}'::jsonb,
                    ai_insights JSONB DEFAULT '{}'::jsonb,
                    user_settings JSONB DEFAULT '{}'::jsonb,
                    summary TEXT,
                    tags TEXT[],
                    last_ai_response_id TEXT,
                    tenant_id UUID NOT NULL
                )
                """
            )
        )
        await connection.execute(
            text(
                """
                CREATE TABLE messages (
                    message_id UUID PRIMARY KEY,
                    conversation_id UUID NOT NULL
                        REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    message_metadata JSONB DEFAULT '{}'::jsonb,
                    function_call JSONB,
                    function_response JSONB,
                    created_at TIMESTAMP DEFAULT now()
                )
                """
            )
        )

    repository = PostgresConversationRepository(session_factory=session_factory)
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())

    owner_context = _context(
        tenant_id=tenant_a,
        user_id=user_a,
        session_id="shared-session",
        request_id=str(uuid.uuid4()),
    )
    owner_gateway = ConversationRuntimeGateway(repository=repository)
    persisted = await owner_gateway.persist_completed_turn(
        owner_context,
        user_text="Tenant A durable context.",
        assistant_text="Tenant A durable response.",
        response_metadata={
            "actual_provider": "ollama",
            "actual_model": "local-model",
            "response_source": "grounded_observation_model",
            "structured_content": {"presentation": {"type": "weather", "temperature": 20}},
        },
    )

    assert persisted.status == "persisted"
    assert persisted.persisted_messages == 2

    # B2C2: real committed transaction readback, not a fabricated application
    # receipt. The verification path must see both exact rows under tenant
    # and owner scope, and reject all altered caller-provided evidence.
    readback_scope = {
        "conversation_id": persisted.conversation_id,
        "tenant_id": tenant_a,
        "user_id": user_a,
        "request_id": owner_context.request_id,
        "correlation_id": owner_context.correlation_id,
        "session_id": owner_context.session_id,
        "user_message_id": persisted.user_message_id,
        "assistant_message_id": persisted.assistant_message_id,
        "user_text": "Tenant A durable context.",
        "assistant_text": "Tenant A durable response.",
    }
    committed_readback = await repository.read_committed_turn(**readback_scope)
    assert committed_readback.success and committed_readback.data is True
    for field, foreign in (
        ("tenant_id", tenant_b),
        ("user_id", user_b),
        ("request_id", "incorrect-request"),
        ("correlation_id", "incorrect-correlation"),
        ("session_id", "incorrect-session"),
        ("assistant_text", "uncommitted content"),
        ("assistant_message_id", str(uuid.uuid4())),
    ):
        rejected_readback = await repository.read_committed_turn(
            **{**readback_scope, field: foreign},
        )
        assert rejected_readback.success and rejected_readback.data is False, field

    attacked_conversation_id = persisted.conversation_id

    attacker_context = _context(
        tenant_id=tenant_b,
        user_id=user_b,
        session_id="shared-session",
        request_id=str(uuid.uuid4()),
        conversation_id=attacked_conversation_id,
    )
    attacker_gateway = ConversationRuntimeGateway(repository=repository)

    history = await attacker_gateway.load_history(attacker_context, limit=20)
    assert history.status == "not_found"
    assert history.messages == ()

    with pytest.raises(RuntimeError, match="conversation_not_found"):
        await attacker_gateway.append_message(
            attacker_context,
            role="user",
            content="Cross-tenant append must fail.",
        )

    replay = await repository.add_message(
        Message(
            id=persisted.user_message_id or str(uuid.uuid4()),
            conversation_id=attacked_conversation_id,
            tenant_id=tenant_b,
            role="user",
            content="Tenant A durable context.",
            metadata={"request_id": attacker_context.request_id},
        )
    )
    assert replay.success is False
    assert replay.error == "conversation_not_found_or_tenant_mismatch"

    tenant_b_rows = await repository.get_messages(
        attacked_conversation_id,
        tenant_b,
        limit=20,
    )
    assert tenant_b_rows.success is True
    assert tenant_b_rows.data == []

    tenant_a_rows = await repository.get_messages(
        attacked_conversation_id,
        tenant_a,
        limit=20,
    )
    assert tenant_a_rows.success is True
    assert [message.content for message in tenant_a_rows.data or []] == [
        "Tenant A durable context.",
        "Tenant A durable response.",
    ]

    # Read through a fresh gateway instance using durable PostgreSQL state.
    restored = await ConversationRuntimeGateway(
        repository=PostgresConversationRepository(session_factory=session_factory)
    ).load_history(
        _context(
            tenant_id=tenant_a, user_id=user_a, session_id="shared-session",
            request_id=str(uuid.uuid4()), conversation_id=attacked_conversation_id,
        ),
        limit=20,
    )
    assert restored.status == "loaded"
    saved_assistant = next(row for row in restored.messages if row.role == "assistant")
    assert saved_assistant.metadata["actual_provider"] == "ollama"
    assert saved_assistant.metadata["actual_model"] == "local-model"
    assert saved_assistant.metadata["response_source"] == "grounded_observation_model"
    assert saved_assistant.metadata["structured_content"]["presentation"]["temperature"] == 20

    conflict = await owner_gateway.persist_completed_turn(
        owner_context,
        user_text="Tenant A durable context.",
        assistant_text="Conflicting assistant response.",
    )
    assert conflict.status == "failed"
    after_conflict = await repository.get_messages(attacked_conversation_id, tenant_a, limit=20)
    assert after_conflict.success
    assert len(after_conflict.data or []) == 2
    assert next(row for row in after_conflict.data if row.role == "assistant").content == (
        "Tenant A durable response."
    )

    # Equal text with a changed model receipt is not an identical replay.
    # The stored provider and presentation must remain the original evidence.
    receipt_conflict = await owner_gateway.persist_completed_turn(
        owner_context,
        user_text="Tenant A durable context.",
        assistant_text="Tenant A durable response.",
        response_metadata={
            "actual_provider": "external",
            "actual_model": "substituted-model",
            "response_source": "grounded_observation_model",
            "structured_content": {"presentation": {"type": "weather", "temperature": 99}},
        },
    )
    assert receipt_conflict.status == "failed"
    assert receipt_conflict.reason == "message_idempotency_conflict"
    preserved = await repository.get_messages(attacked_conversation_id, tenant_a, limit=20)
    assert preserved.success
    assert len(preserved.data or []) == 2
    unchanged = next(row for row in preserved.data if row.role == "assistant")
    assert unchanged.metadata["actual_model"] == "local-model"
    assert unchanged.metadata["structured_content"]["presentation"]["temperature"] == 20

    # Ownership may be revoked after an earlier successful turn. The
    # transaction must check the current database owner, not cached ingress.
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE conversations SET user_id = :new_owner WHERE conversation_id = :id"),
            {"new_owner": user_b, "id": attacked_conversation_id},
        )
    revoked = await owner_gateway.persist_completed_turn(
        _context(
            tenant_id=tenant_a, user_id=user_a, session_id="shared-session",
            request_id=str(uuid.uuid4()), conversation_id=attacked_conversation_id,
        ),
        user_text="Should be denied after owner change.",
        assistant_text="This response must not be persisted.",
    )
    assert revoked.status == "rejected"
    revoked_rows = await repository.get_messages(attacked_conversation_id, tenant_a, limit=20)
    assert revoked_rows.success and len(revoked_rows.data or []) == 2
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE conversations SET user_id = :old_owner WHERE conversation_id = :id"),
            {"old_owner": user_a, "id": attacked_conversation_id},
        )

    # Force an assistant insert to fail inside the pair transaction.
    # The user half must not survive that failure.
    async with engine.begin() as connection:
        await connection.execute(text("""
            CREATE FUNCTION reject_atomic_assistant() RETURNS trigger AS '
            BEGIN
                IF NEW.role = ''assistant'' AND NEW.content = ''INJECTED_FAILURE'' THEN
                    RAISE EXCEPTION ''injected_assistant_failure'';
                END IF;
                RETURN NEW;
            END;
            ' LANGUAGE plpgsql
        """))
        await connection.execute(text("""
            CREATE TRIGGER reject_atomic_assistant_trigger
            BEFORE INSERT ON messages
            FOR EACH ROW EXECUTE FUNCTION reject_atomic_assistant()
        """))

    rollback_context = _context(
        tenant_id=tenant_a, user_id=user_a,
        session_id="rollback-session", request_id=str(uuid.uuid4()),
    )
    rollback_result = await owner_gateway.persist_completed_turn(
        rollback_context, user_text="atomic rollback input",
        assistant_text="INJECTED_FAILURE",
    )
    assert rollback_result.status == "failed"
    rollback_rows = await repository.get_messages(
        rollback_result.conversation_id, tenant_a, limit=20,
    )
    assert rollback_rows.success
    assert rollback_rows.data == []

    # A legacy one-message partial write must not be silently repaired by
    # a completed-turn replay. It needs explicit migration/reconciliation.
    orphan_context = _context(
        tenant_id=tenant_a, user_id=user_a,
        session_id="orphan-session", request_id=str(uuid.uuid4()),
    )
    orphan_conversation_id = await owner_gateway.ensure_conversation(
        orphan_context, first_user_message="orphan question",
    )
    orphan_user_id = ConversationRuntimeGateway._message_id(
        context=orphan_context,
        conversation_id=orphan_conversation_id,
        role="user",
    )
    orphan_write = await repository.add_message(
        Message(
            id=orphan_user_id,
            conversation_id=orphan_conversation_id,
            tenant_id=tenant_a,
            role="user",
            content="orphan question",
            metadata={
                "request_id": orphan_context.request_id,
                "correlation_id": orphan_context.correlation_id,
                "session_id": orphan_context.session_id,
                "conversation_id": orphan_conversation_id,
                "source": "chat_runtime",
                "authorized_user_id": orphan_context.user_id,
                "transcript_actor": "user",
            },
        )
    )
    assert orphan_write.success
    refused = await owner_gateway.persist_completed_turn(
        orphan_context, user_text="orphan question",
        assistant_text="must not complete legacy partial write",
    )
    assert refused.status == "failed"
    assert refused.reason == "incomplete_turn_replay"
    assert refused.persisted_messages == 0
    orphan_rows = await repository.get_messages(
        orphan_conversation_id, tenant_a, limit=20,
    )
    assert orphan_rows.success
    assert len(orphan_rows.data or []) == 1
    assert orphan_rows.data[0].role == "user"

    # Repeated identical calls must resolve under the same conversation row
    # lock without creating duplicate user/assistant pairs.
    concurrent_context = _context(
        tenant_id=tenant_a, user_id=user_a,
        session_id="concurrent-session", request_id=str(uuid.uuid4()),
    )
    concurrent = await asyncio.gather(*[
        owner_gateway.persist_completed_turn(
            concurrent_context, user_text="concurrent question",
            assistant_text="concurrent answer",
        )
        for _ in range(4)
    ])
    assert sorted(result.status for result in concurrent) == [
        "already_persisted", "already_persisted",
        "already_persisted", "persisted",
    ]
    concurrent_rows = await repository.get_messages(
        concurrent[0].conversation_id, tenant_a, limit=20,
    )
    assert concurrent_rows.success
    assert len(concurrent_rows.data or []) == 2

    async with engine.begin() as connection:
        await connection.execute(text("DROP TRIGGER reject_atomic_assistant_trigger ON messages"))
        await connection.execute(text("DROP FUNCTION reject_atomic_assistant()"))

    # KSR-01A: actual SQL, including a match outside the recent message window.
    old_id, title_id, foreign_id, private_id, inactive_id, system_id = [
        str(uuid.uuid4()) for _ in range(6)
    ]
    literal = "Wa a gwaan? 100%_"
    async with engine.begin() as connection:
        for cid, uid, tid, title, metadata, active in (
            (old_id, user_a, tenant_a, "Older thread", '{}', True),
            (title_id, user_a, tenant_a, literal, '{}', True),
            (foreign_id, user_b, tenant_a, literal, '{}', True),
            (private_id, user_a, tenant_a, literal, '{"persona_scope_id":"private"}', True),
            (inactive_id, user_a, tenant_a, literal, '{}', False),
            (system_id, user_a, tenant_a, "Internal message", '{}', True),
        ):
            await connection.execute(text("""
                INSERT INTO conversations
                    (conversation_id, user_id, tenant_id, title, conversation_metadata, is_active,
                     created_at, updated_at)
                VALUES (:cid, :uid, :tid, :title, CAST(:metadata AS jsonb), :active,
                        TIMESTAMP '2020-01-01', TIMESTAMP '2020-01-01')
            """), {"cid": cid, "uid": uid, "tid": tid, "title": title,
                   "metadata": metadata, "active": active})
        old_message_id = str(uuid.uuid4())
        await connection.execute(text("""
            INSERT INTO messages (message_id, conversation_id, role, content, created_at)
            VALUES (:mid, :cid, 'user', :body, TIMESTAMP '2020-01-01')
        """), {"mid": old_message_id, "cid": old_id, "body": "x" * 300 + literal + " suffix"})
        for _ in range(120):
            await connection.execute(text("""
                INSERT INTO messages (message_id, conversation_id, role, content, created_at)
                VALUES (:mid, :cid, 'assistant', 'unrelated', TIMESTAMP '2021-01-01')
            """), {"mid": str(uuid.uuid4()), "cid": old_id})
        await connection.execute(text("""
            INSERT INTO messages (message_id, conversation_id, role, content)
            VALUES (:mid, :cid, 'system', :body)
        """), {"mid": str(uuid.uuid4()), "cid": system_id, "body": literal})
    query = ConversationTextSearchQuery(tenant_id=tenant_a, user_id=user_a, text=literal, limit=1)
    first = await repository.search_owned_text(query)
    assert first.success and first.data.has_more
    hit = first.data.hits[0]
    second = await repository.search_owned_text(ConversationTextSearchQuery(
        tenant_id=tenant_a, user_id=user_a, text=literal, limit=1,
        before_updated_at=hit.updated_at, before_conversation_id=hit.conversation_id,
    ))
    assert second.success and not second.data.has_more
    hits = {row.conversation_id: row for row in (*first.data.hits, *second.data.hits)}
    assert set(hits) == {old_id, title_id}
    assert hits[old_id].message_id == old_message_id
    assert hits[old_id].match_kind == "message" and literal in hits[old_id].excerpt
    assert len(hits[old_id].excerpt) <= 240
    assert hits[title_id].match_kind == "title" and hits[title_id].message_id is None
    denied = await repository.search_owned_text(ConversationTextSearchQuery(
        tenant_id=tenant_b, user_id=user_a, text=literal,
    ))
    assert denied.success and not denied.data.hits
    # Exercise the actual canonical tenant policy statements against a
    # restricted role. Owner isolation remains an explicit SQL predicate.
    policy_source = (
        Path(__file__).resolve().parents[2] / "supabase/migrations"
        / "20260827050000_05_schema_security_finalization.sql"
    ).read_text(encoding="utf-8")
    policy_sql = policy_source.split("-- conversations\n", 1)[1].split("-- files\n", 1)[0]
    role = "conversation_search_" + uuid.uuid4().hex
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE conversations ENABLE ROW LEVEL SECURITY"))
        await connection.execute(text("ALTER TABLE messages ENABLE ROW LEVEL SECURITY"))
        raw = await connection.get_raw_connection()
        await raw.driver_connection.execute(policy_sql)
        await connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS'))
        await connection.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
        await connection.execute(text(f'GRANT SELECT ON conversations, messages TO "{role}"'))

    @asynccontextmanager
    async def restricted_factory():
        async with session_factory() as session:
            await session.execute(text(f'SET LOCAL ROLE "{role}"'))
            yield session

    try:
        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )
        async with restricted_factory() as session:
            evidence = (await session.execute(text(
                "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            ))).one()
            assert tuple(evidence) == (role, False, False)
            await apply_authenticated_transaction_context(
                session, tenant_id=tenant_b, user_id=user_a,
            )
            assert (await session.execute(text(
                "SELECT count(*) FROM messages WHERE message_id = :mid"
            ), {"mid": old_message_id})).scalar_one() == 0
        restricted_repository = PostgresConversationRepository(restricted_factory)
        restricted_gateway = ConversationRuntimeGateway(repository=restricted_repository)
        owned = await restricted_gateway.search_owned_text(owner_context, text=literal, limit=10)
        assert {row.conversation_id for row in owned.hits} == {old_id, title_id}
        assert not owned.has_more
        cross = await restricted_gateway.search_owned_text(
            _context(tenant_id=tenant_b, user_id=user_a, session_id="scope", request_id="scope"),
            text=literal,
        )
        assert cross.hits == ()
        other = await restricted_gateway.search_owned_text(
            _context(tenant_id=tenant_a, user_id=user_b, session_id="scope", request_id="scope"),
            text=literal,
        )
        assert {row.conversation_id for row in other.hits} == {foreign_id}
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP OWNED BY "{role}"'))
            await connection.execute(text(f'DROP ROLE "{role}"'))

    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM conversations WHERE conversation_id = :cid"), {"cid": old_id})
    after_delete = await repository.search_owned_text(query)
    assert after_delete.success and [row.conversation_id for row in after_delete.data.hits] == [title_id]
    assert not after_delete.data.has_more

    async with engine.begin() as connection:
        await connection.execute(text("DROP TABLE IF EXISTS messages CASCADE"))
        await connection.execute(text("DROP TABLE IF EXISTS conversations CASCADE"))
    await engine.dispose()
