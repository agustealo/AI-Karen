"""Live PostgreSQL acceptance for the canonical response-feedback migration.

This test is dormant until a migration exists and an explicitly disposable
database is provisioned. Opt-in without a migration is a failure, not a skip.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import pytest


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
                role text NOT NULL, UNIQUE(conversation_id, message_id)
            );
            CREATE TABLE public.runtime_chat_runs (
                execution_id uuid PRIMARY KEY, tenant_id uuid NOT NULL,
                user_id uuid NOT NULL, conversation_id uuid NOT NULL,
                assistant_message_id uuid, assistant_message_digest char(64),
                status text NOT NULL, terminal_at timestamptz
            );
        """)
        await conn.execute(migrations[0].read_text(encoding="utf-8"))
        await conn.execute("INSERT INTO tenants VALUES ($1)", tenant)
        await conn.execute("INSERT INTO auth_users VALUES ($1), ($2)", owner, foreign)
        await conn.execute("INSERT INTO conversations VALUES ($1,$2,$3)", thread, tenant, owner)
        await conn.execute("INSERT INTO messages VALUES ($1,$2,'assistant')", message, thread)
        await conn.execute(
            "INSERT INTO runtime_chat_runs VALUES ($1,$2,$3,$4,$5,$6,'completed',now())",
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
    finally:
        # Only an explicitly empty disposable database may be used. Leave its
        # tables intact for runner disposal and forensic failure inspection.
        await conn.close()
