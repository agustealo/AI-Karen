"""Run only against a separately migrated disposable local PostgreSQL database."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import jwt

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.auth import auth_service as auth_facade
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.database.models import AuthSession, AuthUser, Tenant
from ai_karen_engine.services.account_model_preferences import (
    AccountPreferenceConflict,
    AccountPreferenceScopeError,
)
from ai_karen_engine.services.auth.auth_service import AuthService, _db_session_ctx
from ai_karen_engine.services.auth.config import AuthConfig, Environment


@pytest.mark.asyncio
async def test_account_model_selection_cas_and_generic_writes_serialize(monkeypatch):
    dsn = os.getenv("KAREN_TEST_ACCOUNT_PREFERENCES_DATABASE_URL")
    if not dsn:
        pytest.skip("requires migrated disposable account-preferences PostgreSQL")
    url = make_url(dsn)
    assert os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") == "1"
    assert url.database == "karen_account_preferences_test"
    assert url.host in {"localhost", "127.0.0.1"}
    engine = create_async_engine(url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tenant_id, user_id, session_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    config = AuthConfig(
        environment=Environment.LOCAL,
        jwt_secret_key="account-preferences-test-secret-32-bytes",
        bcrypt_rounds=10,
    )
    seed = AuthService(config)
    seed._initialized = True
    access = jwt.encode(
        {"sub": str(user_id), "tenant_id": str(tenant_id), "aud": "ai-karen-users",
         "iss": "ai-karen", "exp": datetime.now(timezone.utc) + timedelta(minutes=30)},
        config.jwt_secret_key, algorithm=config.jwt_algorithm,
    )

    async def get_issuer():
        return seed

    monkeypatch.setattr(auth_facade, "get_auth_service", get_issuer)

    async def issue_context():
        async with factory.begin() as session:
            token = _db_session_ctx.set(session)
            try:
                account, witness = await seed.validate_session_with_witness(access)
            finally:
                _db_session_ctx.reset(token)
        assert account is not None and witness is not None
        principal = UserData(
            user_id=str(user_id), tenant_id=str(tenant_id), roles=["user"],
        )
        assert seed.bind_issued_session_principal(witness, principal)
        principal._runtime_session_witness = (principal, witness)
        return ChatExecutionContext(
            user_id=str(user_id), tenant_id=str(tenant_id),
            request_id=str(uuid.uuid4()), authenticated_user=principal,
        )

    async def write(patch, revision=None, tenant=None, context=None):
        if revision is not None and context is None:
            context = await issue_context()
        async with factory.begin() as session:
            token = _db_session_ctx.set(session)
            try:
                return await seed.update_user_preferences(
                    str(user_id), patch,
                    expected_model_selection_revision=revision,
                    expected_tenant_id=tenant,
                    account_preference_context=context,
                )
            finally:
                _db_session_ctx.reset(token)

    try:
        async with factory.begin() as session:
            session.add(Tenant(
                id=tenant_id, name="Preference concurrency test",
                slug=f"pref-{tenant_id.hex}", subscription_tier="basic",
                settings={}, is_active=True,
            ))
            await session.flush()
            session.add(AuthUser(
                user_id=user_id, tenant_id=tenant_id,
                email=f"{user_id.hex}@example.test", username=user_id.hex,
                full_name="Preference concurrency test",
                password_hash=seed._hash_password("Original1!"),
                roles=["user"], preferences={"theme": "dark"},
                is_verified=True, is_active=True,
            ))
            await session.flush()
            session.add(AuthSession(
                session_token=session_id, user_id=user_id,
                access_token=access, refresh_token=str(uuid.uuid4()),
                expires_in=3600, is_active=True,
            ))

        first = {"model_selection": {"provider": "local", "model": "a"}}
        second = {"model_selection": {"provider": "local", "model": "b"}}
        results = await asyncio.wait_for(asyncio.gather(
            write(first, 0, str(tenant_id)),
            write(second, 0, str(tenant_id)),
            write({"notifications": {"enabled": False}}),
            write({"behavior": {"memoryDepth": "long"}}),
            return_exceptions=True,
        ), timeout=20)
        assert sum(isinstance(result, AccountPreferenceConflict) for result in results[:2]) == 1
        assert sum(not isinstance(result, BaseException) for result in results[:2]) == 1
        assert all(not isinstance(result, BaseException) for result in results[2:])
        with pytest.raises(AccountPreferenceScopeError):
            await write(first, 1, str(uuid.uuid4()))
        with pytest.raises(ValueError):
            await write({"model_selection_revision": 0})

        async with factory() as session:
            row = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            assert row.preferences["model_selection"] in [
                first["model_selection"], second["model_selection"],
            ]
            assert row.preferences["model_selection_revision"] == 1
            assert row.preferences["theme"] == "dark"
            assert row.preferences["notifications"] == {"enabled": False}
            assert row.preferences["behavior"] == {"memoryDepth": "long"}

        await write({"model_selection": {"provider": None, "model": None}}, 1, str(tenant_id))
        with pytest.raises(AccountPreferenceConflict):
            await write(first, 0, str(tenant_id))

        # A signed original principal issued before revocation cannot write
        # after the revocation transaction commits.
        revoked_context = await issue_context()
        async with factory.begin() as session:
            await session.execute(update(AuthSession).where(
                AuthSession.session_token == session_id
            ).values(is_active=False))
        with pytest.raises(AccountPreferenceScopeError):
            await write(first, 2, str(tenant_id), revoked_context)
        async with factory() as session:
            row = (await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_id)
            )).scalar_one()
            assert row.preferences["model_selection_revision"] == 2
            assert row.preferences["model_selection"] == {"provider": None, "model": None}
    finally:
        async with factory.begin() as session:
            await session.execute(delete(AuthSession).where(AuthSession.session_token == session_id))
            await session.execute(delete(AuthUser).where(AuthUser.user_id == user_id))
            await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
        await engine.dispose()
