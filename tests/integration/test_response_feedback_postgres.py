"""Live PostgreSQL acceptance for the canonical response-feedback migration.

This test is dormant until a migration exists and an explicitly disposable
database is provisioned. Opt-in without a migration is a failure, not a skip.
"""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackConflict, FeedbackMutation, FeedbackTarget
from ai_karen_engine.persistence.repositories.response_feedback_repository import (
    FeedbackReceipt, FeedbackState, FeedbackUnavailable, ResponseFeedbackRepository,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Message, canonical_message_digest,
)


@pytest.mark.asyncio
async def test_feedback_schema_owner_isolation_and_deletion():
    if os.environ.get("KAREN_TEST_FEEDBACK_POSTGRES") != "1":
        pytest.skip("Explicit feedback PostgreSQL proof opt-in required")
    assert os.environ.get("KAREN_TEST_DISPOSABLE_DATABASE") == "1"
    dsn = os.environ["KAREN_TEST_FEEDBACK_DATABASE_URL"]
    parsed = urlparse(dsn)
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/karen_response_feedback_test"
    root = Path(__file__).resolve().parents[2]
    migrations = list((root / "supabase/migrations").glob("*response_feedback.sql"))
    assert len(migrations) == 1, "Exactly one canonical feedback migration required"
    conn = await asyncpg.connect(dsn)
    backend = "feedback_test_" + uuid4().hex
    tenant, owner, foreign, thread, message, run, key = (uuid4() for _ in range(7))
    digest = "a" * 64
    try:
        assert not await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public')"
        ), "Refuse nonempty database"
        # Minimal canonical source fixture. Production baseline compatibility
        # must separately be proven against the complete migration chain.
        await conn.execute("""
            CREATE TABLE public.tenants (id uuid PRIMARY KEY);
            CREATE TABLE public.auth_users (user_id uuid PRIMARY KEY);
            CREATE TABLE public.conversations (
                conversation_id uuid PRIMARY KEY, tenant_id uuid NOT NULL,
                user_id uuid NOT NULL, UNIQUE(conversation_id, tenant_id, user_id)
            );
            CREATE TABLE public.messages (
                message_id uuid PRIMARY KEY, conversation_id uuid NOT NULL
                    REFERENCES public.conversations ON DELETE CASCADE,
                role text NOT NULL, content text NOT NULL DEFAULT '',
                message_metadata jsonb NOT NULL DEFAULT '{}', UNIQUE(conversation_id, message_id)
            );
            CREATE TABLE public.runtime_chat_runs (
                execution_id uuid PRIMARY KEY, tenant_id uuid NOT NULL,
                user_id uuid NOT NULL, conversation_id uuid NOT NULL,
                assistant_message_id uuid, assistant_message_digest char(64),
                status text NOT NULL, terminal_at timestamptz,
                user_message_id uuid, request_id text
            );
        """)
        await conn.execute(migrations[0].read_text(encoding="utf-8"))
        await conn.execute("INSERT INTO tenants VALUES ($1)", tenant)
        await conn.execute("INSERT INTO auth_users VALUES ($1), ($2)", owner, foreign)
        await conn.execute("INSERT INTO conversations VALUES ($1,$2,$3)", thread, tenant, owner)
        await conn.execute("INSERT INTO messages (message_id,conversation_id,role) VALUES ($1,$2,'assistant')", message, thread)
        await conn.execute(
            "INSERT INTO runtime_chat_runs (execution_id,tenant_id,user_id,conversation_id,assistant_message_id,assistant_message_digest,status,terminal_at) VALUES ($1,$2,$3,$4,$5,$6,'completed',now())",
            run, tenant, owner, thread, message, digest,
        )
        await conn.execute(f'CREATE ROLE "{backend}" NOLOGIN')
        await conn.execute(f'GRANT USAGE ON SCHEMA public TO "{backend}"')
        await conn.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{backend}"')
        await conn.execute(
            f'GRANT INSERT, UPDATE ON public.response_feedback TO "{backend}"'
        )
        await conn.execute(
            f'GRANT INSERT ON public.response_feedback_mutation_receipts TO "{backend}"'
        )

        async def scope(principal):
            await conn.execute(f'SET LOCAL ROLE "{backend}"')
            await conn.execute("SELECT set_config('app.current_tenant_id',$1,true)", str(tenant))
            await conn.execute("SELECT set_config('app.current_user_id',$1,true)", str(principal))

        for table in ("response_feedback", "response_feedback_mutation_receipts"):
            assert await conn.fetchval(
                "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                "WHERE oid = $1::regclass", "public." + table,
            )
        async with conn.transaction():
            await scope(owner)
            await conn.execute("""
                INSERT INTO response_feedback
                    (tenant_id,user_id,conversation_id,assistant_message_id,
                     execution_id,response_digest,rating,revision)
                VALUES ($1,$2,$3,$4,$5,$6,'helpful',1)
            """, tenant, owner, thread, message, run, digest)
            await conn.execute("""
                INSERT INTO response_feedback_mutation_receipts
                    (tenant_id,user_id,conversation_id,assistant_message_id,
                     execution_id,response_digest,idempotency_key,request_digest,rating,revision)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$6,'helpful',1)
            """, tenant, owner, thread, message, run, digest, key)
        async with conn.transaction():
            await scope(foreign)
            for table in ("response_feedback", "response_feedback_mutation_receipts"):
                assert await conn.fetchval(f"SELECT count(*) FROM public.{table}") == 0
            assert await conn.execute(
                "UPDATE response_feedback SET rating=NULL,revision=2"
            ) == "UPDATE 0"
        async with conn.transaction():
            await scope(owner)
            assert await conn.execute(
                "UPDATE response_feedback SET rating=NULL,revision=2 WHERE revision=1"
            ) == "UPDATE 1"
            assert await conn.execute(
                "UPDATE response_feedback SET rating='helpful',revision=2 WHERE revision=1"
            ) == "UPDATE 0"
        # Source erasure must remove rating AND receipt, not just hide them.
        await conn.execute("DELETE FROM messages WHERE message_id=$1", message)
        for table in ("response_feedback", "response_feedback_mutation_receipts"):
            assert await conn.fetchval(f"SELECT count(*) FROM public.{table}") == 0
        # Independent sessions, real run and transcript locks, and the actual
        # persistence repository. Only the source fixture is synthetic.
        user_message, response, execution = (uuid4() for _ in range(3))
        metadata = {"request_id": "feedback-live-proof"}
        response_digest = canonical_message_digest(Message(
            id=str(response), conversation_id=str(thread), tenant_id=str(tenant),
            role="assistant", content="answer", metadata=metadata,
        ))
        await conn.execute("""
            INSERT INTO messages (message_id,conversation_id,role,content,message_metadata)
            VALUES ($1,$2,'user','question',$4::jsonb),($3,$2,'assistant','answer',$4::jsonb)
        """, user_message, thread, response, json.dumps(metadata))
        await conn.execute("""
            INSERT INTO runtime_chat_runs (
                execution_id,tenant_id,user_id,conversation_id,assistant_message_id,
                assistant_message_digest,status,terminal_at,user_message_id,request_id
            ) VALUES ($1,$2,$3,$4,$5,$6,'completed',now(),$7,$8)
        """, execution, tenant, owner, thread, response, response_digest,
            user_message, metadata["request_id"])
        # PostgreSQL row locks require UPDATE privilege in addition to SELECT.
        await conn.execute(f'GRANT UPDATE ON public.runtime_chat_runs, public.conversations, public.messages TO "{backend}"')
        engine = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://", 1))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        first = FeedbackMutation(str(thread), str(response), str(uuid4()), 0, "helpful")

        @asynccontextmanager
        async def scoped_session(principal):
            async with sessions.begin() as session:
                await session.execute(text(f'SET LOCAL ROLE "{backend}"'))
                await session.execute(text("SET LOCAL lock_timeout = '5s'"))
                await session.execute(text("SELECT set_config('app.current_tenant_id',:tenant,true)"),
                                      {"tenant": str(tenant)})
                await session.execute(text("SELECT set_config('app.current_user_id',:owner,true)"),
                                      {"owner": str(principal)})
                yield session

        async def mutate(request, principal=owner):
            async with scoped_session(principal) as session:
                return await ResponseFeedbackRepository().mutate(
                    session, tenant_id=str(tenant), user_id=str(principal), mutation=request,
                )

        target = FeedbackTarget(str(thread), str(response))

        async def read_current(principal=owner):
            async with scoped_session(principal) as session:
                return await ResponseFeedbackRepository().read_current(
                    session, tenant_id=str(tenant), user_id=str(principal), target=target,
                )

        try:
            assert await read_current() == FeedbackState(None, 0)
            assert await conn.fetchval("SELECT count(*) FROM response_feedback") == 0
            assert await conn.fetchval("SELECT count(*) FROM response_feedback_mutation_receipts") == 0
            with pytest.raises(FeedbackUnavailable):
                await read_current(foreign)
            assert await asyncio.gather(mutate(first), mutate(first)) == [
                FeedbackReceipt("helpful", 1), FeedbackReceipt("helpful", 1),
            ]
            assert await conn.fetchval("SELECT count(*) FROM response_feedback_mutation_receipts") == 1
            assert await read_current() == FeedbackState("helpful", 1)
            with pytest.raises(FeedbackUnavailable):
                await read_current(foreign)
            with pytest.raises(FeedbackConflict):
                await mutate(replace(first, rating="not_helpful"))
            with pytest.raises(FeedbackUnavailable):
                await mutate(first, foreign)
            left = replace(first, idempotency_key=str(uuid4()), expected_revision=1, rating=None)
            right = replace(left, idempotency_key=str(uuid4()), rating="not_helpful")
            outcomes = await asyncio.gather(mutate(left), mutate(right), return_exceptions=True)
            assert sum(isinstance(item, FeedbackReceipt) for item in outcomes) == 1
            assert sum(isinstance(item, FeedbackConflict) for item in outcomes) == 1
            assert await conn.fetchval("SELECT revision FROM response_feedback") == 2
            winner = next(item for item in outcomes if isinstance(item, FeedbackReceipt))
            assert await read_current() == FeedbackState(winner.rating, 2)
            # A real database permission failure after the rating update must
            # roll back the earlier update and leave no receipt.
            await conn.execute(f'REVOKE INSERT ON public.response_feedback_mutation_receipts FROM "{backend}"')
            retry = replace(first, idempotency_key=str(uuid4()), expected_revision=2, rating=None)
            from sqlalchemy.exc import DBAPIError
            with pytest.raises(DBAPIError):
                await mutate(retry)
            assert await conn.fetchval("SELECT revision FROM response_feedback") == 2
            assert await conn.fetchval("SELECT count(*) FROM response_feedback_mutation_receipts") == 2
            assert await read_current() == FeedbackState(winner.rating, 2)
            await conn.execute(f'GRANT INSERT ON public.response_feedback_mutation_receipts TO "{backend}"')
            written, observed = await asyncio.gather(mutate(retry), read_current())
            assert written == FeedbackReceipt(None, 3)
            assert observed in (FeedbackState(winner.rating, 2), FeedbackState(None, 3))
            assert await read_current() == FeedbackState(None, 3)
            # New physical connection pool and repository, same durable receipt.
            await engine.dispose()
            assert await mutate(first) == FeedbackReceipt("helpful", 1)
            assert await read_current() == FeedbackState(None, 3)
            assert await conn.fetchval("SELECT revision FROM response_feedback") == 3
            assert await conn.fetchval("SELECT count(*) FROM response_feedback_mutation_receipts") == 3
            await conn.execute("UPDATE messages SET content='tampered' WHERE message_id=$1", response)
            with pytest.raises(FeedbackUnavailable):
                await mutate(retry)
            with pytest.raises(FeedbackUnavailable):
                await read_current()
            await conn.execute("DELETE FROM messages WHERE message_id=$1", response)
            with pytest.raises(FeedbackUnavailable):
                await read_current()
            with pytest.raises(FeedbackUnavailable):
                await mutate(retry)
            assert await conn.fetchval("SELECT count(*) FROM response_feedback") == 0
            assert await conn.fetchval("SELECT count(*) FROM response_feedback_mutation_receipts") == 0
        finally:
            await engine.dispose()
    finally:
        # Only an explicitly empty disposable database may be used. Leave its
        # tables intact for runner disposal and forensic failure inspection.
        await conn.close()
