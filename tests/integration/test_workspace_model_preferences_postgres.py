"""Real row-lock/CAS/session proof, requires a separately migrated disposable PostgreSQL."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import delete, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.auth import auth_service as auth_facade
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.database.models import AuthSession, AuthUser, Tenant
from ai_karen_engine.database.tenant_manager import (
    TenantManager, load_tenant_workspace_model_settings, save_tenant_workspace_model_settings,
)
from ai_karen_engine.persistence.postgres import transactions
from ai_karen_engine.services.auth.auth_service import AuthService, _db_session_ctx
from ai_karen_engine.services.auth.config import AuthConfig, Environment
from ai_karen_engine.services.workspace_model_preferences import (
    WORKSPACE_MODEL_SETTINGS_KEY, WorkspacePreferenceConflict, workspace_model_preference,
)


@pytest.mark.asyncio
async def test_workspace_cas_fences_session_and_metadata_replacement(monkeypatch):
    dsn = os.getenv("KAREN_TEST_WORKSPACE_PREFERENCES_DATABASE_URL")
    if not dsn:
        pytest.skip("requires migrated disposable workspace-preferences PostgreSQL")
    url = make_url(dsn)
    assert os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") == "1"
    assert url.database == "karen_workspace_preferences_test"
    assert url.host in {"localhost", "127.0.0.1"}
    engine = create_async_engine(url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tenant_id, user_id, session_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    config = AuthConfig(
        environment=Environment.LOCAL,
        jwt_secret_key="workspace-preferences-test-secret-32-bytes",
        bcrypt_rounds=10,
    )
    service = AuthService(config)
    service._initialized = True
    access = jwt.encode({
        "sub": str(user_id), "tenant_id": str(tenant_id), "aud": "ai-karen-users",
        "iss": "ai-karen", "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
    }, config.jwt_secret_key, algorithm=config.jwt_algorithm)

    async def get_issuer():
        return service

    monkeypatch.setattr(auth_facade, "get_auth_service", get_issuer)
    monkeypatch.setattr(transactions, "get_postgres_engine", lambda: SimpleNamespace(
        async_session_factory=factory,
    ))
    manager = TenantManager(SimpleNamespace(get_async_session=factory))

    async def issue_context():
        async with factory.begin() as session:
            token = _db_session_ctx.set(session)
            try:
                account, witness = await service.validate_session_with_witness(access)
            finally:
                _db_session_ctx.reset(token)
        assert account is not None and witness is not None
        principal = UserData(
            user_id=str(user_id), tenant_id=str(tenant_id), roles=["admin", "user"],
        )
        assert service.bind_issued_session_principal(witness, principal)
        principal._runtime_session_witness = (principal, witness)
        return ChatExecutionContext(
            user_id=str(user_id), tenant_id=str(tenant_id),
            request_id=str(uuid.uuid4()), authenticated_user=principal,
        )

    async def write(patch, revision, context=None):
        return await save_tenant_workspace_model_settings(
            str(tenant_id), patch, expected_revision=revision,
            context=context or await issue_context(),
        )

    try:
        async with factory.begin() as session:
            session.add(Tenant(
                id=tenant_id, name="Workspace CAS test", slug=f"pref-{tenant_id.hex}",
                subscription_tier="basic", settings={"keep": "yes"}, is_active=True,
            ))
            await session.flush()
            session.add(AuthUser(
                user_id=user_id, tenant_id=tenant_id, email=f"{user_id.hex}@example.test",
                username=user_id.hex, full_name="Workspace CAS Test",
                password_hash=service._hash_password("Original1!"),
                roles=["admin", "user"], preferences={}, is_verified=True, is_active=True,
            ))
            await session.flush()
            session.add(AuthSession(
                session_token=session_id, user_id=user_id, access_token=access,
                refresh_token=str(uuid.uuid4()), expires_in=3600, is_active=True,
            ))

        assert await load_tenant_workspace_model_settings(tenant_id) == {}
        writes = await asyncio.wait_for(asyncio.gather(
            write({"provider": "local", "model": "a"}, 0),
            write({"provider": "local", "model": "b"}, 0),
            manager.update_tenant(tenant_id, {"settings": {"keep": "updated"}}),
            return_exceptions=True,
        ), timeout=20)
        assert sum(isinstance(value, WorkspacePreferenceConflict) for value in writes[:2]) == 1
        assert sum(isinstance(value, dict) for value in writes[:2]) == 1
        assert writes[2] is True
        read = await load_tenant_workspace_model_settings(tenant_id)
        assert workspace_model_preference(read)["revision"] == 1
        assert read["model"] in {"a", "b"}
        assert not await manager.update_tenant(tenant_id, {"settings": {WORKSPACE_MODEL_SETTINGS_KEY: {}}})
        assert await load_tenant_workspace_model_settings(tenant_id) == read
        cleared = await write({"provider": None, "model": None}, 1)
        assert workspace_model_preference(cleared)["mode"] == "inherit"
        assert workspace_model_preference(cleared)["revision"] == 2

        demoted = await issue_context()
        async with factory.begin() as session:
            await session.execute(update(AuthUser).where(
                AuthUser.user_id == user_id,
            ).values(roles=["user"]))
        with pytest.raises(PermissionError):
            await write({"provider": "local", "model": "c"}, 2, demoted)
        assert await load_tenant_workspace_model_settings(tenant_id) == cleared
        async with factory.begin() as session:
            await session.execute(update(AuthUser).where(
                AuthUser.user_id == user_id,
            ).values(roles=["admin", "user"]))

        revoked = await issue_context()
        async with factory.begin() as session:
            await session.execute(update(AuthSession).where(
                AuthSession.session_token == session_id,
            ).values(is_active=False))
        with pytest.raises(PermissionError):
            await write({"provider": "local", "model": "c"}, 2, revoked)
        assert await load_tenant_workspace_model_settings(tenant_id) == cleared
        async with factory() as session:
            tenant = await session.get(Tenant, tenant_id)
            assert tenant.settings["keep"] == "updated"
            assert tenant.settings[WORKSPACE_MODEL_SETTINGS_KEY]["revision"] == 2
    finally:
        async with factory.begin() as session:
            await session.execute(delete(AuthSession).where(AuthSession.session_token == session_id))
            await session.execute(delete(AuthUser).where(AuthUser.user_id == user_id))
            await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
        await engine.dispose()
