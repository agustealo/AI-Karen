"""Security regression tests for D8: AuthService must never authorize from stale _user_cache."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from ai_karen_engine.services.auth.auth_service import (
    AuthConfig,
    AuthService,
    UserAccount,
    UserRole,
    UserStatus,
)


class _ScalarResult:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _MutableFakeSession:
    def __init__(self, state: dict):
        self._state = state

    async def execute(self, _stmt):
        return _ScalarResult(self._state["row"])

    async def flush(self):
        return None

    async def commit(self):
        return None


def _make_service(state: dict) -> AuthService:
    svc = AuthService(AuthConfig(jwt_secret_key="test-secret-key-for-d8-unit-only-32b"))
    svc._initialized = True

    @asynccontextmanager
    async def _scope():
        yield _MutableFakeSession(state)

    svc._session_scope = _scope  # type: ignore[method-assign]
    return svc


def _db_row(
    user_id: uuid.UUID,
    *,
    is_active: bool = True,
    is_verified: bool = True,
    roles=None,
    password_hash: str = "hash-v1",
):
    return SimpleNamespace(
        user_id=user_id,
        email="d8@example.invalid",
        username="d8user",
        full_name="D8 Test User",
        password_hash=password_hash,
        is_active=is_active,
        is_verified=is_verified,
        roles=list(roles if roles is not None else ["admin"]),
        tenant_id=uuid.UUID("57cb36a9-28c0-4531-bc86-c4b5540cfe56"),
        locked_until=None,
        failed_login_attempts=0,
        created_at=None,
        updated_at=None,
        last_login=None,
        user_metadata={},
        preferences={},
        permissions=[],
        two_factor_enabled=False,
    )


@pytest.mark.asyncio
async def test_d8_stale_cache_cannot_authorize_disabled_unverified_or_downgraded_account():
    uid = uuid.uuid4()
    state = {"row": _db_row(uid, is_active=True, is_verified=True, roles=["admin"], password_hash="hash-v1")}
    svc = _make_service(state)

    # Prime cache with active, verified admin account
    initial = await svc.get_user_by_email("d8@example.invalid")
    assert initial is not None
    assert initial.is_verified is True
    assert UserRole.ADMIN in initial.roles
    assert str(uid) in svc._user_cache

    # 1. Role downgrade in DB (e.g., from another worker) propagates immediately
    state["row"] = _db_row(uid, is_active=True, is_verified=True, roles=["user"], password_hash="hash-v2")
    downgraded = await svc.get_user_by_email("d8@example.invalid")
    assert downgraded is not None
    assert UserRole.ADMIN not in downgraded.roles
    assert downgraded.roles == [UserRole.USER]
    assert downgraded.password_hash == "hash-v2"

    # 2. Verification revocation in DB propagates immediately (cannot login with stale cache)
    state["row"] = _db_row(uid, is_active=True, is_verified=False, roles=["user"], password_hash="hash-v2")
    svc._verify_password = lambda _pw, _h: True  # type: ignore[method-assign]
    user, token, err = await svc.authenticate_user("d8@example.invalid", "pw")
    assert user is None
    assert token is None
    assert err == "Email not verified"

    # 3. Verification restoration in DB propagates immediately without restart
    state["row"] = _db_row(uid, is_active=True, is_verified=True, roles=["user"], password_hash="hash-v2")
    restored = await svc.get_user_by_email("d8@example.invalid")
    assert restored is not None
    assert restored.is_verified is True

    # 4. Account deactivation in DB evicts cache and rejects lookup immediately
    state["row"] = _db_row(uid, is_active=False, is_verified=True, roles=["user"], password_hash="hash-v2")
    deactivated = await svc.get_user_by_email("d8@example.invalid")
    assert deactivated is None
    assert str(uid) not in svc._user_cache

    # 5. get_user_by_id also reads authoritative DB state, never stale cache
    svc._user_cache[str(uid)] = UserAccount(
        id=str(uid),
        email="d8@example.invalid",
        username="d8user",
        full_name="Stale Admin",
        password_hash="stale-hash",
        roles=[UserRole.ADMIN],
        status=UserStatus.ACTIVE,
        is_verified=True,
        tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
    )
    state["row"] = None
    assert await svc.get_user_by_id(str(uid)) is None
    assert str(uid) not in svc._user_cache


@pytest.mark.asyncio
async def test_d8_existing_session_jwt_reflects_role_downgrade_and_revocation_immediately():
    from datetime import datetime, timedelta
    import jwt as pyjwt

    uid = uuid.uuid4()
    tenant_id = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    secret = "test-secret-key-for-d8-unit-only-32b"
    svc = AuthService(AuthConfig(jwt_secret_key=secret))
    svc._initialized = True

    token = pyjwt.encode(
        {
            "sub": str(uid),
            "tenant_id": tenant_id,
            "roles": ["admin"],
            "iss": "ai-karen",
            "aud": "ai-karen-users",
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        secret,
        algorithm="HS256",
    )
    active_session = SimpleNamespace(
        session_token="sess-1",
        user_id=uid,
        access_token=token,
        is_active=True,
        expires_in=3600,
        created_at=datetime.utcnow(),
        device_fingerprint="",
        last_accessed=datetime.utcnow(),
    )
    state: dict = {
        "session": active_session,
        "user": _db_row(uid, is_active=True, is_verified=True, roles=["admin"]),
    }

    class _SessionAndUserFakeDB:
        def __init__(self):
            self._calls = 0

        async def execute(self, _stmt):
            self._calls += 1
            if self._calls == 1:
                return _ScalarResult(state["session"])
            return _ScalarResult(state["user"])

        async def flush(self):
            return None

    @asynccontextmanager
    async def _scope():
        yield _SessionAndUserFakeDB()

    svc._session_scope = _scope  # type: ignore[method-assign]

    # 1. Valid active admin session succeeds
    u1 = await svc.validate_session(token)
    assert u1 is not None
    assert UserRole.ADMIN in u1.roles

    # 2. DB role downgrade propagates immediately on the SAME existing JWT
    state["user"] = _db_row(uid, is_active=True, is_verified=True, roles=["user"])
    u2 = await svc.validate_session(token)
    assert u2 is not None
    assert u2.roles == [UserRole.USER]
    assert UserRole.ADMIN not in u2.roles

    # 3. DB verification revocation immediately invalidates existing JWT and evicts cache
    state["user"] = _db_row(uid, is_active=True, is_verified=False, roles=["user"])
    assert await svc.validate_session(token) is None
    assert str(uid) not in svc._user_cache

    # 4. DB account deactivation immediately invalidates existing JWT
    state["user"] = _db_row(uid, is_active=False, is_verified=True, roles=["user"])
    assert await svc.validate_session(token) is None

    # 5. Session deactivation (e.g. password change / logout) immediately invalidates existing JWT
    state["user"] = _db_row(uid, is_active=True, is_verified=True, roles=["user"])
    state["session"] = None
    assert await svc.validate_session(token) is None
