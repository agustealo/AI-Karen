"""
Authentication Service for CoPilot Architecture.

This service provides comprehensive authentication functionality including
user management, session management, and token validation.
"""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
import weakref
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple, AsyncGenerator, Callable, TYPE_CHECKING
from dataclasses import dataclass, field
from enum import Enum
from contextvars import ContextVar
import jwt
import bcrypt
from sqlalchemy import select, func, text, or_
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.core.services.base import BaseService
from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.database.client import MultiTenantPostgresClient
from ai_karen_engine.database.models import AuthUser, AuthSession, Tenant
from ai_karen_engine.database.models.session_security import AuthRefreshTokenHistory
from ai_karen_engine.services.account_model_preferences import (
    AccountPreferenceScopeError,
    patch_account_preferences,
)
from ai_karen_engine.services.auth.config import AuthConfig, load_auth_config

if TYPE_CHECKING:
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

logger = get_logger(__name__)

# Context variable for thread-safe session management in shared service instances
_db_session_ctx: ContextVar[Optional[AsyncSession]] = ContextVar(
    "auth_db_session", default=None
)

# Stable PostgreSQL advisory-lock key for the one-time first-admin bootstrap.
_FIRST_ADMIN_BOOTSTRAP_LOCK_KEY = 1262571077


class AccountCreationError(ValueError):
    """Safe, expected account creation rejection."""


class UserRole(str, Enum):
    """User role enumeration."""

    USER = "user"
    ADMIN = "admin"
    SECURITY_OFFICER = "security_officer"
    AGENT = "agent"


class UserStatus(str, Enum):
    """User status enumeration."""

    ACTIVE = "active"
    INACTIVE = "inactive"
    LOCKED = "locked"
    PENDING_VERIFICATION = "pending_verification"


@dataclass
class UserAccount:
    """User account data structure."""

    id: str
    email: str
    username: str
    full_name: str
    password_hash: str
    roles: List[UserRole] = field(default_factory=list)
    status: UserStatus = UserStatus.ACTIVE
    is_verified: bool = True
    two_factor_enabled: bool = False
    two_factor_secret: Optional[str] = None
    password_changed_at: Optional[datetime] = None
    last_login: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    locked_until: Optional[datetime] = None
    failed_login_attempts: int = 0
    preferences: Dict[str, Any] = field(default_factory=dict)
    tenant_id: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Session:
    """Session data structure."""

    id: str
    user_id: str
    access_token: str
    refresh_token: str
    expires_at: datetime
    created_at: datetime = field(default_factory=datetime.utcnow)
    last_used: datetime = field(default_factory=datetime.utcnow)
    ip_address: str = "unknown"
    user_agent: str = ""
    device_fingerprint: str = ""
    is_active: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True, repr=False, eq=False)
class _IssuedSessionWitness:
    """Issuer-sealed, non-executable session authority."""

    session_id: str
    user_id: str
    tenant_id: str
    access_token_digest: str
    mac: str


class AuthService(BaseService):
    """Canonical authentication service.

    Database state is authoritative for users and sessions. The service is not
    considered initialized until configuration validation and the migration-owned
    auth schema preflight have both succeeded.
    """

    def __init__(self, config: Optional[AuthConfig] = None) -> None:
        """Initialize the Authentication Service."""
        self._config = config if config is not None else load_auth_config()
        super().__init__(self._config)
        self._initialized = False
        self._tables_ensured = False
        self._lock: Optional[asyncio.Lock] = None

        # Request database sessions are context-local, never singleton attributes.
        self._db_client: Optional[MultiTenantPostgresClient] = None

        # Bounded runtime caches (optimization only; database is the authority)
        self._active_sessions: Dict[str, Session] = {}
        self._user_cache: Dict[str, UserAccount] = {}
        self._runtime_witness_key = secrets.token_bytes(32)

        logger.debug(
            "AuthService initialized with environment=%s, jwt_algorithm=%s",
            self._config.environment.value,
            self._config.jwt_algorithm,
        )

    @property
    def config(self) -> AuthConfig:
        """Return the authenticated configuration."""
        return self._config

    @config.setter
    def config(self, value: AuthConfig) -> None:
        """Set the configuration from BaseService initialization."""
        self._config = value

    @property
    def lock(self) -> asyncio.Lock:
        """Get or create the async lock lazily to ensure correct event loop attachment."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _validate_config(self) -> None:
        """Validate auth configuration using the canonical AuthConfig contract."""
        self._config.validate()

    async def initialize(self) -> None:
        """Initialize auth only after durable schema readiness is established."""
        if self._initialized:
            return

        logger.debug("Evaluating auth service initialization task state")
        current_task = asyncio.current_task()
        if getattr(self, "_initializing_task", None) == current_task:
            return

        logger.debug("Acquiring auth service initialization lock")
        async with self.lock:
            logger.debug("Acquired auth service initialization lock")
            if self._initialized:
                return

            self._initializing_task = current_task
            try:
                self._validate_config()
                logger.info("Verifying migration-owned authentication schema")
                await self._ensure_database_tables()

                self._initialized = True
                logger.info("Authentication Service fully ready")
            except Exception as exc:
                self._initialized = False
                self._tables_ensured = False
                logger.error(
                    "Failed to initialize Authentication Service: %s",
                    exc,
                    exc_info=True,
                )
                raise RuntimeError(
                    f"Authentication Service initialization failed: {exc}"
                ) from exc
            finally:
                self._initializing_task = None

    async def _ensure_database_tables(self) -> None:
        """Verify migration-owned auth tables exist; never create schema at runtime."""
        if self._tables_ensured:
            return

        required = {
            "tenants",
            "auth_users",
            "auth_sessions",
            "auth_refresh_token_history",
        }
        try:
            client = self._get_db_client()
            async with client.get_async_session() as session:
                result = await session.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_name = ANY(:tables)"
                    ),
                    {"tables": list(required)},
                )
                present = {str(row[0]) for row in result.fetchall()}
            missing = required - present
            if missing:
                raise RuntimeError(
                    "Missing migration-owned auth tables: " + ", ".join(sorted(missing))
                )
            self._tables_ensured = True
            logger.info("Migration-owned auth tables verified")
        except Exception as e:
            logger.error("Auth schema preflight failed: %s", e)
            raise RuntimeError("AuthService database preflight failed") from e

    def set_db_session(self, session: AsyncSession) -> None:
        """Set the database session for the current execution context."""
        _db_session_ctx.set(session)

    def _get_db_client(self) -> MultiTenantPostgresClient:
        """Return a cached database client for fallback sessions."""
        if self._db_client is None:
            self._db_client = MultiTenantPostgresClient()
        return self._db_client

    @asynccontextmanager
    async def _session_scope(self) -> AsyncGenerator[AsyncSession, None]:
        """Provide a session scope using context-local or fallback client sessions."""
        session = _db_session_ctx.get()
        if session is not None:
            yield session
            return
        async with self._get_db_client().get_async_session() as session:
            yield session

    async def _resolve_tenant_id(
        self,
        session: AsyncSession,
        tenant_identifier: Optional[str],
    ) -> Optional[uuid.UUID]:
        """Resolve a configured tenant UUID or slug without inventing scope."""
        if not tenant_identifier:
            return None
        try:
            return uuid.UUID(str(tenant_identifier))
        except ValueError:
            pass

        result = await session.execute(
            select(Tenant).where(Tenant.slug == tenant_identifier)
        )
        tenant = result.scalar_one_or_none()
        if tenant:
            return tenant.id

        logger.warning("Unknown tenant identifier '%s'; refusing tenant assignment", tenant_identifier)
        return None

    def _build_user_account(self, auth_user: AuthUser) -> UserAccount:
        """Map AuthUser ORM model to UserAccount."""
        now = datetime.utcnow()
        status = UserStatus.ACTIVE if auth_user.is_active else UserStatus.INACTIVE
        if auth_user.locked_until and auth_user.locked_until > now:
            status = UserStatus.LOCKED

        return UserAccount(
            id=str(auth_user.user_id),
            email=auth_user.email,
            username=auth_user.username or "",
            full_name=auth_user.full_name or "",
            password_hash=auth_user.password_hash,
            tenant_id=str(auth_user.tenant_id) if auth_user.tenant_id else "",
            roles=list(auth_user.roles or []),
            preferences=auth_user.preferences or {},
            is_verified=auth_user.is_verified,
            two_factor_enabled=auth_user.two_factor_enabled,
            created_at=auth_user.created_at or now,
            updated_at=auth_user.updated_at or now,
            last_login=auth_user.last_login,
            failed_login_attempts=auth_user.failed_login_attempts,
            locked_until=auth_user.locked_until,
            status=status,
        )

    async def lock_user_account_in_transaction(
        self, *, user_id: str, tenant_id: str, db_session: AsyncSession,
    ) -> Optional[UserAccount]:
        """Read current account authority under a caller-owned PostgreSQL row lock.

        This is an account fence, not a session witness or an execution grant.
        The caller must check entitlement and retain the transaction through
        admission. Match the account-first ordering of session revocation.
        """
        if not db_session.in_transaction() or db_session.get_bind().dialect.name != "postgresql":
            raise RuntimeError("Account authorization requires an active PostgreSQL transaction")
        actor = uuid.UUID(user_id)
        tenant = uuid.UUID(tenant_id)
        result = await db_session.execute(
            select(AuthUser).where(
                AuthUser.user_id == actor, AuthUser.tenant_id == tenant,
            ).with_for_update().execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        return self._build_user_account(row) if row is not None else None

    async def _persist_auth_session(
        self,
        user_id: str,
        access_token: str,
        refresh_token: str,
        ip_address: str,
        user_agent: str,
        device_fingerprint: str,
    ) -> None:
        """Commit the access/refresh session before returning login credentials."""
        try:
            user_uuid = uuid.UUID(str(user_id))
        except ValueError as exc:
            logger.warning("Refusing session persistence for invalid user id")
            raise RuntimeError("Invalid durable session owner") from exc

        try:
            async with self._session_scope() as db_session:
                db_session.add(
                    AuthSession(
                        session_token=uuid.uuid4(),
                        user_id=user_uuid,
                        access_token=access_token,
                        refresh_token=refresh_token,
                        expires_in=self.config.refresh_token_expire_days * 24 * 60 * 60,
                        ip_address=ip_address,
                        user_agent=user_agent,
                        device_fingerprint=device_fingerprint,
                        is_active=True,
                    )
                )
                await db_session.flush()
                # Yield-based request dependencies may finalize after the HTTP
                # response starts. A login must not send JWTs before the durable
                # session commit succeeds, including the first-run admin case.
                await db_session.commit()
        except Exception as exc:
            logger.exception("Failed to persist authentication session")
            raise RuntimeError("Durable session persistence unavailable") from exc

    async def authenticate_user(
        self,
        login_identifier: str,
        password: str,
        *,
        ip_address: str = "unknown",
        user_agent: str = "",
    ) -> Tuple[Optional[UserAccount], Optional[str], Optional[str]]:
        """Authenticate a user with durable user, session, and tenant authority."""
        if not self._initialized:
            logger.info(
                "AuthService not initialized, performing lazy initialization..."
            )
            await self.initialize()

        try:
            user = await self.get_user(login_identifier)
            if not user:
                logger.warning(
                    "Authentication failed: user not found - %s", login_identifier
                )
                return None, None, "Invalid credentials"

            if user.status == UserStatus.LOCKED:
                if user.locked_until and user.locked_until > datetime.utcnow():
                    logger.warning(
                        "Authentication failed: account locked - %s", login_identifier
                    )
                    return None, None, "Account locked"
                await self._unlock_user_account(user.id)

            if user.status != UserStatus.ACTIVE:
                logger.warning(
                    "Authentication failed: account not active - %s", login_identifier
                )
                return None, None, "Account inactive"

            if not self._verify_password(password, user.password_hash):
                await self._increment_failed_login_attempts(user.id)
                logger.warning(
                    "Authentication failed: invalid password - %s", login_identifier
                )
                return None, None, "Invalid credentials"

            if not user.is_verified:
                logger.warning(
                    "Authentication failed: email not verified - %s", login_identifier
                )
                return None, None, "Email not verified"

            if not user.tenant_id:
                logger.error("Authentication refused for user without durable tenant: %s", user.id)
                return None, None, "Tenant context unavailable"

            await self._reset_failed_login_attempts(user.id)
            await self._update_last_login(user.id)

            access_token = self._generate_access_token(user)
            refresh_token = self._generate_refresh_token()

            device_fingerprint = self._generate_device_fingerprint(
                user_agent, ip_address
            )
            session = Session(
                id=secrets.token_urlsafe(32),
                user_id=user.id,
                access_token=access_token,
                refresh_token=refresh_token,
                expires_at=datetime.utcnow()
                + timedelta(minutes=self.config.access_token_expire_minutes),
                ip_address=ip_address,
                user_agent=user_agent,
                device_fingerprint=device_fingerprint,
            )

            # An unpersisted token must never be returned as an authenticated
            # session. Request-scoped database commit remains the transaction
            # authority; an unavailable DB refuses login instead of falling
            # back to in-memory sessions.
            await self._persist_auth_session(
                user_id=user.id,
                access_token=access_token,
                refresh_token=refresh_token,
                ip_address=ip_address,
                user_agent=user_agent,
                device_fingerprint=device_fingerprint,
            )
            self._active_sessions[session.id] = session

            logger.info("User authenticated successfully - %s", login_identifier)
            return user, access_token, refresh_token

        except Exception as e:
            logger.error("Error authenticating user: %s", e)
            return None, None, "Authentication failed"

    async def create_user_in_transaction(
        self,
        session: AsyncSession,
        email: str,
        password: str,
        full_name: str,
        *,
        username: Optional[str] = None,
        tenant_id: Optional[str] = None,
        roles: Optional[List[UserRole]] = None,
        is_verified: bool = False,
    ) -> UserAccount:
        """Stage a validated account in the caller's transaction.

        The trusted server-side transaction owner must authorize the operation,
        commit or roll back, and publish any success receipt. This method never
        commits, logs success, or publishes an uncommitted account to a cache.
        """
        if not self._initialized:
            await self.initialize()

        if not self._validate_email(email):
            raise AccountCreationError("Invalid email address")

        password_error = self._validate_password(password)
        if password_error:
            raise AccountCreationError(password_error)

        existing_user = await session.execute(
            select(AuthUser).where(AuthUser.email == email)
        )
        if existing_user.scalar_one_or_none():
            raise AccountCreationError("User with this email already exists")

        password_hash = self._hash_password(password)
        resolved_tenant_id = await self._resolve_tenant_id(session, tenant_id)
        if tenant_id and resolved_tenant_id is None:
            raise AccountCreationError("Tenant not found")

        roles_payload = [
            role.value if isinstance(role, UserRole) else str(role)
            for role in (roles or [UserRole.USER])
        ]
        auth_user = AuthUser(
            user_id=uuid.uuid4(),
            email=email,
            username=username or email.split("@")[0],
            full_name=full_name,
            password_hash=password_hash,
            tenant_id=resolved_tenant_id,
            roles=roles_payload,
            preferences={},
            is_verified=is_verified,
            is_active=True,
        )
        session.add(auth_user)
        await session.flush()

        user = self._build_user_account(auth_user)
        if not is_verified:
            user.status = UserStatus.PENDING_VERIFICATION
        return user

    async def create_user(
        self,
        email: str,
        password: str,
        full_name: str,
        *,
        username: Optional[str] = None,
        tenant_id: Optional[str] = None,
        roles: Optional[List[UserRole]] = None,
        is_verified: bool = False,
    ) -> Tuple[Optional[UserAccount], Optional[str]]:
        """Create a user using the supplied durable tenant when provided."""
        if not self._initialized:
            await self.initialize()

        try:
            owns_transaction = _db_session_ctx.get() is None
            async with self._session_scope() as session:
                user = await self.create_user_in_transaction(
                    session,
                    email=email,
                    password=password,
                    full_name=full_name,
                    username=username,
                    tenant_id=tenant_id,
                    roles=roles,
                    is_verified=is_verified,
                )
            if owns_transaction:
                logger.info("User created successfully", extra={"user_id": user.id})
            return user, None
        except AccountCreationError as exc:
            return None, str(exc)
        except Exception as exc:
            logger.error("User creation failed", extra={"error_type": type(exc).__name__})
            return None, "User creation failed"

    async def validate_token(self, token: str) -> Optional[UserAccount]:
        """Use the canonical active-session authority for access validation."""
        return await self.validate_session(token)

    @staticmethod
    def _hash_refresh_token(refresh_token: str) -> str:
        """Hash a refresh token for durable replay detection."""
        return hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()

    async def _mark_refresh_replay(
        self,
        db_session: AsyncSession,
        history: AuthRefreshTokenHistory,
    ) -> None:
        """Revoke the replayed session family and mark the history record."""
        now = datetime.utcnow()
        history.replayed_at = now
        result = await db_session.execute(
            select(AuthSession).where(AuthSession.session_token == history.session_id)
        )
        replayed_session = result.scalar_one_or_none()
        if replayed_session and replayed_session.is_active:
            replayed_session.is_active = False
            replayed_session.invalidated_at = now
            replayed_session.invalidation_reason = "refresh_token_replay"
        await db_session.flush()

        await self._emit_audit_event(
            action="auth.session.refresh_replay",
            actor_user_id=str(history.user_id),
            target_user_id=str(history.user_id),
            status="denied",
            reason_code="refresh_token_replay",
            session_id=str(history.session_id),
        )

    async def refresh_access_token(
        self, refresh_token: str
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """Rotate a refresh token and issue a new access/refresh token pair."""
        if not self._initialized:
            await self.initialize()

        presented_hash = self._hash_refresh_token(refresh_token)

        try:
            async with self._session_scope() as db_session:
                prior_result = await db_session.execute(
                    select(AuthRefreshTokenHistory).where(
                        AuthRefreshTokenHistory.token_hash == presented_hash
                    )
                )
                prior_history = prior_result.scalar_one_or_none()
                if prior_history:
                    await self._mark_refresh_replay(db_session, prior_history)
                    return None, None, "Refresh token replay detected"

                result = await db_session.execute(
                    select(AuthSession)
                    .where(
                        AuthSession.refresh_token == refresh_token,
                        AuthSession.is_active,
                    )
                    .with_for_update()
                )
                db_auth_session = result.scalar_one_or_none()

                if not db_auth_session:
                    replay_result = await db_session.execute(
                        select(AuthRefreshTokenHistory).where(
                            AuthRefreshTokenHistory.token_hash == presented_hash
                        )
                    )
                    replay_history = replay_result.scalar_one_or_none()
                    if replay_history:
                        await self._mark_refresh_replay(db_session, replay_history)
                        return None, None, "Refresh token replay detected"
                    return None, None, "Invalid refresh token"

                if db_auth_session.expires_in:
                    expires_at = db_auth_session.created_at + timedelta(
                        seconds=db_auth_session.expires_in
                    )
                    if expires_at < datetime.utcnow():
                        db_auth_session.is_active = False
                        db_auth_session.invalidated_at = datetime.utcnow()
                        db_auth_session.invalidation_reason = "refresh_token_expired"
                        await db_session.flush()
                        return None, None, "Session expired"

                user_result = await db_session.execute(
                    select(AuthUser).where(AuthUser.user_id == db_auth_session.user_id)
                )
                auth_user = user_result.scalar_one_or_none()
                if not auth_user or not auth_user.is_active:
                    db_auth_session.is_active = False
                    db_auth_session.invalidated_at = datetime.utcnow()
                    db_auth_session.invalidation_reason = "user_inactive"
                    await db_session.flush()
                    return None, None, "User not found or inactive"
                if not auth_user.tenant_id:
                    return None, None, "Tenant context unavailable"

                new_access_token = self._generate_access_token(
                    self._build_user_account(auth_user)
                )
                new_refresh_token = self._generate_refresh_token()

                db_session.add(
                    AuthRefreshTokenHistory(
                        session_id=db_auth_session.session_token,
                        user_id=db_auth_session.user_id,
                        token_hash=presented_hash,
                    )
                )
                db_auth_session.access_token = new_access_token
                db_auth_session.refresh_token = new_refresh_token
                db_auth_session.last_accessed = datetime.utcnow()
                user_id_for_audit = str(auth_user.user_id)
                session_id_for_audit = str(db_auth_session.session_token)
                await db_session.flush()
                # Do not send a rotated token pair or report successful audit
                # until the consumed-token history is durably committed.
                await db_session.commit()

                for cached_session in self._active_sessions.values():
                    if cached_session.refresh_token == refresh_token and cached_session.is_active:
                        cached_session.access_token = new_access_token
                        cached_session.refresh_token = new_refresh_token
                        cached_session.last_used = datetime.utcnow()
                        break

                await self._emit_audit_event(
                    action="auth.session.refresh_rotated",
                    actor_user_id=user_id_for_audit,
                    target_user_id=user_id_for_audit,
                    status="success",
                    session_id=session_id_for_audit,
                )
                logger.info("Refresh token rotated for user %s", user_id_for_audit)
                return new_access_token, new_refresh_token, None

        except Exception as e:
            logger.error("Database refresh token rotation failed: %s", e)
            return None, None, "Database unavailable"

    async def logout(self, refresh_token: str) -> None:
        """Logout a user by invalidating their refresh token."""
        if not self._initialized:
            await self.initialize()

        try:
            async with self._session_scope() as db_session:
                result = await db_session.execute(
                    select(AuthSession).where(
                        AuthSession.refresh_token == refresh_token
                    )
                )
                db_auth_session = result.scalar_one_or_none()
                if db_auth_session:
                    db_auth_session.is_active = False
                    db_auth_session.invalidated_at = datetime.utcnow()
                    db_auth_session.invalidation_reason = "logout"
                    await db_session.flush()
                    await db_session.commit()
                    logger.info("User session invalidated by logout")
                    for cached_session in self._active_sessions.values():
                        if cached_session.refresh_token == refresh_token:
                            cached_session.is_active = False
                            break
                    return
        except Exception as e:
            logger.error("Database logout failed: %s", e)
            raise

    async def get_user(self, identifier: str) -> Optional[UserAccount]:
        if not self._initialized:
            await self.initialize()

        user = await self.get_user_by_id(identifier)
        if user:
            return user
        user = await self.get_user_by_email(identifier)
        if user:
            return user
        return await self.get_user_by_username(identifier)

    async def get_user_by_id(self, user_id: str) -> Optional[UserAccount]:
        if not self._initialized:
            await self.initialize()
        try:
            user_uuid = uuid.UUID(str(user_id))
        except ValueError:
            return None
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthUser)
                    .where(AuthUser.user_id == user_uuid)
                    .execution_options(populate_existing=True)
                )
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    self._user_cache.pop(str(user_uuid), None)
                    return None
                user = self._build_user_account(auth_user)
                self._user_cache[user.id] = user
                return user
        except Exception as e:
            logger.error("Error fetching user by id: %s", e)
            return None

    async def get_user_by_email(self, email: str) -> Optional[UserAccount]:
        if not self._initialized:
            await self.initialize()
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthUser)
                    .where(AuthUser.email == email)
                    .execution_options(populate_existing=True)
                )
                auth_user = result.scalar_one_or_none()
                if not auth_user or not auth_user.is_active:
                    if auth_user:
                        self._user_cache.pop(str(auth_user.user_id), None)
                    else:
                        for cached_id, cached_user in list(self._user_cache.items()):
                            if cached_user.email == email:
                                self._user_cache.pop(cached_id, None)
                    return None
                user = self._build_user_account(auth_user)
                self._user_cache[user.id] = user
                return user
        except Exception as e:
            logger.error("Error fetching user by email: %s", e)
            return None

    async def get_user_by_username(self, username: str) -> Optional[UserAccount]:
        if not self._initialized:
            await self.initialize()
        normalized_username = username.strip().lower()
        if not normalized_username:
            return None
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthUser)
                    .where(
                        (func.lower(AuthUser.username) == normalized_username)
                        | (func.lower(AuthUser.email) == normalized_username)
                        | (func.lower(func.split_part(AuthUser.email, "@", 1)) == normalized_username)
                    )
                    .execution_options(populate_existing=True)
                )
                auth_user = result.scalar_one_or_none()
                if auth_user:
                    user = self._build_user_account(auth_user)
                    self._user_cache[user.id] = user
                    return user
                return None
        except Exception as e:
            logger.error("Error fetching user by username: %s", e)
            return None

    async def get_all_users(self) -> List[UserAccount]:
        if not self._initialized:
            await self.initialize()
        try:
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser))
                return [self._build_user_account(u) for u in result.scalars().all()]
        except Exception as e:
            logger.error("Error getting all users: %s", e)
            return []

    async def list_users(
        self,
        tenant_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[UserAccount]:
        if not self._initialized:
            await self.initialize()
        try:
            async with self._session_scope() as session:
                query = select(AuthUser)
                if tenant_id:
                    query = query.where(AuthUser.tenant_id == tenant_id)
                query = query.limit(limit).offset(offset)
                result = await session.execute(query)
                return [self._build_user_account(u) for u in result.scalars().all()]
        except Exception as e:
            logger.error("Error listing users: %s", e)
            return []

    async def list_users_page(
        self,
        *,
        tenant_id: str,
        role: Optional[UserRole] = None,
        status: Optional[UserStatus] = None,
        search: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Tuple[List[UserAccount], int]:
        """Return a consistently filtered page and count from durable PostgreSQL."""
        if not tenant_id:
            raise ValueError("Admin listing requires a tenant")
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")
        if not self._initialized:
            await self.initialize()
        now = datetime.utcnow()
        try:
            tenant_uuid = uuid.UUID(str(tenant_id))
        except ValueError as exc:
            raise ValueError("Invalid tenant ID") from exc
        predicates = [AuthUser.tenant_id == tenant_uuid]
        if role is not None:
            predicates.append(AuthUser.roles.contains([UserRole(role).value]))
        if status is not None:
            status = UserStatus(status)
            if status is UserStatus.ACTIVE:
                predicates.extend((AuthUser.is_active.is_(True),
                                   or_(AuthUser.locked_until.is_(None), AuthUser.locked_until <= now)))
            elif status is UserStatus.INACTIVE:
                predicates.append(AuthUser.is_active.is_(False))
            elif status is UserStatus.LOCKED:
                predicates.extend((AuthUser.is_active.is_(True), AuthUser.locked_until > now))
            else:
                # Current persisted auth schema does not represent pending verification
                # as a separate UserAccount.status.
                return [], 0
        if search:
            term = "%" + search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            predicates.append(or_(
                AuthUser.email.ilike(term, escape="\\"),
                AuthUser.username.ilike(term, escape="\\"),
                AuthUser.full_name.ilike(term, escape="\\"),
            ))
        async with self._session_scope() as session:
            count = await session.scalar(
                select(func.count()).select_from(AuthUser).where(*predicates)
            )
            rows = await session.execute(
                select(AuthUser).where(*predicates)
                .order_by(AuthUser.created_at.desc(), AuthUser.user_id)
                .limit(limit).offset(offset)
            )
            return [self._build_user_account(row) for row in rows.scalars().all()], int(count or 0)

    async def create_session(
        self,
        user_id: str,
        ip_address: str = "unknown",
        user_agent: str = "",
        device_fingerprint: str = "",
    ) -> Session:
        if not self._initialized:
            await self.initialize()
        user = await self.get_user_by_id(user_id)
        if not user or not user.tenant_id:
            raise ValueError("Cannot create session without durable tenant context")
        access_token = self._generate_access_token(user)
        refresh_token = self._generate_refresh_token()
        session = Session(
            id=secrets.token_urlsafe(32),
            user_id=user_id,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=datetime.utcnow()
            + timedelta(minutes=self.config.access_token_expire_minutes),
            ip_address=ip_address,
            user_agent=user_agent,
            device_fingerprint=device_fingerprint
            or self._generate_device_fingerprint(user_agent, ip_address),
        )
        self._active_sessions[session.id] = session
        await self._persist_auth_session(
            user_id=user_id,
            access_token=access_token,
            refresh_token=refresh_token,
            ip_address=ip_address,
            user_agent=user_agent,
            device_fingerprint=session.device_fingerprint,
        )
        logger.info("Session created for user %s", user_id)
        return session


    def _sign_session_witness(
        self, session_id: str, user_id: str, tenant_id: str,
        access_token_digest: str,
    ) -> str:
        """Bind canonical session identity and token to this service instance."""
        key = self.__dict__.get("_runtime_witness_key")
        if not isinstance(key, bytes) or len(key) < 32:
            raise RuntimeError("Session witness issuer unavailable")
        payload = json.dumps(
            ["chat-session-witness-v1", session_id, user_id, tenant_id,
             access_token_digest],
            separators=(",", ":"),
        ).encode("utf-8")
        return hmac.new(key, payload, hashlib.sha256).hexdigest()

    def _issue_session_witness(
        self, *, session_id: str, user_id: str, tenant_id: str,
        access_token_digest: str,
    ) -> _IssuedSessionWitness:
        """Only canonical successful session validation may invoke issuance."""
        witness = _IssuedSessionWitness(
            session_id=session_id, user_id=user_id, tenant_id=tenant_id,
            access_token_digest=access_token_digest,
            mac=self._sign_session_witness(
                session_id, user_id, tenant_id, access_token_digest,
            ),
        )

        with self._witness_binding_lock():
            self._witness_bindings()[witness] = (None, None)
        return witness

    def _witness_binding_lock(self):
        return self.__dict__.setdefault("_runtime_witness_binding_lock", threading.RLock())

    def _witness_bindings(self):
        return self.__dict__.setdefault("_runtime_witness_bindings", weakref.WeakKeyDictionary())

    def bind_issued_session_principal(self, witness: object, principal: Any) -> bool:
        """Register the original ingress principal exactly once."""
        if not self.is_issued_session_witness(witness):
            return False
        if (str(principal.user_id) != witness.user_id
                or str(principal.tenant_id) != witness.tenant_id):
            return False
        with self._witness_binding_lock():
            bindings = self._witness_bindings()
            entry = bindings.get(witness)
            if entry is None:
                return False
            if entry[0] is not None:
                return entry[0]() is principal
            bindings[witness] = (weakref.ref(principal), None)
            return True

    def bind_issued_session_execution(
        self, witness: object, principal: Any, context: Any,
    ) -> bool:
        """Claim one execution per ingress witness, without extending lifetimes."""
        if not self.is_issued_session_witness(witness):
            return False
        with self._witness_binding_lock():
            bindings = self._witness_bindings()
            entry = bindings.get(witness)
            if entry is None or entry[0] is None or entry[0]() is not principal:
                return False
            if entry[1] is not None:
                return entry[1]() is context
            bindings[witness] = (entry[0], weakref.ref(context))
            return True

    def is_issued_session_witness(self, witness: object) -> bool:
        """Reject arbitrary callbacks and tampered or foreign-issued proofs."""
        if type(witness) is not _IssuedSessionWitness:
            return False
        if not isinstance(witness.mac, str) or len(witness.mac) != 64:
            return False
        try:
            expected = self._sign_session_witness(
                witness.session_id, witness.user_id, witness.tenant_id,
                witness.access_token_digest,
            )
            return secrets.compare_digest(expected, witness.mac)
        except (TypeError, ValueError, RuntimeError):
            return False

    async def revalidate_issued_session_witness(
        self, witness: object,
    ) -> Optional[UserAccount]:
        """Recheck database authority only after a valid issuer signature."""
        if not self.is_issued_session_witness(witness):
            return None
        return await self.revalidate_session_identity(
            session_id=witness.session_id, user_id=witness.user_id,
            tenant_id=witness.tenant_id,
            access_token_digest=witness.access_token_digest,
        )

    async def revalidate_issued_session_in_transaction(
        self, witness: object, principal: Any, context: Any, db_session: AsyncSession,
    ) -> Optional[UserAccount]:
        """Fence revocation against the caller's PostgreSQL transaction."""
        if not db_session.in_transaction() or db_session.get_bind().dialect.name != "postgresql":
            return None
        if not self.is_issued_session_witness(witness):
            return None
        with self._witness_binding_lock():
            entry = self._witness_bindings().get(witness)
            if (entry is None or entry[0] is None or entry[1] is None
                    or entry[0]() is not principal or entry[1]() is not context):
                return None
        user_uuid = uuid.UUID(witness.user_id)
        # Match password-change lock ordering. Locks live until caller commit.
        account_row = await db_session.execute(
            select(AuthUser).where(AuthUser.user_id == user_uuid)
            .with_for_update().execution_options(populate_existing=True)
        )
        if account_row.scalar_one_or_none() is None:
            return None
        session_row = await db_session.execute(
            select(AuthSession).where(
                AuthSession.session_token == uuid.UUID(witness.session_id),
                AuthSession.user_id == user_uuid, AuthSession.is_active,
            ).with_for_update().execution_options(populate_existing=True)
        )
        row = session_row.scalar_one_or_none()
        if row is None or not row.access_token:
            return None
        if not secrets.compare_digest(
            hashlib.sha256(row.access_token.encode("utf-8")).hexdigest(),
            witness.access_token_digest,
        ):
            return None
        # Reuse the existing JWT, expiry and account checks on these locked rows.
        token = _db_session_ctx.set(db_session)
        try:
            account = await self.validate_session(row.access_token, strict_errors=True)
        finally:
            _db_session_ctx.reset(token)
        if (account is None or account.id != witness.user_id
                or account.tenant_id != witness.tenant_id):
            return None
        return account

    async def validate_session_with_witness(
        self, session_token: str,
    ) -> Tuple[Optional[UserAccount], Optional[_IssuedSessionWitness]]:
        """Return durable account truth and opaque issuer-authenticated proof."""
        witnesses: List[_IssuedSessionWitness] = []
        account = await self.validate_session(
            session_token, strict_errors=True, _witness_sink=witnesses.append,
        )
        if account is None or len(witnesses) != 1:
            return None, None
        if not self.is_issued_session_witness(witnesses[0]):
            return None, None
        return account, witnesses[0]

    async def validate_session(
        self,
        session_token: str,
        ip_address: str = "unknown",
        user_agent: str = "",
        *,
        strict_errors: bool = False,
        _witness_sink: Optional[Callable[[_IssuedSessionWitness], None]] = None,
    ) -> Optional[UserAccount]:
        """Verify a signed access token against an active, tenant-owned DB session.

        The JWT signature alone never proves that its session is still active.
        Logout, password changes, refresh rotation and manual revocation all
        invalidate the associated old access token immediately at this boundary.
        """
        if not self._initialized:
            await self.initialize()

        try:
            payload = jwt.decode(
                session_token,
                self.config.jwt_secret_key,
                algorithms=[self.config.jwt_algorithm],
                audience="ai-karen-users",
                issuer="ai-karen",
            )
            user_uuid = uuid.UUID(str(payload["sub"]))
            token_tenant_id = str(payload.get("tenant_id") or "").strip()
            if not token_tenant_id or token_tenant_id == "default":
                return None
        except (jwt.InvalidTokenError, KeyError, ValueError, TypeError):
            return None

        try:
            async with self._session_scope() as db_session:
                # The user-active index bounds the lookup even when there are
                # many historic sessions; access_token is compared exactly.
                result = await db_session.execute(
                    select(AuthSession).where(
                        AuthSession.user_id == user_uuid,
                        AuthSession.access_token == session_token,
                        AuthSession.is_active,
                    ).execution_options(populate_existing=True)
                )
                db_auth_session = result.scalar_one_or_none()
                if not db_auth_session:
                    return None
                if db_auth_session.expires_in and db_auth_session.created_at:
                    refresh_expires_at = db_auth_session.created_at + timedelta(
                        seconds=db_auth_session.expires_in
                    )
                    if refresh_expires_at < datetime.utcnow():
                        return None
                if db_auth_session.device_fingerprint:
                    current_fingerprint = self._generate_device_fingerprint(
                        user_agent, ip_address
                    )
                    if db_auth_session.device_fingerprint != current_fingerprint:
                        logger.warning(
                            "Device fingerprint changed for authenticated session"
                        )
                user_result = await db_session.execute(
                    select(AuthUser).where(AuthUser.user_id == user_uuid)
                    .execution_options(populate_existing=True)
                )
                auth_user = user_result.scalar_one_or_none()
                if (
                    not auth_user
                    or not auth_user.is_active
                    or not auth_user.is_verified
                    or (getattr(auth_user, "locked_until", None) is not None
                        and auth_user.locked_until > datetime.utcnow())
                    or not auth_user.tenant_id
                    or str(auth_user.tenant_id) != token_tenant_id
                ):
                    self._user_cache.pop(str(user_uuid), None)
                    return None
                db_auth_session.last_accessed = datetime.utcnow()
                await db_session.flush()
                user = self._build_user_account(auth_user)
                self._user_cache[user.id] = user
                if _witness_sink is not None:
                    _witness_sink(self._issue_session_witness(
                        session_id=str(db_auth_session.session_token),
                        user_id=str(user_uuid),
                        tenant_id=token_tenant_id,
                        access_token_digest=hashlib.sha256(
                            session_token.encode("utf-8")
                        ).hexdigest(),
                    ))
                return user
        except Exception as exc:
            logger.error(
                "Database session validation failed; rejecting session: %s",
                type(exc).__name__,
            )
            if strict_errors:
                raise RuntimeError("Session verification unavailable") from exc
            return None

    async def revalidate_session_identity(
        self,
        *,
        session_id: str,
        user_id: str,
        tenant_id: str,
        access_token_digest: str,
    ) -> Optional[UserAccount]:
        """Revalidate an already authenticated session without exporting credentials.

        The caller must hold an ingress-issued execution witness. A session ID
        alone is not an authentication grant. Rotation invalidates its digest.
        """
        if not self._initialized:
            await self.initialize()
        try:
            session_uuid = uuid.UUID(session_id)
            user_uuid = uuid.UUID(user_id)
            if not tenant_id or tenant_id == "default":
                return None
            if len(access_token_digest) != 64:
                return None
        except (ValueError, TypeError, AttributeError):
            return None

        try:
            async with self._session_scope() as db_session:
                result = await db_session.execute(
                    select(AuthSession).where(
                        AuthSession.session_token == session_uuid,
                        AuthSession.user_id == user_uuid,
                        AuthSession.is_active,
                    ).execution_options(populate_existing=True)
                )
                row = result.scalar_one_or_none()
                if row is None or not row.access_token:
                    return None
                token = row.access_token
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
                if not secrets.compare_digest(digest, access_token_digest):
                    return None
            # Reuse the canonical token, expiry, durable session and account
            # checks. A rotation between these reads invalidates the old token.
            account = await self.validate_session(token, strict_errors=True)
            if (
                account is None
                or str(account.id) != user_id
                or str(account.tenant_id) != tenant_id
            ):
                return None
            return account
        except Exception as exc:
            logger.error(
                "Durable session identity revalidation failed: %s",
                type(exc).__name__,
            )
            raise RuntimeError("Session verification unavailable") from exc

    async def list_sessions(
        self,
        user_id: Optional[str] = None,
        *,
        active_only: bool = True,
        limit: int = 100,
        offset: int = 0,
        strict_errors: bool = False,
    ) -> List[Dict[str, Any]]:
        if not self._initialized:
            await self.initialize()
        try:
            async with self._session_scope() as session:
                query = select(AuthSession)
                if user_id:
                    try:
                        user_uuid = uuid.UUID(str(user_id))
                        query = query.where(AuthSession.user_id == user_uuid)
                    except ValueError:
                        return []
                if active_only:
                    query = query.where(AuthSession.is_active)
                query = query.limit(limit).offset(offset)
                result = await session.execute(query)
                sessions = result.scalars().all()
                return [
                    {
                        "session_token": str(s.session_token),
                        "user_id": str(s.user_id),
                        "access_token": s.access_token,
                        "refresh_token": s.refresh_token,
                        "expires_in": s.expires_in,
                        "created_at": s.created_at.isoformat() if s.created_at else None,
                        "last_accessed": s.last_accessed.isoformat() if s.last_accessed else None,
                        "ip_address": s.ip_address,
                        "user_agent": s.user_agent,
                        "device_fingerprint": s.device_fingerprint,
                        "is_active": s.is_active,
                        "invalidated_at": s.invalidated_at.isoformat() if s.invalidated_at else None,
                        "invalidation_reason": s.invalidation_reason,
                    }
                    for s in sessions
                ]
        except Exception as e:
            logger.exception("Error listing sessions")
            if strict_errors:
                raise RuntimeError("Session retrieval unavailable") from e
            return []

    async def list_account_sessions(
        self,
        user_id: str,
        tenant_id: str,
        current_access_token: str,
        *,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List only active sessions owned by this user and durable tenant.

        Consumer responses never include session credentials or device hashes.
        The supplied access token comes from the already-authenticated request,
        not from any client-selected session identifier.
        """
        if not self._initialized:
            await self.initialize()
        try:
            user_uuid = uuid.UUID(str(user_id))
            tenant_uuid = uuid.UUID(str(tenant_id))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid authenticated session scope") from exc
        if not current_access_token:
            raise ValueError("An authenticated access token is required")
        bounded_limit = max(1, min(int(limit), 50))

        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthSession)
                    .join(AuthUser, AuthSession.user_id == AuthUser.user_id)
                    .where(
                        AuthSession.user_id == user_uuid,
                        AuthUser.tenant_id == tenant_uuid,
                        AuthUser.is_active,
                        AuthSession.is_active,
                    )
                    .order_by(AuthSession.created_at.desc())
                    .limit(bounded_limit)
                )
                now = datetime.utcnow()
                entries: List[Dict[str, Any]] = []
                for row in result.scalars().all():
                    expires_at = (
                        row.created_at + timedelta(seconds=row.expires_in)
                        if row.created_at and row.expires_in
                        else None
                    )
                    if expires_at and expires_at <= now:
                        continue
                    entries.append(
                        {
                            "session_id": str(row.session_token),
                            "is_current": secrets.compare_digest(
                                str(row.access_token), current_access_token
                            ),
                            "created_at": row.created_at.isoformat()
                            if row.created_at else None,
                            "last_accessed": row.last_accessed.isoformat()
                            if row.last_accessed else None,
                            "expires_at": expires_at.isoformat()
                            if expires_at else None,
                            "ip_address": row.ip_address or None,
                            "user_agent": row.user_agent or None,
                        }
                    )
                return entries
        except Exception as exc:
            logger.error(
                "Consumer session listing failed: %s", type(exc).__name__
            )
            raise RuntimeError("Session retrieval unavailable") from exc

    async def revoke_account_session(
        self,
        user_id: str,
        tenant_id: str,
        session_id: str,
        current_access_token: str,
    ) -> bool:
        """Atomically revoke a different session belonging to the same account.

        Locked ownership checks and a committed write precede the success
        receipt. Never accept a raw access or refresh token as the target.
        """
        if not self._initialized:
            await self.initialize()
        try:
            user_uuid = uuid.UUID(str(user_id))
            tenant_uuid = uuid.UUID(str(tenant_id))
            session_uuid = uuid.UUID(str(session_id))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid session identifier or account scope") from exc
        if not current_access_token:
            raise ValueError("An authenticated access token is required")

        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthSession)
                    .join(AuthUser, AuthSession.user_id == AuthUser.user_id)
                    .where(
                        AuthSession.session_token == session_uuid,
                        AuthSession.user_id == user_uuid,
                        AuthUser.tenant_id == tenant_uuid,
                        AuthUser.is_active,
                        AuthSession.is_active,
                    )
                    .with_for_update(of=AuthSession)
                )
                target = result.scalar_one_or_none()
                if target is None:
                    return False
                if secrets.compare_digest(
                    str(target.access_token), current_access_token
                ):
                    raise ValueError(
                        "Use Sign out to terminate the current session"
                    )
                revoked_access_token = str(target.access_token)
                target.is_active = False
                target.invalidated_at = datetime.utcnow()
                target.invalidation_reason = "account_remote_revoke"
                await session.flush()
                await session.commit()

            for cached_session in self._active_sessions.values():
                if cached_session.access_token == revoked_access_token:
                    cached_session.is_active = False
            await self._emit_audit_event(
                action="auth.session.remote_revoked",
                actor_user_id=user_id,
                target_user_id=user_id,
                status="success",
                reason_code="account_remote_revoke",
                session_id=session_id,
            )
            return True
        except ValueError:
            raise
        except Exception as exc:
            logger.error(
                "Account session revocation failed: %s", type(exc).__name__
            )
            raise RuntimeError("Session revocation unavailable") from exc

    async def revoke_session(self, session_token: str, reason: str = "manual_revoke") -> bool:
        if not self._initialized:
            await self.initialize()
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthSession).where(
                        AuthSession.session_token == uuid.UUID(str(session_token))
                        if self._is_valid_uuid(session_token)
                        else AuthSession.access_token == session_token
                    )
                )
                db_session = result.scalar_one_or_none()
                if not db_session:
                    return False
                db_session.is_active = False
                db_session.invalidated_at = datetime.utcnow()
                db_session.invalidation_reason = reason
                await session.flush()
                return True
        except Exception as e:
            logger.error("Error revoking session: %s", e)
            return False

    async def revoke_all_sessions(
        self,
        user_id: str,
        reason: str = "global_revoke",
    ) -> int:
        if not self._initialized:
            await self.initialize()
        try:
            user_uuid = uuid.UUID(str(user_id))
        except ValueError:
            return 0
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthSession).where(
                        AuthSession.user_id == user_uuid,
                        AuthSession.is_active,
                    )
                )
                db_sessions = result.scalars().all()
                count = 0
                for db_session in db_sessions:
                    db_session.is_active = False
                    db_session.invalidated_at = datetime.utcnow()
                    db_session.invalidation_reason = reason
                    count += 1
                await session.flush()
                for cached_session in self._active_sessions.values():
                    if cached_session.user_id == user_id:
                        cached_session.is_active = False
                return count
        except Exception as e:
            logger.error("Error revoking all sessions: %s", e)
            return 0

    @staticmethod
    def _is_valid_uuid(value: str) -> bool:
        try:
            uuid.UUID(str(value))
            return True
        except ValueError:
            return False

    async def change_user_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
    ) -> Optional[str]:
        if not self._initialized:
            await self.initialize()
        password_error = self._validate_password(new_password)
        if password_error:
            return password_error
        if current_password == new_password:
            return "New password must be different from current password"
        try:
            user_uuid = uuid.UUID(str(user_id))
        except ValueError:
            return "Invalid user ID"
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthUser).where(AuthUser.user_id == user_uuid).with_for_update()
                )
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return "User not found"
                if not self._verify_password(current_password, auth_user.password_hash):
                    await self._emit_audit_event(
                        action="auth.password.change",
                        actor_user_id=user_id,
                        target_user_id=user_id,
                        status="denied",
                        reason_code="current_password_mismatch",
                    )
                    return "Current password is incorrect"
                auth_user.password_hash = self._hash_password(new_password)
                auth_user.updated_at = datetime.utcnow()
                sessions_result = await session.execute(
                    select(AuthSession)
                    .where(AuthSession.user_id == user_uuid, AuthSession.is_active)
                    .with_for_update()
                )
                active_sessions = sessions_result.scalars().all()
                now = datetime.utcnow()
                for db_session in active_sessions:
                    db_session.is_active = False
                    db_session.invalidated_at = now
                    db_session.invalidation_reason = "password_changed"
                await session.flush()
                # Password and every revoked session commit atomically before
                # the API reports success and clears browser credentials.
                await session.commit()
                self._user_cache.pop(user_id, None)
                for cached_session in self._active_sessions.values():
                    if cached_session.user_id == user_id:
                        cached_session.is_active = False
                await self._emit_audit_event(
                    action="auth.password.change",
                    actor_user_id=user_id,
                    target_user_id=user_id,
                    status="success",
                    reason_code="password_changed",
                    metadata={"revoked_session_count": len(active_sessions)},
                )
                return None
        except Exception as exc:
            logger.error("Password change failed for user %s: %s", user_id, exc)
            return "Password update failed"

    def _hash_password(self, password: str) -> str:
        salt = bcrypt.gensalt(rounds=self.config.bcrypt_rounds)
        return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

    def _verify_password(self, password: str, password_hash: str) -> bool:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))

    def _generate_access_token(self, user: UserAccount) -> str:
        user_type = "admin" if "admin" in user.roles or UserRole.ADMIN in user.roles else "user"
        if not user.tenant_id:
            raise ValueError("Cannot issue access token without durable tenant context")
        extra_payload = {
            "email": user.email,
            "user_type": user_type,
            # Roles are resolved into effective capabilities by canonical RBAC.
            # Never mirror role names into the authenticated permission claims.
            "permissions": [],
            "roles": user.roles,
            "tenant_id": user.tenant_id,
        }
        return self._generate_access_token_by_id(user.id, extra_payload)

    def _generate_access_token_by_id(
        self, user_id: str, extra_payload: Optional[Dict[str, Any]] = None
    ) -> str:
        now = int(time.time())
        token_id = secrets.token_urlsafe(32)
        payload = {
            "sub": user_id,
            "iat": now,
            "exp": now + (self.config.access_token_expire_minutes * 60),
            "token_id": token_id,
            "jti": token_id,
            "iss": "ai-karen",
            "aud": "ai-karen-users",
        }
        if extra_payload:
            payload.update(extra_payload)
        if "user_type" not in payload:
            payload["user_type"] = "user"
        if "permissions" not in payload:
            payload["permissions"] = []
        if "email" not in payload:
            payload["email"] = ""
        return jwt.encode(
            payload, self.config.jwt_secret_key, algorithm=self.config.jwt_algorithm
        )

    def _generate_refresh_token(self) -> str:
        return secrets.token_urlsafe(64)

    def _generate_device_fingerprint(self, user_agent: str, ip: str) -> str:
        data = f"{user_agent}:{ip}".encode()
        return hashlib.sha256(data).hexdigest()

    def _validate_email(self, email: str) -> bool:
        import re
        pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        return re.match(pattern, email) is not None

    def _validate_password(self, password: str) -> Optional[str]:
        if len(password) < self.config.password_min_length:
            return f"Password must be at least {self.config.password_min_length} characters long"
        if self.config.password_require_complexity:
            has_upper = any(c.isupper() for c in password)
            has_lower = any(c.islower() for c in password)
            has_digit = any(c.isdigit() for c in password)
            has_special = any(c in "!@#$%^&*()_+-=[]{}|;:,.<>?" for c in password)
            if not (has_upper and has_lower and has_digit and has_special):
                return "Password must contain at least one uppercase letter, one lowercase letter, one digit, and one special character"
        return None

    async def _increment_failed_login_attempts(self, user_id: str) -> None:
        try:
            try:
                user_uuid = uuid.UUID(str(user_id))
            except ValueError:
                logger.warning("Invalid user id for failed login update: %s", user_id)
                return
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser).where(AuthUser.user_id == user_uuid))
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return
                auth_user.failed_login_attempts = (auth_user.failed_login_attempts or 0) + 1
                if auth_user.failed_login_attempts >= self.config.max_failed_login_attempts:
                    auth_user.locked_until = datetime.utcnow() + timedelta(
                        minutes=self.config.account_lockout_minutes
                    )
                await session.flush()
                cached = self._user_cache.get(str(auth_user.user_id))
                if cached:
                    cached.failed_login_attempts = auth_user.failed_login_attempts
                    cached.locked_until = auth_user.locked_until
                    if cached.locked_until and cached.locked_until > datetime.utcnow():
                        cached.status = UserStatus.LOCKED
                logger.warning("Incremented failed login attempts for user %s", user_id)
        except Exception as e:
            logger.error("Failed to increment failed login attempts: %s", e)

    async def _reset_failed_login_attempts(self, user_id: str) -> None:
        try:
            try:
                user_uuid = uuid.UUID(str(user_id))
            except ValueError:
                logger.warning("Invalid user id for failed login reset: %s", user_id)
                return
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser).where(AuthUser.user_id == user_uuid))
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return
                auth_user.failed_login_attempts = 0
                auth_user.locked_until = None
                await session.flush()
                cached = self._user_cache.get(str(auth_user.user_id))
                if cached:
                    cached.failed_login_attempts = 0
                    cached.locked_until = None
                    if cached.status == UserStatus.LOCKED:
                        cached.status = UserStatus.ACTIVE
                logger.info("Reset failed login attempts for user %s", user_id)
        except Exception as e:
            logger.error("Failed to reset failed login attempts: %s", e)

    async def _lock_user_account(self, user_id: str) -> None:
        try:
            locked_until = datetime.utcnow() + timedelta(minutes=self.config.account_lockout_minutes)
            try:
                user_uuid = uuid.UUID(str(user_id))
            except ValueError:
                logger.warning("Invalid user id for lock: %s", user_id)
                return
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser).where(AuthUser.user_id == user_uuid))
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return
                auth_user.locked_until = locked_until
                await session.flush()
                cached = self._user_cache.get(str(auth_user.user_id))
                if cached:
                    cached.locked_until = locked_until
                    cached.status = UserStatus.LOCKED
                logger.warning("Locked user account %s", user_id)
        except Exception as e:
            logger.error("Failed to lock user account: %s", e)

    async def _unlock_user_account(self, user_id: str) -> None:
        try:
            try:
                user_uuid = uuid.UUID(str(user_id))
            except ValueError:
                logger.warning("Invalid user id for unlock: %s", user_id)
                return
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser).where(AuthUser.user_id == user_uuid))
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return
                auth_user.locked_until = None
                auth_user.failed_login_attempts = 0
                await session.flush()
                cached = self._user_cache.get(str(auth_user.user_id))
                if cached:
                    cached.locked_until = None
                    cached.failed_login_attempts = 0
                    cached.status = UserStatus.ACTIVE
                logger.info("Unlocked user account %s", user_id)
        except Exception as e:
            logger.error("Failed to unlock user account: %s", e)

    async def _update_last_login(self, user_id: str) -> None:
        try:
            try:
                user_uuid = uuid.UUID(str(user_id))
            except ValueError:
                logger.warning("Invalid user id for last login update: %s", user_id)
                return
            async with self._session_scope() as session:
                result = await session.execute(select(AuthUser).where(AuthUser.user_id == user_uuid))
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return
                auth_user.last_login = datetime.utcnow()
                await session.flush()
                cached = self._user_cache.get(str(auth_user.user_id))
                if cached:
                    cached.last_login = auth_user.last_login
                logger.info("Updated last login time for user %s", user_id)
        except Exception as e:
            logger.error("Failed to update last login time: %s", e)

    async def update_user_profile(
        self,
        user_id: str,
        email: Optional[str] = None,
        username: Optional[str] = None,
        full_name: Optional[str] = None,
        preferences: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[UserAccount], Optional[str]]:
        try:
            try:
                if isinstance(user_id, str) and not user_id.replace("-", "").isalnum():
                    user_uuid = None
                else:
                    user_uuid = uuid.UUID(str(user_id))
            except (ValueError, AttributeError):
                logger.warning("Invalid user id format for profile update: %s", user_id)
                user_uuid = None
            if not user_uuid:
                return None, "Invalid user ID"
            async with self._session_scope() as session:
                result = await session.execute(
                    select(AuthUser).where(AuthUser.user_id == user_uuid)
                    .with_for_update().execution_options(populate_existing=True)
                )
                auth_user = result.scalar_one_or_none()
                if not auth_user:
                    return None, "User not found"
                # Never transfer account ownership based solely on an authenticated
                # profile PUT. A different email address requires an independently
                # verified, expiring challenge delivered to the *new* mailbox.
                # The existing generic verification-token model has no target
                # address binding, so it cannot authorize this mutation.
                if email is not None and email.lower() != str(auth_user.email).lower():
                    return None, "Email change requires verified ownership"
                # Validate reserved preference keys before any profile mutation.
                updated_preferences = (
                    patch_account_preferences(auth_user.preferences, preferences)
                    if preferences is not None else None
                )
                if username is not None:
                    existing_user = await session.execute(
                        select(AuthUser).where(AuthUser.username == username, AuthUser.user_id != user_uuid)
                    )
                    if existing_user.scalar_one_or_none():
                        return None, "User with this username already exists"
                    auth_user.username = username
                if full_name is not None:
                    auth_user.full_name = full_name
                if updated_preferences is not None:
                    auth_user.preferences = updated_preferences
                    from sqlalchemy.orm.attributes import flag_modified
                    flag_modified(auth_user, "preferences")
                auth_user.updated_at = datetime.utcnow()
                await session.flush()
                await session.refresh(auth_user)
                user_account = self._build_user_account(auth_user)

            # The session scope must close before a success audit or cache write
            # can claim the canonical mutation is complete.
            self._user_cache[str(user_uuid)] = user_account
            updated_fields = [
                key
                for key, value in {
                    "email": email,
                    "username": username,
                    "full_name": full_name,
                    "preferences": preferences,
                }.items()
                if value is not None
            ]
            await self._emit_audit_event(
                action="auth.profile.updated",
                actor_user_id=user_id,
                target_user_id=user_id,
                status="success",
                metadata={"updated_fields": updated_fields},
            )
            logger.info("User profile updated for user %s", user_id)
            return user_account, None
        except Exception:
            logger.exception("Failed to update user profile for user %s", user_id)
            return None, "Account update could not be completed"

    async def _emit_audit_event(
        self,
        action: str,
        actor_user_id: Optional[str],
        target_user_id: Optional[str],
        status: str,
        reason_code: Optional[str] = None,
        session_id: Optional[str] = None,
        ip_address: str = "unknown",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        event = {
            "action": action,
            "actor_user_id": actor_user_id,
            "target_user_id": target_user_id,
            "tenant_id": None,
            "session_id": session_id,
            "status": status,
            "reason_code": reason_code,
            "ip_address": ip_address,
            "timestamp": datetime.utcnow().isoformat(),
            "metadata": metadata or {},
        }
        if target_user_id:
            try:
                target = await self.get_user_by_id(target_user_id)
                if target:
                    event["tenant_id"] = target.tenant_id
            except Exception:
                pass
        try:
            logger.info("AUTH_AUDIT %s", event)
        except Exception:
            pass

    async def update_user(
        self,
        user_id: str,
        *,
        full_name: Optional[str] = None,
        roles: Optional[List[str]] = None,
        preferences: Optional[Dict[str, Any]] = None,
        is_active: Optional[bool] = None,
        is_verified: Optional[bool] = None,
        expected_tenant_id: Optional[str] = None,
        expected_model_selection_revision: Optional[int] = None,
        account_preference_context: Optional["ChatExecutionContext"] = None,
    ) -> UserAccount:
        if expected_model_selection_revision is not None and (
            not expected_tenant_id or preferences is None or account_preference_context is None
            or any(value is not None for value in (full_name, roles, is_active, is_verified))
        ):
            raise ValueError("Model preference mutation requires its own account-scoped patch")
        try:
            user_uuid = uuid.UUID(str(user_id))
        except ValueError as exc:
            raise ValueError("Invalid user ID") from exc
        async with self._session_scope() as session:
            result = await session.execute(
                select(AuthUser).where(AuthUser.user_id == user_uuid)
                .with_for_update().execution_options(populate_existing=True)
            )
            auth_user = result.scalar_one_or_none()
            if not auth_user:
                if expected_tenant_id is not None:
                    raise AccountPreferenceScopeError("Account scope changed")
                raise ValueError("User not found")
            if expected_tenant_id is not None and (
                str(auth_user.tenant_id) != expected_tenant_id
                or not auth_user.is_active
                or not auth_user.is_verified
                or (auth_user.locked_until is not None and auth_user.locked_until > datetime.utcnow())
            ):
                raise AccountPreferenceScopeError("Account scope changed")
            if expected_model_selection_revision is not None:
                # Reuse the exact authenticated-session fence used by the
                # Expression catalog. Account -> session lock order matches
                # revocation/password changes; no inference grant is created.
                from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

                if not isinstance(account_preference_context, ChatExecutionContext):
                    raise AccountPreferenceScopeError("Account scope changed")
                try:
                    principal = account_preference_context.require_authenticated_user()
                    if (
                        str(principal.user_id) != str(user_uuid)
                        or str(principal.tenant_id) != expected_tenant_id
                    ):
                        raise PermissionError("Account scope changed")
                    await account_preference_context.revalidate_runtime_attachment_session(
                        db_session=session,
                    )
                except PermissionError as exc:
                    raise AccountPreferenceScopeError("Account session changed") from exc
                tenant = (await session.execute(
                    select(Tenant.id).where(
                        Tenant.id == auth_user.tenant_id, Tenant.is_active.is_(True),
                    ).with_for_update(read=True)
                )).scalar_one_or_none()
                if tenant is None:
                    raise AccountPreferenceScopeError("Account tenant unavailable")
            updated_preferences = (
                patch_account_preferences(
                    auth_user.preferences, preferences,
                    expected_model_selection_revision=expected_model_selection_revision,
                )
                if preferences is not None else None
            )
            if full_name is not None:
                auth_user.full_name = full_name
            if roles is not None:
                auth_user.roles = [
                    role.value if isinstance(role, UserRole) else str(role) for role in roles
                ]
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(auth_user, "roles")
            if updated_preferences is not None:
                auth_user.preferences = updated_preferences
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(auth_user, "preferences")
            if is_active is not None:
                auth_user.is_active = is_active
            if is_verified is not None:
                auth_user.is_verified = is_verified
            auth_user.updated_at = datetime.utcnow()
            await session.flush()
            await session.refresh(auth_user)
            user_account = self._build_user_account(auth_user)
        self._user_cache[str(user_uuid)] = user_account
        await self._emit_audit_event(
            action="auth.user.updated",
            actor_user_id=None,
            target_user_id=user_id,
            status="success",
            metadata={
                "updated_fields": [
                    k
                    for k, v in {
                        "full_name": full_name,
                        "roles": roles,
                        "preferences": preferences,
                        "is_active": is_active,
                        "is_verified": is_verified,
                    }.items()
                    if v is not None
                ]
            },
        )
        return user_account

    async def set_user_status(
        self,
        user_id: str,
        is_active: bool,
        *,
        reason: Optional[str] = None,
    ) -> UserAccount:
        user = await self.update_user(user_id, is_active=is_active)
        if not is_active:
            await self.revoke_all_sessions(user_id, reason=reason or "account_disabled")
        await self._emit_audit_event(
            action="auth.account.status_changed",
            actor_user_id=None,
            target_user_id=user_id,
            status="success",
            reason_code=reason,
            metadata={"is_active": is_active},
        )
        return user

    async def set_user_roles(
        self,
        user_id: str,
        roles: List[str],
        *,
        reason: Optional[str] = None,
    ) -> UserAccount:
        user = await self.update_user(user_id, roles=roles)
        await self._emit_audit_event(
            action="auth.role.assigned",
            actor_user_id=None,
            target_user_id=user_id,
            status="success",
            reason_code=reason,
            metadata={"roles": roles},
        )
        return user

    async def update_user_preferences(
        self,
        user_id: str,
        preferences: Dict[str, Any],
        *,
        merge: bool = True,
        expected_tenant_id: Optional[str] = None,
        expected_model_selection_revision: Optional[int] = None,
        account_preference_context: Optional["ChatExecutionContext"] = None,
    ) -> UserAccount:
        # Both historical merge modes ultimately patched the record. Preserve
        # that contract, but never merge an unlocked pre-read snapshot.
        if expected_model_selection_revision is None and expected_tenant_id is None:
            user = await self.update_user(user_id, preferences=preferences)
        else:
            user = await self.update_user(
                user_id, preferences=preferences,
                expected_tenant_id=expected_tenant_id,
                expected_model_selection_revision=expected_model_selection_revision,
                account_preference_context=account_preference_context,
            )
        await self._emit_audit_event(
            action="auth.user.updated",
            actor_user_id=None,
            target_user_id=user_id,
            status="success",
            metadata={"preferences_updated": list(preferences.keys())},
        )
        return user

    async def health_check(self) -> bool:
        """Require canonical initialization state and a live database connection."""
        if not self._initialized or not self._tables_ensured:
            return False
        try:
            async with self._session_scope() as session:
                await session.execute(text("SELECT 1"))

            test_user_id = "test_user"
            token = self._generate_access_token_by_id(test_user_id)
            payload = jwt.decode(
                token,
                self.config.jwt_secret_key,
                algorithms=[self.config.jwt_algorithm],
                options={"verify_aud": False},
            )
            return payload.get("sub") == test_user_id
        except Exception as e:
            logger.error("Authentication Service health check failed: %s", e)
            return False

    async def get_auth_stats(self) -> Dict[str, Any]:
        """Return authoritative auth statistics through the canonical session scope."""
        try:
            async with self._session_scope() as session:
                result = await session.execute(select(func.count()).select_from(AuthUser))
                total_users = result.scalar() or 0
                result = await session.execute(
                    select(func.count()).select_from(AuthUser).where(AuthUser.is_active)
                )
                active_users = result.scalar() or 0
                result = await session.execute(
                    select(func.count()).select_from(AuthSession)
                )
                total_sessions = result.scalar() or 0
                result = await session.execute(
                    select(func.count())
                    .select_from(AuthSession)
                    .where(
                        AuthSession.is_active,
                        AuthSession.last_used >= text("NOW() - INTERVAL '24 hours'"),
                    )
                )
                active_sessions = result.scalar() or 0
            return {
                "total_users": total_users,
                "active_users": active_users,
                "total_sessions": total_sessions,
                "active_sessions": active_sessions,
                "service_status": "running" if self._initialized else "stopped",
            }
        except Exception:
            logger.exception("Failed to get auth statistics")
            return {
                "total_users": 0,
                "active_users": 0,
                "total_sessions": 0,
                "active_sessions": 0,
                "service_status": "error",
                "error": "Database session not available",
            }

    async def is_first_run(self) -> bool:
        """Read durable bootstrap state using the caller's request-scoped session."""
        try:
            async with self._session_scope() as session:
                result = await session.execute(
                    select(func.count()).select_from(AuthUser)
                )
                return (result.scalar() or 0) == 0
        except Exception as exc:
            logger.exception("Failed to determine first-run status")
            raise RuntimeError("First-run state unavailable") from exc

    async def create_first_admin(
        self, email: str, password: str, full_name: str
    ) -> UserAccount:
        """Atomically create the installation tenant and first admin user.

        A PostgreSQL transaction-scoped advisory lock serializes bootstrap
        across processes and workers. Tenant creation/resolution, the user-count
        check, and first-admin creation all occur in the caller's transaction.
        """
        async with self._session_scope() as session:
            context_token = _db_session_ctx.set(session)
            try:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_key)"),
                    {"lock_key": _FIRST_ADMIN_BOOTSTRAP_LOCK_KEY},
                )
                result = await session.execute(select(func.count()).select_from(AuthUser))
                if (result.scalar() or 0) != 0:
                    raise ValueError("First-run setup has already been completed")

                tenant_slug = os.getenv("KARI_FIRST_RUN_TENANT_SLUG", "installation").strip()
                tenant_name = os.getenv("KARI_FIRST_RUN_TENANT_NAME", "AI KAREN").strip()
                if not tenant_slug or not tenant_name:
                    raise ValueError("First-run tenant configuration is invalid")

                tenant_result = await session.execute(
                    select(Tenant).where(Tenant.slug == tenant_slug).with_for_update()
                )
                tenant = tenant_result.scalar_one_or_none()
                if tenant is None:
                    tenant = Tenant(
                        name=tenant_name,
                        slug=tenant_slug,
                        subscription_tier="basic",
                        settings={"bootstrap": True},
                        is_active=True,
                    )
                    session.add(tenant)
                    await session.flush()
                elif not tenant.is_active:
                    raise ValueError("First-run tenant is inactive")

                user, error = await self.create_user(
                    email=email,
                    password=password,
                    full_name=full_name,
                    tenant_id=str(tenant.id),
                    roles=[UserRole.ADMIN, UserRole.USER],
                    is_verified=True,
                )
                if not user:
                    raise ValueError(f"Failed to create first admin user: {error}")
                if user.tenant_id != str(tenant.id):
                    raise RuntimeError("First admin tenant assignment failed")

                await self._emit_audit_event(
                    action="auth.first_admin.created",
                    actor_user_id=user.id,
                    target_user_id=user.id,
                    status="success",
                    metadata={"tenant_id": str(tenant.id), "tenant_slug": tenant.slug},
                )
                logger.info(
                    "First admin user created for tenant %s: %s", tenant.id, email
                )
                return user
            finally:
                _db_session_ctx.reset(context_token)

    async def start(self) -> None:
        if not self._initialized:
            await self.initialize()
        logger.info("Authentication Service started successfully")

    async def stop(self) -> None:
        if not self._initialized:
            return
        self._active_sessions.clear()
        self._user_cache.clear()
        self._tables_ensured = False
        self._initialized = False
        logger.info("Authentication Service stopped successfully")
