"""KUI-002D3D: live PostgreSQL active sessions through canonical pin HTTP ingress.

Uses only the explicit disposable karen_presentation_pin_test database.
The canonical AuthService executes SQLAlchemy AuthSession/AuthUser queries
against PostgreSQL. Only the mutation executor is stubbed, preventing this
auth-focused contract from making unrelated pin ledger writes.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import asyncpg
import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.api_routes.chat import runtime as ingress
from ai_karen_engine.auth import auth_middleware, auth_service as auth_facade
from ai_karen_engine.core.runtime.presentation_pin_mutation import PresentationPinMutation
from ai_karen_engine.core.security.auth_config import auth_config
from ai_karen_engine.database.models import AuthSession, AuthUser, Tenant
from ai_karen_engine.services.auth.auth_service import AuthService, _db_session_ctx
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

pytestmark = pytest.mark.asyncio

PIN = "88888888-8888-4888-8888-888888888888"
KEY = "55555555-5555-4555-8555-555555555555"
JWT_SECRET = "kui-002d3d-disposable-postgres-secret"


async def test_real_postgres_session_authority_blocks_revoked_and_drifted_http_mutations(
    monkeypatch,
) -> None:
    if (
        os.environ.get("KAREN_TEST_PIN_POSTGRES") != "1"
        or os.environ.get("KAREN_TEST_DISPOSABLE_DATABASE") != "1"
    ):
        pytest.skip("Requires explicit disposable PostgreSQL acceptance opt-in")
    dsn = os.environ.get("KAREN_TEST_PIN_DATABASE_URL", "")
    if urlparse(dsn).path != "/karen_presentation_pin_test":
        pytest.fail("Refusing to run auth proof outside disposable pin database")

    raw = await asyncpg.connect(
        dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    )
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    tables = (Tenant.__table__, AuthUser.__table__, AuthSession.__table__)
    suffix = uuid.uuid4().hex[:12]
    tenant_id, other_tenant_id, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(user_id),
            "tenant_id": str(tenant_id),
            "roles": ["admin"],
            "permissions": ["forged:admin"],
            "email": "stale@example.org",
            "iss": "ai-karen",
            "aud": "ai-karen-users",
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        JWT_SECRET,
        algorithm="HS256",
    )

    created_by_test = False
    try:
        existing = await raw.fetchval("""
            SELECT count(*) FROM information_schema.tables
            WHERE table_schema='public'
              AND table_name IN ('tenants','auth_users','auth_sessions')
        """)
        if existing:
            pytest.fail("Database must be empty; refusing to modify existing auth schema")
        async with engine.begin() as conn:
            for table in tables:
                await conn.run_sync(table.create, checkfirst=False)

        created_by_test = True
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker.begin() as session:
            session.add_all([
                Tenant(id=tenant_id, name="KUI proof " + suffix, slug="kui-" + suffix),
                Tenant(id=other_tenant_id, name="Other proof " + suffix, slug="other-" + suffix),
            ])
        async with maker.begin() as session:
            session.add(AuthUser(
                user_id=user_id,
                tenant_id=tenant_id,
                email="kui-" + suffix + "@example.invalid",
                username="kui-" + suffix,
                roles=["user"],
                is_verified=True,
                is_active=True,
                password_hash="no-login-in-this-test",
            ))
        async with maker.begin() as session:
            session.add(AuthSession(
                session_token=uuid.uuid4(),
                user_id=user_id,
                access_token=token,
                refresh_token="disposable-refresh",
                expires_in=3600,
                created_at=datetime.utcnow(),
                last_accessed=datetime.utcnow(),
                is_active=True,
            ))

        service = object.__new__(AuthService)
        service._initialized = True
        service._config = SimpleNamespace(
            jwt_secret_key=JWT_SECRET,
            jwt_algorithm="HS256",
        )
        service._user_cache = {}
        # This fixture bypasses __init__; restore the per-instance random
        # signing key normally initialized by AuthService. Issuance and
        # validation remain real.
        service._runtime_witness_key = secrets.token_bytes(32)

        @asynccontextmanager
        async def real_db_scope():
            # Preserve the canonical transaction context for in-transaction
            # revalidation; only the fallback database factory is a fixture.
            bound = _db_session_ctx.get()
            if bound is not None:
                yield bound
                return
            async with maker() as session:
                async with session.begin():
                    yield session

        service._session_scope = real_db_scope
        monkeypatch.setattr(
            auth_facade,
            "get_auth_service",
            AsyncMock(return_value=service),
        )
        monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
        middleware = object.__new__(auth_middleware.SecureAuthMiddleware)
        middleware.jwt_secret = JWT_SECRET
        middleware.jwt_algorithm = "HS256"
        middleware.redis_client = None
        monkeypatch.setattr(auth_middleware, "get_auth_middleware", lambda: middleware)
        monkeypatch.setattr(
            ingress,
            "get_runtime_settings",
            lambda: SimpleNamespace(features=SimpleNamespace(
                enable_ag_ui_bridge=True,
                enable_ag_ui_durable_runs=True,
                enable_presentation_pin_mutations=True,
            )),
        )
        receipt = SimpleNamespace(
            receipt_id=str(uuid.uuid4()),
            idempotency_key=KEY,
            request_id="committed-request",
            correlation_id="committed-correlation",
            operation="unpin",
            outcome="unpinned",
            pin_id=PIN,
            expected_revision=None,
            committed_revision=None,
        )
        execute = AsyncMock(return_value=receipt)
        monkeypatch.setattr(PresentationPinMutation, "execute", execute)
        app = FastAPI()
        app.include_router(ingress.router)
        assert not app.dependency_overrides

        async def make_request():
            async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test",
            ) as client:
                return await client.post(
                    "/chat/ag-ui/pins/mutations",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"operation": "unpin", "idempotency_key": KEY, "pin_id": PIN},
                )

        accepted = await make_request()
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["committed"] is True
        execute.assert_awaited_once()
        context = execute.await_args.kwargs["context"]
        assert context.user_id == str(user_id)
        assert context.tenant_id == str(tenant_id)
        assert context.roles == ["user"]
        assert context.permissions == []
        execute.reset_mock()

        # Standalone task guard uses an original middleware-issued principal,
        # not the stale JWT admin role and not a manufactured session witness.
        principal = await middleware._authenticate_token_principal(token, issue_witness=True)
        task_context = ChatExecutionContext(
            user_id=str(user_id), tenant_id=str(tenant_id),
            roles=list(principal.roles), permissions=list(principal.permissions),
            authenticated_user=principal, request_id="standalone-auth-proof",
        )
        assert principal.roles == ["user"]
        await task_context.revalidate_runtime_task_creation_session()
        async with maker.begin() as tx:
            await task_context.revalidate_runtime_task_creation_session(db_session=tx)
            await task_context.revalidate_runtime_task_execution_session(db_session=tx)

        # Durable role removal must override the admitted principal's cached role.
        async with maker.begin() as session:
            account = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            account.roles = ["readonly"]
        with pytest.raises(PermissionError, match="task_definition_create_permission_revoked"):
            async with maker.begin() as tx:
                await task_context.revalidate_runtime_task_creation_session(db_session=tx)
        with pytest.raises(PermissionError, match="task_definition_execute_permission_revoked"):
            async with maker.begin() as tx:
                await task_context.revalidate_runtime_task_execution_session(db_session=tx)
        async with maker.begin() as session:
            account = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            account.roles = ["user"]

        # Scheduled execution's account-only admission must serialize with
        # role removal independently of any active browser session.
        async def revoke_role():
            async with maker.begin() as session:
                row = (await session.execute(
                    select(AuthUser).where(AuthUser.user_id == user_id).with_for_update()
                )).scalar_one()
                row.roles = ["readonly"]

        async def assert_blocked(holder, pending, message):
            for _ in range(100):
                if await raw.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity a "
                    "WHERE $1 = ANY(pg_blocking_pids(a.pid)))", holder,
                ):
                    return
                assert not pending.done(), message
                await asyncio.sleep(0.05)
            pytest.fail(message)

        role_change = None
        try:
            async with maker.begin() as tx:
                account = await service.lock_user_account_in_transaction(
                    user_id=str(user_id), tenant_id=str(tenant_id), db_session=tx,
                )
                assert account is not None and account.roles == ["user"]
                assert await service.lock_user_account_in_transaction(
                    user_id=str(user_id), tenant_id=str(other_tenant_id), db_session=tx,
                ) is None
                holder = (await tx.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                role_change = asyncio.create_task(revoke_role())
                await assert_blocked(holder, role_change, "Role removal bypassed account lock")
                assert not role_change.done()
            await asyncio.wait_for(role_change, timeout=10)
        finally:
            if role_change is not None and not role_change.done():
                role_change.cancel()
                await asyncio.gather(role_change, return_exceptions=True)
        async with maker.begin() as tx:
            account = await service.lock_user_account_in_transaction(
                user_id=str(user_id), tenant_id=str(tenant_id), db_session=tx,
            )
            assert account is not None and account.roles == ["readonly"]
        async with maker.begin() as session:
            account = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            account.roles = ["user"]

        # An independently committed logout cannot slip between either guarded
        # mutation's auth check and commit. Verify PostgreSQL's lock graph.
        async def revoke():
            async with maker.begin() as session:
                row = (await session.execute(
                    select(AuthSession).where(AuthSession.user_id == user_id)
                    .with_for_update()
                )).scalar_one()
                row.is_active = False

        for guard in (
            task_context.revalidate_runtime_task_creation_session,
            task_context.revalidate_runtime_task_execution_session,
        ):
            async with maker.begin() as session:
                row = (await session.execute(
                    select(AuthSession).where(AuthSession.user_id == user_id)
                )).scalar_one()
                row.is_active = True
            logout = None
            try:
                async with maker.begin() as tx:
                    await guard(db_session=tx)
                    holder = (await tx.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    logout = asyncio.create_task(revoke())
                    await assert_blocked(
                        holder, logout, "Logout bypassed the held authorization lock",
                    )
                    await guard(db_session=tx)
                    assert not logout.done()
                await asyncio.wait_for(logout, timeout=10)
            finally:
                if logout is not None and not logout.done():
                    logout.cancel()
                    await asyncio.gather(logout, return_exceptions=True)
            with pytest.raises(PermissionError, match="runtime_attachment_session_revoked"):
                async with maker.begin() as tx:
                    await guard(db_session=tx)

        async with maker.begin() as session:
            row = (await session.execute(
                select(AuthSession).where(AuthSession.user_id == user_id)
            )).scalar_one()
            row.is_active = False
        revoked = await make_request()
        assert revoked.status_code == 401
        assert "committed" not in revoked.text
        execute.assert_not_awaited()

        async with maker.begin() as session:
            row = (await session.execute(
                select(AuthSession).where(AuthSession.user_id == user_id)
            )).scalar_one()
            row.is_active = True
            account = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            account.tenant_id = other_tenant_id
        drifted = await make_request()
        assert drifted.status_code == 401
        assert "committed" not in drifted.text
        execute.assert_not_awaited()

        # A session query outage must reject the signed token instead of
        # granting JWT-only access or emitting a receipt.
        async def failed_db_scope():
            raise OSError("private session database detail")
            yield  # pragma: no cover

        service._session_scope = asynccontextmanager(failed_db_scope)
        outage = await make_request()
        assert outage.status_code == 401
        assert "committed" not in outage.text
        execute.assert_not_awaited()
    finally:
        try:
            await engine.dispose()
            if created_by_test:
                # Only the isolated disposable DB can be modified. The
                # schema created above was checked absent before startup.
                await raw.execute("DROP TABLE IF EXISTS public.auth_sessions CASCADE")
                await raw.execute("DROP TABLE IF EXISTS public.auth_users CASCADE")
                await raw.execute("DROP TABLE IF EXISTS public.tenants CASCADE")
        finally:
            await raw.close()
