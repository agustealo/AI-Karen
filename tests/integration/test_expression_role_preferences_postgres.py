"""Actual PostgreSQL scoped role binding, session fence and CAS; disposable only."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from sqlalchemy import delete, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.auth import auth_service as auth_facade
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
from ai_karen_engine.core.ai_runtime.default_capabilities import register_default_capabilities
from ai_karen_engine.core.expression import catalog_service as catalog_module
from ai_karen_engine.core.expression.catalog_service import ExpressionCatalogService, ExpressionNotFound
from ai_karen_engine.core.expression.contracts import ExpressionPreference
from ai_karen_engine.core.expression.preference_bindings import (
    EXPRESSION_MODEL_PREFERENCES_KEY, ExpressionPreferenceConflict, PreferenceProjection,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.database.models import AuthSession, AuthUser, Tenant
from ai_karen_engine.database.tenant_manager import TenantManager
from ai_karen_engine.persistence.postgres import transactions
from ai_karen_engine.services.auth.auth_service import AuthService, _db_session_ctx
from ai_karen_engine.services.auth.config import AuthConfig, Environment


@pytest.mark.asyncio
async def test_specialized_role_preferences_cas_inheritance_and_fences(monkeypatch):
    dsn = os.getenv("KAREN_TEST_EXPRESSION_ROLE_PREFERENCES_DATABASE_URL")
    if not dsn:
        pytest.skip("requires migrated disposable Expression role preferences database")
    url = make_url(dsn)
    assert os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") == "1"
    assert url.database == "karen_expression_role_preferences_test"
    assert url.host in {"localhost", "127.0.0.1"}
    engine = create_async_engine(url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tenant = uuid4()
    actors = (uuid4(), uuid4())
    sessions = {actor: uuid4() for actor in actors}
    config = AuthConfig(environment=Environment.LOCAL,
                        jwt_secret_key="expression-role-preferences-test-secret-32-bytes",
                        bcrypt_rounds=10)
    issuer = AuthService(config)
    issuer._initialized = True
    tokens = {actor: jwt.encode({
        "sub": str(actor), "tenant_id": str(tenant), "aud": "ai-karen-users",
        "iss": "ai-karen", "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
    }, config.jwt_secret_key, algorithm=config.jwt_algorithm) for actor in actors}

    async def get_issuer():
        return issuer

    monkeypatch.setattr(auth_facade, "get_auth_service", get_issuer)
    monkeypatch.setattr(catalog_module, "get_auth_service", get_issuer)
    monkeypatch.setattr(catalog_module, "get_capability_registry",
                        lambda: register_default_capabilities(CapabilityRegistry()))
    monkeypatch.setattr(transactions, "get_postgres_engine",
                        lambda: SimpleNamespace(async_session_factory=factory))
    service = ExpressionCatalogService()
    manager = TenantManager(SimpleNamespace(get_async_session=factory))

    async def context(actor):
        async with factory.begin() as session:
            token = _db_session_ctx.set(session)
            try:
                account, witness = await issuer.validate_session_with_witness(tokens[actor])
            finally:
                _db_session_ctx.reset(token)
        assert account is not None and witness is not None
        principal = UserData(user_id=str(actor), tenant_id=str(tenant), roles=["admin", "user"])
        assert issuer.bind_issued_session_principal(witness, principal)
        principal._runtime_session_witness = (principal, witness)
        return ChatExecutionContext(user_id=str(actor), tenant_id=str(tenant),
                                    request_id=str(uuid4()), authenticated_user=principal)

    async def put(actor, mode, revision, *, scope="workspace", ctx=None,
                  definition_scope="system", expression_id="coding", version=1):
        return await service.put_preference(
            context=ctx or await context(actor), definition_scope=definition_scope,
            expression_id=expression_id, preference_scope=scope, expected_definition_version=version,
            expected_revision=revision, preference=ExpressionPreference(mode),
        )

    async def get(actor, definition_scope="system", expression_id="coding"):
        return await service.get_preferences(context=await context(actor),
                                             definition_scope=definition_scope, expression_id=expression_id)

    try:
        async with factory.begin() as session:
            session.add(Tenant(id=tenant, name="Expression role test", slug=f"expr-{tenant.hex}",
                               subscription_tier="basic", settings={"keep": True}, is_active=True))
            await session.flush()
            for actor in actors:
                session.add(AuthUser(user_id=actor, tenant_id=tenant, email=f"{actor.hex}@example.test",
                                     username=actor.hex, full_name="Expression Role Test",
                                     password_hash=issuer._hash_password("Original1!"),
                                     roles=["admin", "user"], preferences={"theme": "dark"},
                                     is_verified=True, is_active=True))
            await session.flush()
            for actor in actors:
                session.add(AuthSession(session_token=sessions[actor], user_id=actor,
                                        access_token=tokens[actor], refresh_token=str(uuid4()),
                                        expires_in=3600, is_active=True))
        a, b = actors
        assert (await get(a)).desired.mode == "disabled"
        # Different actor rows; both must contend on the same tenant CAS lock.
        contenders = await asyncio.wait_for(asyncio.gather(
            put(a, "automatic", 0), put(b, "automatic", 0),
            manager.update_tenant(tenant, {"settings": {"keep": "updated"}}),
            return_exceptions=True,
        ), timeout=20)
        assert sum(isinstance(item, PreferenceProjection) for item in contenders[:2]) == 1
        assert sum(isinstance(item, ExpressionPreferenceConflict) for item in contenders[:2]) == 1
        assert contenders[2] is True
        inherited = await get(a)
        assert inherited.workspace.revision == 1 and inherited.desired.mode == "automatic"
        assert inherited.can_manage_personal and inherited.can_manage_workspace
        assert not await manager.update_tenant(tenant, {"settings": {EXPRESSION_MODEL_PREFERENCES_KEY: {}}})
        await put(a, "automatic", 0, scope="personal")
        assert (await get(b)).personal.state == "absent"
        await put(b, "disabled", 1)
        assert (await get(a)).desired.mode == "disabled"
        assert (await get(a)).source == "workspace"

        fields = dict(scope="personal", expression_id="editorial", name="Editorial", purpose="Write",
                      required_capabilities=("text.generate",), optional_capabilities=(), enabled=True)
        await service.put(context=await context(a), expected_version=0, **fields)
        await put(a, "automatic", 0, scope="personal", definition_scope="personal", expression_id="editorial")
        with pytest.raises(ExpressionNotFound):
            await get(b, "personal", "editorial")
        await service.put(context=await context(a), expected_version=1, **(fields | {"purpose": "Review"}))
        stale = await get(a, "personal", "editorial")
        assert stale.personal.state == "stale" and stale.desired.mode == "disabled"
        with pytest.raises(ExpressionPreferenceConflict):
            await put(a, "automatic", 1, scope="personal", definition_scope="personal", expression_id="editorial")
        rebound = await put(a, "automatic", 1, scope="personal", definition_scope="personal",
                            expression_id="editorial", version=2)
        assert rebound.personal.revision == 2 and rebound.desired.mode == "automatic"

        demoted = await context(b)
        async with factory.begin() as session:
            await session.execute(update(AuthUser).where(AuthUser.user_id == b).values(roles=["user"]))
        with pytest.raises(PermissionError):
            await put(b, "automatic", 2, ctx=demoted)
        assert (await get(a)).workspace.revision == 2
        revoked = await context(a)
        async with factory.begin() as session:
            await session.execute(update(AuthSession).where(AuthSession.session_token == sessions[a])
                                  .values(is_active=False))
        with pytest.raises(PermissionError):
            await put(a, "inherit", 1, scope="personal", ctx=revoked)
        async with factory() as session:
            account = await session.get(AuthUser, a)
            workspace = await session.get(Tenant, tenant)
            assert account.preferences["theme"] == "dark"
            assert account.preferences[EXPRESSION_MODEL_PREFERENCES_KEY]["system:coding"]["revision"] == 1
            assert workspace.settings["keep"] == "updated"
            assert workspace.settings[EXPRESSION_MODEL_PREFERENCES_KEY]["system:coding"]["revision"] == 2
    finally:
        async with factory.begin() as session:
            await session.execute(delete(AuthSession).where(AuthSession.session_token.in_(tuple(sessions.values()))))
            await session.execute(delete(AuthUser).where(AuthUser.user_id.in_(actors)))
            await session.execute(delete(Tenant).where(Tenant.id == tenant))
        await engine.dispose()
