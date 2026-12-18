"""Real migration, scoped SQL and concurrent updates; disposable DB only."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.core.expression.catalog import ScopedExpression
from ai_karen_engine.core.expression.contracts import ExpressionDefinition
from ai_karen_engine.persistence.postgres import transactions
from ai_karen_engine.persistence.repositories.expression_definition_repository import (
    ExpressionDefinitionConflict, ExpressionDefinitionRepository,
)


@pytest.mark.asyncio
async def test_expression_definition_migration_rls_and_cas(monkeypatch):
    if os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") != "1":
        pytest.skip("Requires explicitly approved disposable PostgreSQL")
    dsn = os.getenv("KAREN_TEST_EXPRESSION_DATABASE_URL", "").replace(
        "postgresql+asyncpg://", "postgresql://", 1,
    )
    if not dsn:
        pytest.skip("Expression disposable database not configured")
    parsed = urlparse(dsn)
    assert parsed.scheme == "postgresql" and parsed.hostname in ("localhost", "127.0.0.1")
    assert parsed.path == "/karen_expression_test" and parsed.username == "postgres"
    admin = await asyncpg.connect(dsn)
    engine = None
    role = "expression_test_" + uuid4().hex[:16]
    password = uuid4().hex
    tenant_a, tenant_b, actor_a, actor_b, actor_c = (uuid4() for _ in range(5))
    initialized = False
    role_created = False
    migration = (Path(__file__).resolve().parents[2] /
                 "supabase/migrations/20261217010000_90_expression_definitions.sql").read_text()
    try:
        assert not await admin.fetchval("""
            SELECT count(*) FROM information_schema.tables WHERE table_schema='public'
            AND table_name IN ('tenants', 'auth_users', 'expression_definitions')
        """), "Refusing a prepopulated database"
        await admin.execute("""
            CREATE TABLE public.tenants (id uuid PRIMARY KEY);
            CREATE TABLE public.auth_users (user_id uuid PRIMARY KEY);
        """)
        initialized = True
        await admin.execute(migration)
        state = await admin.fetchrow("""
            SELECT relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE oid='public.expression_definitions'::regclass
        """)
        assert state["relrowsecurity"] and state["relforcerowsecurity"]
        for client in ("anon", "authenticated"):
            if await admin.fetchval("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=$1)", client):
                assert not await admin.fetchval(
                    "SELECT has_table_privilege($1,'public.expression_definitions','SELECT')", client,
                )
        await admin.execute("INSERT INTO public.tenants VALUES($1),($2)", tenant_a, tenant_b)
        await admin.execute("INSERT INTO public.auth_users VALUES($1),($2),($3)",
                            actor_a, actor_b, actor_c)
        await admin.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        role_created = True
        await admin.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        await admin.execute(f"GRANT SELECT,INSERT,UPDATE ON public.expression_definitions TO {role}")
        engine = create_async_engine(
            f"postgresql+asyncpg://{role}:{password}@{parsed.hostname}:"
            f"{parsed.port or 5432}/karen_expression_test"
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(transactions, "get_postgres_engine",
                            lambda: SimpleNamespace(async_session_factory=factory))

        def record(tenant, owner, version=1, scope="personal", enabled=False):
            return ScopedExpression(
                ExpressionDefinition("editorial", version, "Editorial", "Write",
                                     ("text.generate",)),
                scope, tenant, owner, enabled,
            )

        async def save(record, actor, expected):
            async with transactions.async_transaction_scope(str(record.tenant_id),
                                                           user_id=str(actor)) as session:
                return await ExpressionDefinitionRepository().put(
                    session, record=record, actor_id=actor, expected_version=expected,
                )

        async def read(tenant, actor):
            async with transactions.async_transaction_scope(str(tenant), user_id=str(actor)) as session:
                rows = await ExpressionDefinitionRepository().list_visible(
                    session, tenant_id=tenant, actor_id=actor,
                )
                # Bypass the repository predicate but not the actual restricted-role RLS.
                visible = (await session.execute(text(
                    "SELECT count(*) FROM public.expression_definitions"
                ))).scalar_one()
                assert visible == len(rows)
                return rows

        first = await save(record(tenant_a, actor_a), actor_a, 0)
        assert first.definition.version == 1
        workspace = await save(record(tenant_a, None, scope="workspace"), actor_a, 0)
        separate = await save(record(tenant_b, actor_c), actor_c, 0)
        assert set(await read(tenant_a, actor_a)) == {first, workspace}
        assert await read(tenant_a, actor_b) == (workspace,)
        assert await read(tenant_b, actor_c) == (separate,)
        async with transactions.async_transaction_scope(str(tenant_a), user_id=str(actor_b)) as session:
            denied = await session.execute(text("""
                UPDATE public.expression_definitions SET enabled = true
                WHERE scope = 'personal' AND user_id = CAST(:owner AS uuid)
                RETURNING expression_id
            """), {"owner": str(actor_a)})
            assert denied.scalar_one_or_none() is None
        async with factory() as session:
            assert (await session.execute(text(
                "SELECT count(*) FROM public.expression_definitions"
            ))).scalar_one() == 0

        async def revise():
            return await save(record(tenant_a, actor_a, 2, enabled=True), actor_a, 1)
        contenders = await asyncio.wait_for(
            asyncio.gather(revise(), revise(), return_exceptions=True), timeout=20,
        )
        assert sum(isinstance(item, ScopedExpression) for item in contenders) == 1
        assert sum(isinstance(item, ExpressionDefinitionConflict) for item in contenders) == 1
        saved = next(item for item in contenders if isinstance(item, ScopedExpression))
        assert saved.enabled and saved.definition.version == 2
        with pytest.raises(ExpressionDefinitionConflict):
            await save(record(tenant_a, actor_a, 2), actor_a, 1)
        with pytest.raises(ValueError):
            await save(record(tenant_a, actor_a, 3), actor_b, 2)
        assert set(await read(tenant_a, actor_a)) == {workspace, saved}
        await admin.execute("DELETE FROM public.auth_users WHERE user_id=$1", actor_a)
        assert await read(tenant_a, actor_b) == (workspace,)
    finally:
        if engine is not None:
            await engine.dispose()
        if initialized:
            await admin.execute("""
                DROP TABLE IF EXISTS public.expression_definitions;
                DROP TABLE IF EXISTS public.auth_users;
                DROP TABLE IF EXISTS public.tenants;
            """)
        if role_created:
            await admin.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
            await admin.execute(f"DROP ROLE {role}")
        await admin.close()
