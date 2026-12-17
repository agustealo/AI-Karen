"""Tenant-scoped Identity Vault runtime service.

The service owns vault data operations and audit emission. API DTOs live in
``database.models.identity_vault``; ORM mappings live in
``database.identity_vault_schema``; schema evolution is migration-owned.
Provider token exchange/refresh remains provider-adapter owned and is never
simulated by this service.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Optional

if TYPE_CHECKING:
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan, ExecutionBudgetMeter

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.security.encryption_utils import encrypt_data
from ai_karen_engine.core.security.encryption_utils import decrypt_data
from ai_karen_engine.core.services.base import BaseService, ServiceConfig, ServiceStatus
from ai_karen_engine.database.client import MultiTenantPostgresClient
from ai_karen_engine.database.identity_vault_schema import (
    AccountSession,
    AuthGrant,
    Credential,
    CredentialAuditEvent,
    CredentialBinding,
    CredentialSecret,
    ExternalAccount,
    LoginAttempt,
    PluginCredentialSlot,
    ProviderDefinition,
    TokenLease,
)
from ai_karen_engine.database.models.identity_vault import (
    AccountCapability,
    AccountCapabilityDiscovery,
    AccountSessionCreate,
    AuditEventType,
    AuthGrantCreate,
    CredentialBindingCreate,
    CredentialCreate,
    CredentialHealthStatus,
    CredentialSecretCreate,
    CredentialStatus,
    CredentialUpdate,
    ExternalAccountCreate,
    ExternalAccountUpdate,
    LoginAttemptCreate,
    LoginStatus,
    ProviderDefinitionCreate,
    ProviderDefinitionUpdate,
    ProviderType,
    TokenLeaseCreate,
    TokenRotationResult,
    calculate_health_score,
    is_token_expired,
)

logger = get_logger(__name__)


class IdentityVaultConfig(ServiceConfig):
    name: str = "identity_vault_service"
    version: str = "1.1.0"
    rate_limit_per_minute: int = 60
    audit_retention_days: int = 365


class PluginCredentialConflict(RuntimeError):
    """The plugin credential slot has changed since it was read."""


class PluginCredentialDenied(PermissionError):
    """Plugin secret scope is invalid or no longer authorized."""


@dataclass(frozen=True, slots=True)
class ChannelCredentialSnapshot:
    """Internal audited Vault observation, not an execution grant or provider receipt."""

    version: str = field(repr=False)
    secrets: Mapping[str, str] = field(repr=False, compare=False)


class CredentialVaultService(BaseService):
    """Canonical tenant-scoped runtime for credentials and external accounts."""

    _OWNED_MODEL_CREDENTIAL_TYPE = "model_api_key"

    _REQUIRED_TABLES = {
        "identity_providers",
        "credentials",
        "credential_secrets",
        "external_accounts",
        "credential_bindings",
        "account_sessions",
        "auth_grants",
        "token_leases",
        "login_attempts",
        "credential_audit_events",
    }
    _TENANT_TABLES = _REQUIRED_TABLES - {"credential_audit_events"}

    def __init__(self, config: Optional[IdentityVaultConfig] = None):
        super().__init__(config or IdentityVaultConfig())
        self._initialized = False
        self._db_session: Optional[AsyncSession] = None
        self._db_client: Optional[MultiTenantPostgresClient] = None
        self._rate_limits: Dict[str, List[datetime]] = {}

    def set_db_session(self, session: AsyncSession) -> None:
        """Inject a session for tests or an explicitly managed transaction."""
        self._db_session = session

    def _get_db_client(self) -> MultiTenantPostgresClient:
        if self._db_client is None:
            self._db_client = MultiTenantPostgresClient()
        return self._db_client

    @asynccontextmanager
    async def _session_scope(self) -> AsyncGenerator[AsyncSession, None]:
        if self._db_session is not None:
            yield self._db_session
            return
        async with self._get_db_client().get_async_session() as session:
            yield session

    async def initialize(self) -> None:
        if self._initialized:
            return
        await self._verify_schema()
        self._initialized = True
        self._status = ServiceStatus.READY
        logger.info("Identity Vault migration-owned schema verified")

    async def start(self) -> None:
        if not self._initialized:
            await self.initialize()
        self._status = ServiceStatus.RUNNING

    async def stop(self) -> None:
        self._status = ServiceStatus.STOPPED

    async def health_check(self) -> bool:
        try:
            async with self._session_scope() as session:
                await session.execute(text("SELECT 1"))
            return True
        except Exception as exc:
            logger.warning("Identity Vault health check failed: %s", exc)
            return False

    async def _verify_schema(self) -> None:
        async with self._session_scope() as session:
            tables_result = await session.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = ANY(:tables)"
                ),
                {"tables": sorted(self._REQUIRED_TABLES)},
            )
            present_tables = {str(row[0]) for row in tables_result.fetchall()}
            missing_tables = self._REQUIRED_TABLES - present_tables
            if missing_tables:
                raise RuntimeError(
                    "Missing migration-owned Identity Vault tables: "
                    + ", ".join(sorted(missing_tables))
                )

            columns_result = await session.execute(
                text(
                    "SELECT table_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND column_name = 'tenant_id' "
                    "AND table_name = ANY(:tables)"
                ),
                {"tables": sorted(self._TENANT_TABLES)},
            )
            tenant_tables = {str(row[0]) for row in columns_result.fetchall()}
            missing_tenant_columns = self._TENANT_TABLES - tenant_tables
            if missing_tenant_columns:
                raise RuntimeError(
                    "Identity Vault tenant migration is incomplete for: "
                    + ", ".join(sorted(missing_tenant_columns))
                )

    @staticmethod
    def _tenant_query(model: Any, tenant_id: uuid.UUID):
        if tenant_id is None:
            raise ValueError("tenant_id is required")
        return select(model).where(model.tenant_id == tenant_id)

    @staticmethod
    def _require_credential_owner(user_id: str) -> str:
        """Reject missing or ambiguous consumer owner identifiers."""
        if (
            not isinstance(user_id, str)
            or not user_id
            or user_id != user_id.strip()
            or len(user_id) > 255
        ):
            raise ValueError("A valid credential owner user_id is required")
        return user_id

    @classmethod
    def _credential_owner_clauses(
        cls, owner_user_id: Optional[str]
    ) -> tuple[Any, ...]:
        """Add creator fencing without replacing the tenant query authority."""
        if owner_user_id is None:
            return ()
        return (
            Credential.created_by == cls._require_credential_owner(owner_user_id),
            Credential.credential_type == cls._OWNED_MODEL_CREDENTIAL_TYPE,
        )

    @classmethod
    def _require_matching_credential_actor(
        cls, user_id: str, owner_user_id: Optional[str]
    ) -> tuple[Any, ...]:
        clauses = cls._credential_owner_clauses(owner_user_id)
        if owner_user_id is not None and user_id != owner_user_id:
            raise PermissionError("Credential owner does not match the actor")
        return clauses

    @staticmethod
    def _enum_value(value: Any) -> Any:
        return getattr(value, "value", value)

    @staticmethod
    def _token_digest(value: str) -> str:
        if not value:
            raise ValueError("token value is required")
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    async def _check_rate_limit(self, tenant_id: uuid.UUID, user_id: str, operation: str) -> None:
        now = datetime.utcnow()
        key = f"{tenant_id}:{user_id}:{operation}"
        recent = [stamp for stamp in self._rate_limits.get(key, []) if now - stamp < timedelta(minutes=1)]
        if len(recent) >= self.config.rate_limit_per_minute:
            raise RuntimeError("Rate limit exceeded")
        recent.append(now)
        self._rate_limits[key] = recent

    async def _audit(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: str,
        event_type: AuditEventType,
        action: str,
        resource_type: str,
        resource_id: Optional[str] = None,
        credential_id: Optional[uuid.UUID] = None,
        account_id: Optional[uuid.UUID] = None,
        provider_id: Optional[uuid.UUID] = None,
        correlation_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        safe_metadata = self._redact_sensitive_data(metadata or {})
        session.add(
            CredentialAuditEvent(
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=credential_id,
                account_id=account_id,
                provider_id=provider_id,
                event_type=event_type.value,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                correlation_id=correlation_id,
                audit_metadata=safe_metadata,
            )
        )

    @classmethod
    def _redact_sensitive_data(cls, data: Dict[str, Any]) -> Dict[str, Any]:
        sensitive = {
            "password",
            "api_key",
            "access_token",
            "refresh_token",
            "authorization_code",
            "client_secret",
            "private_key",
            "secret",
            "token",
            "key",
        }
        redacted: Dict[str, Any] = {}
        for key, value in data.items():
            redacted[key] = "***REDACTED***" if any(part in key.lower() for part in sensitive) else value
        return redacted

    async def _tenant_entity(
        self,
        session: AsyncSession,
        model: Any,
        tenant_id: uuid.UUID,
        *clauses: Any,
        for_update: bool = False,
    ) -> Any:
        """Read a tenant entity, locking its row for mutable operations.

        The optional PostgreSQL row lock is shared by credential mutations
        and personal model-key access. It is deliberately opt-in so metadata
        lookups do not acquire write locks or alter existing read contracts.
        """
        query = self._tenant_query(model, tenant_id)
        if clauses:
            query = query.where(*clauses)
        if for_update:
            query = query.with_for_update(of=model)
        result = await session.execute(query)
        return result.scalar_one_or_none()

    async def create_provider(
        self, provider_data: ProviderDefinitionCreate, tenant_id: uuid.UUID, user_id: str
    ) -> ProviderDefinition:
        await self._check_rate_limit(tenant_id, user_id, "provider_create")
        async with self._session_scope() as session:
            provider = ProviderDefinition(
                tenant_id=tenant_id,
                provider_id=provider_data.provider_id,
                display_name=provider_data.display_name,
                description=provider_data.description,
                provider_type=self._enum_value(provider_data.provider_type),
                config=provider_data.config,
                icon_url=provider_data.icon_url,
                website_url=provider_data.website_url,
                supported_capabilities=provider_data.supported_capabilities,
                enabled=provider_data.enabled,
                is_system=provider_data.is_system,
            )
            session.add(provider)
            await session.flush()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.CREATED,
                action="provider_creation",
                resource_type="provider",
                resource_id=str(provider.id),
                provider_id=provider.id,
            )
            await session.commit()
            return provider

    async def get_provider(self, provider_id: str, tenant_id: uuid.UUID) -> Optional[ProviderDefinition]:
        async with self._session_scope() as session:
            return await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.provider_id == provider_id
            )

    async def list_providers(
        self, tenant_id: uuid.UUID, enabled_only: bool = False, limit: int = 100, offset: int = 0
    ) -> List[ProviderDefinition]:
        async with self._session_scope() as session:
            query = self._tenant_query(ProviderDefinition, tenant_id)
            if enabled_only:
                query = query.where(ProviderDefinition.enabled.is_(True))
            result = await session.execute(query.limit(limit).offset(offset))
            return list(result.scalars().all())

    async def update_provider(
        self,
        provider_id: str,
        update_data: ProviderDefinitionUpdate,
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Optional[ProviderDefinition]:
        async with self._session_scope() as session:
            provider = await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.provider_id == provider_id
            )
            if provider is None:
                return None
            patch = update_data.model_dump(exclude_unset=True)
            for field, value in patch.items():
                setattr(provider, field, self._enum_value(value))
            provider.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.UPDATED,
                action="provider_update",
                resource_type="provider",
                resource_id=str(provider.id),
                provider_id=provider.id,
                metadata={"updated_fields": sorted(patch)},
            )
            await session.commit()
            return provider

    async def delete_provider(
        self, provider_id: str, tenant_id: uuid.UUID, user_id: str
    ) -> bool:
        async with self._session_scope() as session:
            provider = await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.provider_id == provider_id
            )
            if provider is None or provider.is_system:
                return False
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.DELETED,
                action="provider_deletion",
                resource_type="provider",
                resource_id=str(provider.id),
                provider_id=provider.id,
            )
            await session.delete(provider)
            await session.commit()
            return True

    async def create_credential(
        self,
        credential_data: CredentialCreate,
        secrets: List[CredentialSecretCreate],
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Credential:
        if (
            credential_data.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE
            and "personal_model_chat_consent" in credential_data.credential_metadata
        ):
            raise PermissionError("Personal model chat consent requires owner confirmation")
        await self._check_rate_limit(tenant_id, user_id, "credential_create")
        async with self._session_scope() as session:
            provider = await self._tenant_entity(
                session,
                ProviderDefinition,
                tenant_id,
                ProviderDefinition.id == credential_data.provider_id,
            )
            if provider is None:
                raise ValueError("Provider not found in tenant")
            credential = Credential(
                tenant_id=tenant_id,
                name=credential_data.name,
                description=credential_data.description,
                provider_id=credential_data.provider_id,
                credential_type=credential_data.credential_type,
                credential_metadata=credential_data.credential_metadata,
                masked_hint=credential_data.masked_hint,
                expires_at=credential_data.expires_at,
                rotation_interval_hours=credential_data.rotation_interval_hours,
                created_by=user_id,
            )
            session.add(credential)
            await session.flush()
            for secret_data in secrets:
                encrypted = encrypt_data(secret_data.encrypted_value).decode("ascii")
                session.add(
                    CredentialSecret(
                        tenant_id=tenant_id,
                        credential_id=credential.id,
                        secret_type=secret_data.secret_type,
                        encrypted_value=encrypted,
                        secret_metadata=secret_data.secret_metadata,
                    )
                )
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.CREATED,
                action="credential_creation",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                provider_id=provider.id,
            )
            await session.commit()
            return credential

    async def resolve_channel_secrets(
        self, *,
        tenant_id: uuid.UUID,
        actor_user_id: str,
        installation_id: str,
        credential_handle: str,
        required_secret_types: frozenset[str],
        correlation_id: str | None = None,
    ) -> Dict[str, str]:
        """Compatibility projection of the canonical audited channel snapshot."""
        snapshot = await self.resolve_channel_credential_snapshot(
            tenant_id=tenant_id, actor_user_id=actor_user_id,
            installation_id=installation_id, credential_handle=credential_handle,
            required_secret_types=required_secret_types, correlation_id=correlation_id,
        )
        return dict(snapshot.secrets)

    async def resolve_channel_credential_snapshot(
        self, *,
        tenant_id: uuid.UUID,
        actor_user_id: str,
        installation_id: str,
        credential_handle: str,
        required_secret_types: frozenset[str],
        correlation_id: str | None = None,
    ) -> ChannelCredentialSnapshot:
        """Internal host-only read of a coherent, audited encrypted bundle generation.

        The caller must already have authorized host scope. The version is an
        opaque equality identifier of persisted Vault evidence, not a secret,
        provider identity, authorization grant or webhook registration proof.
        Never expose either field through an HTTP response or a plugin hook.
        Re-encryption or metadata updates conservatively invalidate continuity.
        """
        try:
            tenant_uuid = uuid.UUID(str(tenant_id))
            prefix = "vault://"
            if (
                not isinstance(credential_handle, str)
                or not credential_handle.startswith(prefix)
            ):
                raise ValueError("Invalid reference")
            resource_id = uuid.UUID(credential_handle[len(prefix):])
            if credential_handle != prefix + str(resource_id):
                raise ValueError("Noncanonical reference")
        except (ValueError, TypeError, AttributeError):
            raise PermissionError("Channel credential reference denied") from None

        if (
            not isinstance(actor_user_id, str) or not actor_user_id.strip()
            or not isinstance(installation_id, str) or not installation_id.strip()
            or not isinstance(required_secret_types, frozenset)
            or not required_secret_types
            or len(required_secret_types) > 8
            or any(
                not isinstance(kind, str) or not kind
                or len(kind) > 50
                or not kind.replace("_", "").isalnum()
                for kind in required_secret_types
            )
        ):
            raise PermissionError("Channel credential scope denied")

        async with self._session_scope() as session:
            statement = (
                self._tenant_query(Credential, tenant_uuid)
                .join(
                    ProviderDefinition,
                    Credential.provider_id == ProviderDefinition.id,
                )
                .add_columns(ProviderDefinition)
                .options(selectinload(Credential.secrets))
                .execution_options(populate_existing=True)
                .where(
                    Credential.id == resource_id,
                    Credential.tenant_id == tenant_uuid,
                    ProviderDefinition.tenant_id == tenant_uuid,
                    ProviderDefinition.provider_id == installation_id,
                    ProviderDefinition.enabled.is_(True),
                    Credential.status == CredentialStatus.ACTIVE.value,
                    or_(
                        Credential.expires_at.is_(None),
                        Credential.expires_at > datetime.now(timezone.utc),
                    ),
                )
                # All canonical credential mutations lock the parent before
                # editing secrets/status. Lock the provider as well, following
                # the existing personal model-key read contract.
                .with_for_update(of=(Credential, ProviderDefinition))
            )
            row = (await session.execute(statement)).one_or_none()
            if row is None:
                raise PermissionError("Channel credential unavailable")
            credential, provider = row
            # The initial SQL filter may have waited on a lock. Recheck expiry
            # and scope against fresh ORM state before exposing any material.
            if (
                credential.id != resource_id
                or credential.tenant_id != tenant_uuid
                or credential.provider_id != provider.id
                or provider.tenant_id != tenant_uuid
                or provider.provider_id != installation_id
                or provider.enabled is not True
                or credential.status != CredentialStatus.ACTIVE.value
                or (
                    credential.expires_at is not None
                    and (
                        not isinstance(credential.expires_at, datetime)
                        or credential.expires_at.utcoffset() is None
                        or credential.expires_at <= datetime.now(timezone.utc)
                    )
                )
            ):
                raise PermissionError("Channel credential unavailable")

            encrypted: Dict[str, str] = {}
            secret_versions: dict[str, tuple[str, str]] = {}
            for secret in credential.secrets:
                kind = secret.secret_type
                if kind not in required_secret_types:
                    continue
                if (
                    secret.tenant_id != tenant_uuid
                    or secret.credential_id != credential.id
                    or not isinstance(secret.id, uuid.UUID)
                    or kind in encrypted
                    or not isinstance(secret.encrypted_value, str)
                    or not secret.encrypted_value
                ):
                    raise PermissionError("Channel credential unavailable")
                encrypted[kind] = secret.encrypted_value
                secret_versions[kind] = (
                    str(secret.id), hashlib.sha256(
                        secret.encrypted_value.encode("utf-8")
                    ).hexdigest(),
                )
            if set(encrypted) != required_secret_types:
                raise PermissionError("Channel credential unavailable")

            # Decryption and audit both happen inside the Vault, before any
            # plaintext leaves this privileged call. No decrypted values enter
            # traces, result receipts, log messages, or audit metadata.
            try:
                plaintext = {
                    kind: decrypt_data(value.encode("ascii"))
                    for kind, value in encrypted.items()
                }
            except Exception:
                raise PermissionError("Channel credential unavailable") from None
            if any(not isinstance(value, str) or not value for value in plaintext.values()):
                raise PermissionError("Channel credential unavailable")

            # These timestamps are existing durable mutation markers, not
            # caller-controlled credential metadata. Require canonical aware
            # values; normalize to UTC for equality across processes.
            versions = (credential.updated_at, provider.updated_at)
            if any(
                not isinstance(stamp, datetime) or stamp.utcoffset() is None
                for stamp in versions
            ):
                raise PermissionError("Channel credential version unavailable")
            version_payload = json.dumps(
                [
                    "channel-credential-v1", str(tenant_uuid), installation_id,
                    str(resource_id), str(provider.id),
                    [stamp.astimezone(timezone.utc).isoformat() for stamp in versions],
                    sorted(secret_versions.items()),
                ],
                ensure_ascii=True, separators=(",", ":"),
            ).encode("ascii")
            version = "v1:" + hashlib.sha256(version_payload).hexdigest()

            await self._audit(
                session,
                tenant_id=tenant_uuid,
                user_id=actor_user_id,
                event_type=AuditEventType.ACCESS,
                action="channel_credential_resolved",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                provider_id=credential.provider_id,
                correlation_id=correlation_id,
                metadata={
                    "installation_id": installation_id,
                    "secret_types": sorted(required_secret_types),
                },
            )
            # Audit must be durable BEFORE credentials are made available to
            # the transport. A persistence failure denies the operation.
            await session.commit()
            return ChannelCredentialSnapshot(
                version=version, secrets=MappingProxyType(plaintext),
            )

    @staticmethod
    def _plugin_secret_scope(
        tenant_id: uuid.UUID,
        plugin_id: str,
        field_key: str | None = None,
    ) -> uuid.UUID:
        """Validate bounded, canonical scope before any database or vault access."""
        try:
            tenant = uuid.UUID(str(tenant_id))
        except (ValueError, TypeError, AttributeError):
            raise PluginCredentialDenied("Plugin credential tenant is required") from None
        pattern = r"[A-Za-z0-9][A-Za-z0-9_-]{0,49}"
        if not isinstance(plugin_id, str) or re.fullmatch(pattern, plugin_id) is None:
            raise PluginCredentialDenied("Invalid plugin identifier")
        if field_key is not None and (
            not isinstance(field_key, str)
            or re.fullmatch(pattern, field_key) is None
        ):
            raise PluginCredentialDenied("Invalid plugin credential field")
        return tenant

    @staticmethod
    async def _plugin_tenant_scope(session: AsyncSession, tenant_id: uuid.UUID) -> None:
        await session.execute(
            text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id)},
        )

    @staticmethod
    def _plugin_vault_provider_id(plugin_id: str) -> str:
        return "plugin:" + plugin_id

    async def _get_plugin_credential_provider(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        plugin_id: str,
        *,
        provision: bool,
    ) -> ProviderDefinition | None:
        canonical_id = self._plugin_vault_provider_id(plugin_id)
        marker = {"managed_for": "plugin_credentials", "plugin_id": plugin_id}
        if provision:
            # Stable provider namespace and unique tenant/provider index from
            # Identity Vault migration 8. ON CONFLICT serializes concurrent
            # first-time enrollment without creating an alternate vault owner.
            await session.execute(
                text(
                    "INSERT INTO public.identity_providers "
                    "(id, tenant_id, provider_id, display_name, provider_type, "
                    "config, supported_capabilities, enabled, is_system) "
                    "VALUES (CAST(:id AS uuid), CAST(:tenant_id AS uuid), "
                    ":provider_id, :display_name, 'api_key', "
                    "CAST(:config AS json), '[]'::json, true, true) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": str(tenant_id),
                    "provider_id": canonical_id,
                    "display_name": plugin_id + " plugin credentials",
                    "config": json.dumps(marker, separators=(",", ":")),
                },
            )
        query = self._tenant_query(ProviderDefinition, tenant_id).where(
            ProviderDefinition.provider_id == canonical_id,
        )
        if provision:
            query = query.with_for_update()
        provider = (await session.execute(query)).scalar_one_or_none()
        if provider is None:
            return None
        if (
            provider.tenant_id != tenant_id
            or not provider.enabled
            or not provider.is_system
            or provider.provider_type != "api_key"
            or provider.config != marker
        ):
            raise PluginCredentialDenied("Plugin credential provider scope denied")
        return provider

    @staticmethod
    def _plugin_secret_receipt(
        *, status: str, revision: int,
    ) -> Dict[str, Any]:
        return {
            "configured": status == CredentialStatus.ACTIVE.value,
            "status": status,
            "revision": revision,
        }

    @staticmethod
    def _plugin_effective_credential_status(
        *, status: str, expires_at: datetime | None, secret_count: int
    ) -> str:
        """Project credential usability, including expiry, without disclosing secrets."""
        if status != CredentialStatus.ACTIVE.value:
            return status
        if expires_at is not None:
            if (
                not isinstance(expires_at, datetime)
                or expires_at.tzinfo is None
                or expires_at.utcoffset() is None
                or expires_at <= datetime.now(timezone.utc)
            ):
                return "expired"
        return CredentialStatus.ACTIVE.value if secret_count == 1 else "unavailable"

    async def list_plugin_credential_status(
        self,
        *,
        tenant_id: uuid.UUID,
        plugin_id: str,
        field_keys: frozenset[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Return status and revision only. Never load/decrypt a credential value."""
        tenant = self._plugin_secret_scope(tenant_id, plugin_id)
        if not field_keys or len(field_keys) > 64:
            raise PluginCredentialDenied("Plugin credential manifest scope denied")
        for key in field_keys:
            self._plugin_secret_scope(tenant, plugin_id, key)
        result = {
            key: self._plugin_secret_receipt(status="missing", revision=0)
            for key in sorted(field_keys)
        }
        async with self._session_scope() as session:
            await self._plugin_tenant_scope(session, tenant)
            rows = (await session.execute(
                self._tenant_query(PluginCredentialSlot, tenant)
                .join(
                    Credential,
                    Credential.id == PluginCredentialSlot.credential_id,
                )
                .add_columns(Credential)
                .where(
                    PluginCredentialSlot.tenant_id == tenant,
                    PluginCredentialSlot.plugin_id == plugin_id,
                    PluginCredentialSlot.field_key.in_(field_keys),
                    Credential.tenant_id == tenant,
                )
            )).all()
            for slot, credential in rows:
                if (
                    credential.credential_metadata != {
                        "managed_for": "plugin_credentials",
                        "plugin_id": plugin_id,
                        "field_key": slot.field_key,
                    }
                ):
                    raise PluginCredentialDenied("Plugin credential binding integrity denied")
                provider = await self._get_plugin_credential_provider(
                    session, tenant, plugin_id, provision=False
                )
                if provider is None or credential.provider_id != provider.id:
                    raise PluginCredentialDenied("Plugin credential binding integrity denied")
                # Expired credentials cannot satisfy plugin execution readiness.
                # Do not inspect secret contents; count only the scoped binding.
                secret_count = 0
                if credential.status == CredentialStatus.ACTIVE.value and (
                    credential.expires_at is None
                    or (
                        isinstance(credential.expires_at, datetime)
                        and credential.expires_at.tzinfo is not None
                        and credential.expires_at.utcoffset() is not None
                        and credential.expires_at > datetime.now(timezone.utc)
                    )
                ):
                    count = await session.execute(
                        text(
                            "SELECT count(*) FROM public.credential_secrets "
                            "WHERE tenant_id = CAST(:tenant AS uuid) "
                            "AND credential_id = CAST(:credential_id AS uuid) "
                            "AND secret_type = :field_key"
                        ),
                        {
                            "tenant": str(tenant),
                            "credential_id": str(credential.id),
                            "field_key": slot.field_key,
                        },
                    )
                    secret_count = count.scalar_one()
                status = self._plugin_effective_credential_status(
                    status=str(credential.status),
                    expires_at=credential.expires_at,
                    secret_count=secret_count,
                )
                result[slot.field_key] = self._plugin_secret_receipt(
                    status=status, revision=int(slot.revision),
                )
        return result

    async def write_plugin_credential(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: str,
        plugin_id: str,
        field_key: str,
        secret_value: str,
        expected_revision: int,
        correlation_id: str,
    ) -> Dict[str, Any]:
        """Atomically create/rotate a plugin's encrypted vault secret and slot."""
        tenant = self._plugin_secret_scope(tenant_id, plugin_id, field_key)
        if (
            not isinstance(actor_user_id, str)
            or not actor_user_id.strip()
            or len(actor_user_id) > 255
            or not isinstance(correlation_id, str)
            or not correlation_id
            or len(correlation_id) > 128
            or not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 0
        ):
            raise PluginCredentialDenied("Invalid plugin credential write authority")
        if (
            not isinstance(secret_value, str)
            or not secret_value.strip()
            or len(secret_value.encode("utf-8")) > 4096
        ):
            raise PluginCredentialDenied("Plugin credential must be a nonempty bounded secret")
        await self._check_rate_limit(tenant, actor_user_id, "plugin_credential_write")
        encrypted = encrypt_data(secret_value).decode("ascii")
        metadata = {
            "managed_for": "plugin_credentials",
            "plugin_id": plugin_id,
            "field_key": field_key,
        }
        async with self._session_scope() as session:
            await self._plugin_tenant_scope(session, tenant)
            slot = (await session.execute(
                self._tenant_query(PluginCredentialSlot, tenant)
                .where(
                    PluginCredentialSlot.plugin_id == plugin_id,
                    PluginCredentialSlot.field_key == field_key,
                ).with_for_update()
            )).scalar_one_or_none()
            if slot is None:
                if expected_revision != 0:
                    raise PluginCredentialConflict("Plugin credential changed; refresh required")
                provider = await self._get_plugin_credential_provider(
                    session, tenant, plugin_id, provision=True
                )
                if provider is None:
                    raise PluginCredentialDenied("Plugin credential provider unavailable")
                credential = Credential(
                    tenant_id=tenant,
                    name=f"{plugin_id}/{field_key}",
                    provider_id=provider.id,
                    credential_type="plugin_secret",
                    credential_metadata=metadata,
                    status=CredentialStatus.ACTIVE.value,
                    created_by=actor_user_id,
                )
                session.add(credential)
                await session.flush()
                session.add(CredentialSecret(
                    tenant_id=tenant,
                    credential_id=credential.id,
                    secret_type=field_key,
                    encrypted_value=encrypted,
                ))
                inserted = await session.execute(
                    text(
                        "INSERT INTO public.plugin_credential_slots "
                        "(tenant_id, plugin_id, field_key, credential_id, revision) "
                        "VALUES (CAST(:tenant_id AS uuid), :plugin_id, :field_key, "
                        "CAST(:credential_id AS uuid), 1) "
                        "ON CONFLICT DO NOTHING RETURNING revision"
                    ),
                    {
                        "tenant_id": str(tenant),
                        "plugin_id": plugin_id,
                        "field_key": field_key,
                        "credential_id": str(credential.id),
                    },
                )
                if inserted.scalar_one_or_none() is None:
                    raise PluginCredentialConflict("Plugin credential changed; refresh required")
                new_revision = 1
                event = AuditEventType.CREATED
                operation = "plugin_credential_created"
            else:
                if expected_revision != slot.revision:
                    raise PluginCredentialConflict("Plugin credential changed; refresh required")
                credential = (await session.execute(
                    self._tenant_query(Credential, tenant)
                    .where(Credential.id == slot.credential_id)
                    .with_for_update()
                )).scalar_one_or_none()
                provider = await self._get_plugin_credential_provider(
                    session, tenant, plugin_id, provision=False
                )
                if (
                    credential is None
                    or provider is None
                    or credential.provider_id != provider.id
                    or credential.credential_metadata != metadata
                ):
                    raise PluginCredentialDenied("Plugin credential binding integrity denied")
                existing = (await session.execute(
                    self._tenant_query(CredentialSecret, tenant).where(
                        CredentialSecret.credential_id == credential.id
                    )
                )).scalars().all()
                if len(existing) > 1 or any(
                    entry.secret_type != field_key for entry in existing
                ):
                    raise PluginCredentialDenied("Plugin credential secret integrity denied")
                for entry in existing:
                    await session.delete(entry)
                session.add(CredentialSecret(
                    tenant_id=tenant,
                    credential_id=credential.id,
                    secret_type=field_key,
                    encrypted_value=encrypted,
                ))
                credential.status = CredentialStatus.ACTIVE.value
                credential.updated_at = datetime.now(timezone.utc)
                slot.revision += 1
                slot.updated_at = datetime.now(timezone.utc)
                new_revision = int(slot.revision)
                event = AuditEventType.ROTATED
                operation = "plugin_credential_rotated"
            await self._audit(
                session,
                tenant_id=tenant,
                user_id=actor_user_id,
                event_type=event,
                action=operation,
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                provider_id=provider.id,
                correlation_id=correlation_id,
                metadata={"plugin_id": plugin_id, "field_key": field_key},
            )
            # Secret, binding, status and audit must commit together, or NONE do.
            await session.commit()
            return self._plugin_secret_receipt(
                status=CredentialStatus.ACTIVE.value,
                revision=new_revision,
            )

    async def revoke_plugin_credential(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: str,
        plugin_id: str,
        field_key: str,
        expected_revision: int,
        correlation_id: str,
    ) -> Dict[str, Any]:
        """Revoke access and erase encrypted secret bytes; retain audited tombstone."""
        tenant = self._plugin_secret_scope(tenant_id, plugin_id, field_key)
        if (
            not isinstance(actor_user_id, str)
            or not actor_user_id.strip()
            or not isinstance(correlation_id, str)
            or not correlation_id
            or len(correlation_id) > 128
            or not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 1
        ):
            raise PluginCredentialDenied("Invalid plugin credential revocation authority")
        async with self._session_scope() as session:
            await self._plugin_tenant_scope(session, tenant)
            slot = (await session.execute(
                self._tenant_query(PluginCredentialSlot, tenant)
                .where(
                    PluginCredentialSlot.plugin_id == plugin_id,
                    PluginCredentialSlot.field_key == field_key,
                ).with_for_update()
            )).scalar_one_or_none()
            if slot is None or slot.revision != expected_revision:
                raise PluginCredentialConflict("Plugin credential changed; refresh required")
            credential = (await session.execute(
                self._tenant_query(Credential, tenant)
                .where(Credential.id == slot.credential_id)
                .with_for_update()
            )).scalar_one_or_none()
            provider = await self._get_plugin_credential_provider(
                session, tenant, plugin_id, provision=False
            )
            if (
                credential is None
                or provider is None
                or credential.provider_id != provider.id
                or credential.credential_metadata != {
                    "managed_for": "plugin_credentials",
                    "plugin_id": plugin_id,
                    "field_key": field_key,
                }
            ):
                raise PluginCredentialDenied("Plugin credential binding integrity denied")
            if credential.status == CredentialStatus.REVOKED.value:
                raise PluginCredentialConflict("Plugin credential is already revoked")
            secrets = (await session.execute(
                self._tenant_query(CredentialSecret, tenant).where(
                    CredentialSecret.credential_id == credential.id
                )
            )).scalars().all()
            if len(secrets) > 1 or any(
                entry.secret_type != field_key for entry in secrets
            ):
                raise PluginCredentialDenied("Plugin credential secret integrity denied")
            for secret in secrets:
                await session.delete(secret)
            credential.status = CredentialStatus.REVOKED.value
            credential.updated_at = datetime.now(timezone.utc)
            slot.revision += 1
            slot.updated_at = datetime.now(timezone.utc)
            await self._audit(
                session,
                tenant_id=tenant,
                user_id=actor_user_id,
                event_type=AuditEventType.REVOKED,
                action="plugin_credential_revoked",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                provider_id=provider.id,
                correlation_id=correlation_id,
                metadata={"plugin_id": plugin_id, "field_key": field_key},
            )
            await session.commit()
            return self._plugin_secret_receipt(
                status=CredentialStatus.REVOKED.value,
                revision=int(slot.revision),
            )

    async def get_credential(
        self,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        *,
        owner_user_id: Optional[str] = None,
    ) -> Optional[Credential]:
        owner_clauses = self._credential_owner_clauses(owner_user_id)
        async with self._session_scope() as session:
            query = self._tenant_query(Credential, tenant_id).where(
                Credential.id == credential_id, *owner_clauses
            )
            # Consumer metadata reads must not eagerly fetch encrypted secrets.
            # Trusted administrative tenant reads retain their existing shape.
            if owner_user_id is None:
                query = query.options(selectinload(Credential.secrets))
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def list_credentials(
        self,
        tenant_id: uuid.UUID,
        provider_id: Optional[str] = None,
        status: Optional[CredentialStatus] = None,
        limit: int = 100,
        offset: int = 0,
        *,
        owner_user_id: Optional[str] = None,
    ) -> List[Credential]:
        owner_clauses = self._credential_owner_clauses(owner_user_id)
        async with self._session_scope() as session:
            query = self._tenant_query(Credential, tenant_id).where(*owner_clauses)
            if owner_user_id is None:
                query = query.options(selectinload(Credential.secrets))
            if provider_id:
                provider = await self._tenant_entity(
                    session, ProviderDefinition, tenant_id, ProviderDefinition.provider_id == provider_id
                )
                if provider is None:
                    return []
                query = query.where(Credential.provider_id == provider.id)
            if status:
                query = query.where(Credential.status == self._enum_value(status))
            result = await session.execute(query.limit(limit).offset(offset))
            return list(result.scalars().all())

    async def update_credential(
        self,
        credential_id: uuid.UUID,
        update_data: CredentialUpdate,
        tenant_id: uuid.UUID,
        user_id: str,
        *,
        owner_user_id: Optional[str] = None,
    ) -> Optional[Credential]:
        owner_clauses = self._require_matching_credential_actor(user_id, owner_user_id)
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == credential_id,
                *owner_clauses, for_update=True,
            )
            if credential is None:
                return None
            patch = update_data.model_dump(exclude_unset=True)
            if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE:
                prior = dict(credential.credential_metadata or {})
                replacement = patch.get("credential_metadata", prior)
                if (
                    not isinstance(replacement, dict)
                    or replacement.get("personal_model_chat_consent")
                    != prior.get("personal_model_chat_consent")
                ):
                    raise PermissionError(
                        "Personal model chat consent requires owner confirmation"
                    )
                if "status" in patch or "expires_at" in patch:
                    replacement = dict(replacement)
                    replacement.pop("personal_model_chat_consent", None)
                    patch["credential_metadata"] = replacement
            for field, value in patch.items():
                setattr(credential, field, self._enum_value(value))
            credential.updated_at = (
                self._advance_personal_credential_revision(credential)
                if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE
                else datetime.utcnow()
            )
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.UPDATED,
                action="credential_update",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                metadata={"updated_fields": sorted(patch)},
            )
            await session.commit()
            return credential

    async def delete_credential(
        self,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        *,
        owner_user_id: Optional[str] = None,
    ) -> bool:
        owner_clauses = self._require_matching_credential_actor(user_id, owner_user_id)
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == credential_id,
                *owner_clauses, for_update=True,
            )
            if credential is None:
                return False
            bindings = await session.execute(
                self._tenant_query(CredentialBinding, tenant_id).where(
                    CredentialBinding.credential_id == credential_id,
                    CredentialBinding.is_active.is_(True),
                )
            )
            if bindings.scalars().first() is not None:
                return False
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.DELETED,
                action="credential_deletion",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
            )
            await session.delete(credential)
            await session.commit()
            return True

    async def rotate_credential(
        self,
        credential_id: uuid.UUID,
        new_secrets: List[CredentialSecretCreate],
        tenant_id: uuid.UUID,
        user_id: str,
        *,
        owner_user_id: Optional[str] = None,
    ) -> Optional[TokenRotationResult]:
        if not new_secrets:
            raise ValueError("At least one replacement secret is required")
        owner_clauses = self._require_matching_credential_actor(user_id, owner_user_id)
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == credential_id,
                *owner_clauses, for_update=True,
            )
            if credential is None:
                return None
            result = await session.execute(
                self._tenant_query(CredentialSecret, tenant_id).where(
                    CredentialSecret.credential_id == credential_id
                )
            )
            existing = list(result.scalars().all())
            old_hash = hashlib.sha256(existing[0].encrypted_value.encode()).hexdigest() if existing else None
            for secret in existing:
                await session.delete(secret)
            for secret_data in new_secrets:
                encrypted = encrypt_data(secret_data.encrypted_value).decode("ascii")
                session.add(
                    CredentialSecret(
                        tenant_id=tenant_id,
                        credential_id=credential.id,
                        secret_type=secret_data.secret_type,
                        encrypted_value=encrypted,
                        secret_metadata=secret_data.secret_metadata,
                    )
                )
            credential.status = CredentialStatus.ACTIVE.value
            if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE:
                metadata = dict(credential.credential_metadata or {})
                metadata.pop("personal_model_chat_consent", None)
                credential.credential_metadata = metadata
            credential.updated_at = (
                self._advance_personal_credential_revision(credential)
                if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE
                else datetime.utcnow()
            )
            new_hash = hashlib.sha256(new_secrets[0].encrypted_value.encode()).hexdigest()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.ROTATED,
                action="credential_rotation",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                metadata={"old_token_hash": old_hash, "new_token_hash": new_hash},
            )
            await session.commit()
            return TokenRotationResult(
                credential_id=credential.id,
                old_token_hash=old_hash,
                new_token="",
                new_token_hash=new_hash,
                rotation_time=datetime.utcnow(),
                metadata={"secret_count": len(new_secrets)},
            )

    async def revoke_credential(
        self,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        reason: Optional[str] = None,
        *,
        owner_user_id: Optional[str] = None,
    ) -> bool:
        owner_clauses = self._require_matching_credential_actor(user_id, owner_user_id)
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == credential_id,
                *owner_clauses, for_update=True,
            )
            if credential is None:
                return False
            credential.status = CredentialStatus.REVOKED.value
            if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE:
                metadata = dict(credential.credential_metadata or {})
                metadata.pop("personal_model_chat_consent", None)
                credential.credential_metadata = metadata
            credential.updated_at = (
                self._advance_personal_credential_revision(credential)
                if credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE
                else datetime.utcnow()
            )
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.REVOKED,
                action="credential_revocation",
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                metadata={"reason": reason} if reason else {},
            )
            await session.commit()
            return True

    # Consumer operations must use these explicit owner-bound entry points.
    # Existing tenant-wide operations remain for authorized infrastructure.
    async def create_owned_credential(
        self,
        credential_data: CredentialCreate,
        secrets: List[CredentialSecretCreate],
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Credential:
        self._require_credential_owner(user_id)
        if credential_data.credential_type != self._OWNED_MODEL_CREDENTIAL_TYPE:
            raise ValueError("Consumer credential must be a model API key")
        self._require_owned_model_secret(secrets)
        return await self.create_credential(
            credential_data, secrets, tenant_id, user_id
        )

    @staticmethod
    def _require_owned_model_secret(secrets: List[CredentialSecretCreate]) -> None:
        if (
            len(secrets) != 1
            or secrets[0].secret_type != "api_key"
            or not isinstance(secrets[0].encrypted_value, str)
            or not secrets[0].encrypted_value.strip()
            or len(secrets[0].encrypted_value.encode("utf-8")) > 4096
        ):
            raise ValueError("Consumer model credentials require one bounded API key")

    async def get_owned_credential(
        self, credential_id: uuid.UUID, tenant_id: uuid.UUID, user_id: str
    ) -> Optional[Credential]:
        return await self.get_credential(
            credential_id, tenant_id,
            owner_user_id=self._require_credential_owner(user_id),
        )

    async def list_owned_credentials(
        self,
        tenant_id: uuid.UUID,
        user_id: str,
        provider_id: Optional[str] = None,
        status: Optional[CredentialStatus] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Credential]:
        return await self.list_credentials(
            tenant_id, provider_id=provider_id, status=status,
            limit=limit, offset=offset,
            owner_user_id=self._require_credential_owner(user_id),
        )

    async def update_owned_credential(
        self,
        credential_id: uuid.UUID,
        update_data: CredentialUpdate,
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Optional[Credential]:
        return await self.update_credential(
            credential_id, update_data, tenant_id, self._require_credential_owner(user_id),
            owner_user_id=user_id,
        )

    async def delete_owned_credential(
        self, credential_id: uuid.UUID, tenant_id: uuid.UUID, user_id: str
    ) -> bool:
        return await self.delete_credential(
            credential_id, tenant_id, self._require_credential_owner(user_id),
            owner_user_id=user_id,
        )

    async def rotate_owned_credential(
        self,
        credential_id: uuid.UUID,
        new_secrets: List[CredentialSecretCreate],
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Optional[TokenRotationResult]:
        self._require_owned_model_secret(new_secrets)
        return await self.rotate_credential(
            credential_id, new_secrets, tenant_id, self._require_credential_owner(user_id),
            owner_user_id=user_id,
        )

    async def revoke_owned_credential(
        self,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        reason: Optional[str] = None,
    ) -> bool:
        return await self.revoke_credential(
            credential_id, tenant_id, self._require_credential_owner(user_id),
            reason=reason, owner_user_id=user_id,
        )

    async def set_owned_personal_model_chat_consent(
        self,
        *,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        model_id: Optional[str],
        enabled: bool,
        correlation_id: str,
    ) -> bool:
        """Persist explicit owner-selected model use without releasing a key.

        Only a verified owner ingress may call this through model settings.
        This is consent storage, NOT RuntimePolicy authorization or a claim
        that the provider/model is installed, healthy or permitted to execute.
        Revocation and key rotation erase this consent before committing.
        """
        actor = self._require_credential_owner(user_id)
        if (
            not isinstance(credential_id, uuid.UUID)
            or not isinstance(tenant_id, uuid.UUID)
            or type(enabled) is not bool
            or not isinstance(correlation_id, str)
            or not correlation_id
            or len(correlation_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in correlation_id)
            or (
                enabled and (
                    not isinstance(model_id, str)
                    or not model_id
                    or model_id != model_id.strip()
                    or len(model_id) > 255
                    or model_id == "auto"
                    or any(
                        ord(char) < 32 or ord(char) == 127
                        for char in model_id
                    )
                )
            )
        ):
            raise ValueError("Invalid personal model consent selection")

        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == credential_id,
                Credential.created_by == actor,
                Credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE,
                for_update=True,
            )
            if credential is None:
                return False
            if enabled:
                expires = credential.expires_at
                if (
                    credential.status != CredentialStatus.ACTIVE.value
                    or (
                        expires is not None
                        and (
                            not isinstance(expires, datetime)
                            or expires.tzinfo is None
                            or expires.utcoffset() is None
                            or expires <= datetime.now(timezone.utc)
                        )
                    )
                ):
                    raise PermissionError("Personal model credential consent denied")
                provider = await self._tenant_entity(
                    session, ProviderDefinition, tenant_id,
                    ProviderDefinition.id == credential.provider_id,
                )
                if (
                    provider is None
                    or provider.tenant_id != tenant_id
                    or not provider.is_system
                    or not provider.enabled
                    or provider.provider_type != ProviderType.API_KEY.value
                    or provider.config != {"managed_for": "model_api_key"}
                ):
                    raise PermissionError("Personal model credential consent denied")

            metadata = dict(credential.credential_metadata or {})
            if enabled:
                metadata["personal_model_chat_consent"] = {
                    "enabled": True,
                    "model_id": model_id,
                }
            else:
                metadata.pop("personal_model_chat_consent", None)
            credential.credential_metadata = metadata
            credential.updated_at = self._advance_personal_credential_revision(credential)
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=actor,
                event_type=AuditEventType.UPDATED,
                action=(
                    "personal_model_chat_consent_enabled"
                    if enabled else "personal_model_chat_consent_disabled"
                ),
                resource_type="credential",
                resource_id=str(credential.id),
                credential_id=credential.id,
                provider_id=credential.provider_id,
                correlation_id=correlation_id,
                metadata={
                    "enabled": enabled,
                    "model_id": model_id if enabled else None,
                },
            )
            await session.commit()
            return True

    @staticmethod
    def _has_personal_model_chat_consent(metadata: Any, model_id: str) -> bool:
        """Evaluate the durable owner opt-in, not an execution-plan hint."""
        consent = (
            metadata.get("personal_model_chat_consent")
            if isinstance(metadata, dict) else None
        )
        return (
            isinstance(consent, dict)
            and consent.get("enabled") is True
            and consent.get("model_id") == model_id
        )

    def _owned_active_model_key_query(self, tenant_id: uuid.UUID, user_id: str):
        """Single owner/provider/lifecycle predicate for personal metadata reads."""
        return (
            self._tenant_query(Credential, tenant_id)
            .join(
                ProviderDefinition,
                Credential.provider_id == ProviderDefinition.id,
            )
            .where(
                Credential.created_by == user_id,
                Credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE,
                Credential.status == CredentialStatus.ACTIVE.value,
                ProviderDefinition.tenant_id == tenant_id,
                ProviderDefinition.is_system.is_(True),
                ProviderDefinition.enabled.is_(True),
                ProviderDefinition.provider_type == ProviderType.API_KEY.value,
                # JSON (not JSONB) has no equality operator in PostgreSQL.
                # Compare the canonical managed-for marker as extracted text.
                ProviderDefinition.config["managed_for"].as_string()
                == "model_api_key",
                or_(
                    Credential.expires_at.is_(None),
                    Credential.expires_at > datetime.now(timezone.utc),
                ),
            )
        )

    async def list_owned_consented_model_key_candidates(
        self, *, context: "ChatExecutionContext", limit: int = 50,
        after: Optional[uuid.UUID] = None,
    ) -> tuple[list[tuple[uuid.UUID, str, str]], Optional[uuid.UUID]]:
        """Bounded, stable locator-only page; never selects credential secrets."""
        from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

        if not isinstance(context, ChatExecutionContext):
            raise PermissionError("Personal model catalog denied")
        context.require_authenticated_user()
        tenant_id = uuid.UUID(context.tenant_id)
        user_id = self._require_credential_owner(context.user_id)
        if (
            str(tenant_id) != context.tenant_id
            or type(limit) is not int or not 1 <= limit <= 100
            or (after is not None and (type(after) is not uuid.UUID or after.int == 0))
        ):
            raise ValueError("Invalid personal model catalog page")
        statement = self._owned_active_model_key_query(tenant_id, user_id).with_only_columns(
            Credential.id, ProviderDefinition.provider_id, Credential.credential_metadata,
        )
        if after is not None:
            statement = statement.where(Credential.id > after)
        statement = statement.order_by(Credential.id).limit(limit + 1)
        async with self._session_scope() as session:
            rows = list((await session.execute(statement)).all())
        candidates = []
        previous = after
        for credential_id, provider, metadata in rows[:limit]:
            if (
                not isinstance(credential_id, uuid.UUID) or credential_id.int == 0
                or (previous is not None and credential_id <= previous)
                or not isinstance(provider, str)
            ):
                raise RuntimeError("Invalid personal model catalog row")
            # asyncpg may return a UUID subclass; normalize trusted database
            # values to the canonical stdlib type before exporting a locator.
            credential_id = uuid.UUID(int=credential_id.int)
            previous = credential_id
            consent = metadata.get("personal_model_chat_consent") if isinstance(metadata, dict) else None
            model = consent.get("model_id") if isinstance(consent, dict) else None
            if isinstance(model, str) and self._has_personal_model_chat_consent(metadata, model):
                candidates.append((credential_id, provider, model))
        # Cursor follows scanned rows, not filtered results. Empty pages can
        # legitimately have a successor; no global completeness claim.
        return candidates, previous if len(rows) > limit else None

    @staticmethod
    def _personal_credential_revision(credential: Credential) -> Optional[str]:
        """Canonical existing mutation marker; never read or hash secret material."""
        stamp = getattr(credential, "updated_at", None)
        if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
            return None
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")

    @staticmethod
    def _advance_personal_credential_revision(credential: Credential) -> datetime:
        """Advance the locked row monotonically, including clock rollback."""
        now = datetime.now(timezone.utc)
        prior = getattr(credential, "updated_at", None)
        if isinstance(prior, datetime) and prior.utcoffset() is not None:
            now = max(now, prior.astimezone(timezone.utc) + timedelta(microseconds=1))
        return now

    async def find_unambiguous_owned_model_key_candidate(
        self, *, context: "ChatExecutionContext", provider_id: str,
        consented_model_id: Optional[str] = None,
        expected_credential_id: Optional[uuid.UUID] = None,
    ) -> Optional[uuid.UUID]:
        """Locator-only compatibility projection; never grants key release."""
        snapshot = await self._find_owned_model_key_snapshot(
            context=context, provider_id=provider_id, consented_model_id=consented_model_id,
            expected_credential_id=expected_credential_id,
        )
        return snapshot[0] if snapshot is not None else None

    async def read_owned_model_key_authorization_snapshot(
        self, *, context: "ChatExecutionContext", provider_id: str,
        consented_model_id: str, expected_credential_id: Optional[uuid.UUID] = None,
    ) -> Optional[tuple[uuid.UUID, str]]:
        """Host-only exact locator and revision from one consented row observation."""
        if not isinstance(consented_model_id, str) or not consented_model_id:
            raise PermissionError("Personal model credential candidate denied")
        snapshot = await self._find_owned_model_key_snapshot(
            context=context, provider_id=provider_id, consented_model_id=consented_model_id,
            expected_credential_id=expected_credential_id,
        )
        if snapshot is None or snapshot[1] is None:
            return None
        return snapshot[0], snapshot[1]

    async def _find_owned_model_key_snapshot(
        self,
        *,
        context: "ChatExecutionContext",
        provider_id: str,
        consented_model_id: Optional[str] = None,
        expected_credential_id: Optional[uuid.UUID] = None,
    ) -> Optional[tuple[uuid.UUID, Optional[str]]]:
        """Find an exact or sole active owned model key without reading secrets.

        This is a host-only metadata lookup, NOT user consent, an execution
        grant, model availability, or permission to send a request externally.
        RuntimePolicy must independently authorize exact subject/provider/model
        execution. The canonical transport must subsequently resolve and audit
        the selected credential through resolve_authorized_personal_model_key.

        Without an expected credential ID, fail closed on multiple keys.
        A trusted host may supply an exact locator from the durable admission
        contract, but only with an exact consented model. The locator narrows
        the existing owner/provider/lifecycle query; it is never a grant.
        Never adopt identifiers from generic chat metadata or plugin payloads.
        Durable owner consent is required whenever consented_model_id is supplied.
        """
        from ai_karen_engine.core.runtime.chat_runtime_contract import (
            ChatExecutionContext,
        )

        denial = "Personal model credential candidate denied"
        if not isinstance(context, ChatExecutionContext):
            raise PermissionError(denial)
        try:
            context.require_authenticated_user()
            tenant_id = uuid.UUID(str(context.tenant_id))
            if (
                str(tenant_id) != context.tenant_id
                or not isinstance(context.user_id, str)
                or not context.user_id
                or context.user_id != context.user_id.strip()
                or len(context.user_id) > 255
                or not isinstance(provider_id, str)
                or not provider_id
                or provider_id != provider_id.strip()
                or len(provider_id) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in provider_id)
                or (
                    expected_credential_id is not None
                    and (
                        type(expected_credential_id) is not uuid.UUID
                        or expected_credential_id.int == 0
                        or consented_model_id is None
                    )
                )
                or (
                    consented_model_id is not None
                    and (
                        not isinstance(consented_model_id, str)
                        or not consented_model_id
                        or consented_model_id != consented_model_id.strip()
                        or consented_model_id == "auto"
                        or len(consented_model_id) > 255
                        or any(
                            ord(char) < 32 or ord(char) == 127
                            for char in consented_model_id
                        )
                    )
                )
            ):
                raise PermissionError(denial)
        except (TypeError, ValueError, AttributeError, PermissionError):
            raise PermissionError(denial) from None

        async with self._session_scope() as session:
            # Tenant, subject, verified system provider and lifecycle state
            # must all match. No eager secret relationship and no decrypt.
            statement = self._owned_active_model_key_query(tenant_id, context.user_id).where(
                ProviderDefinition.provider_id == provider_id,
            ).limit(2)
            if expected_credential_id is not None:
                statement = statement.where(Credential.id == expected_credential_id)
            rows = list((await session.execute(statement)).scalars().all())
            if len(rows) != 1:
                return None
            record = rows[0]
            if (
                record.tenant_id != tenant_id
                or record.created_by != context.user_id
                or record.credential_type != self._OWNED_MODEL_CREDENTIAL_TYPE
                or record.status != CredentialStatus.ACTIVE.value
                or not isinstance(record.id, uuid.UUID)
                or record.id.int == 0
                or (expected_credential_id is not None and record.id != expected_credential_id)
            ):
                return None
            if consented_model_id is not None and not self._has_personal_model_chat_consent(
                record.credential_metadata, consented_model_id
            ):
                return None
            return uuid.UUID(int=record.id.int), self._personal_credential_revision(record)

    async def resolve_authorized_personal_model_key(
        self,
        *,
        context: "ChatExecutionContext",
        plan: "AuthorizedExecutionPlan",
        meter: "ExecutionBudgetMeter",
        max_tokens: int,
        credential_id: uuid.UUID,
        provider_id: str,
        model_id: str,
    ) -> str:
        """Resolve one personal model key inside the trusted runtime host only.

        This method is not an HTTP or plugin capability. RuntimePolicy must
        explicitly authorize the exact user, tenant, session, provider, model,
        and credential in an AuthorizedExecutionPlan before the runtime invokes
        this method. A consumer-supplied credential ID or provider/model choice
        is never sufficient. As of this boundary, the current ChatRuntime does
        not mint these grants, so unapproved executions remain denied.

        Audit persistence is committed before plaintext leaves the Vault.
        Never include the returned key in logs, traces, receipts or fallbacks.
        """
        from ai_karen_engine.core.runtime.chat_runtime_contract import (
            ChatExecutionContext,
        )
        from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan, ExecutionBudgetMeter
        from ai_karen_engine.core.expression.settings import get_expression_settings
        from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer

        denial = "Personal model credential execution denied"

        def original_authority() -> bool:
            if (
                not isinstance(context, ChatExecutionContext)
                or not isinstance(plan, AuthorizedExecutionPlan)
                or not isinstance(meter, ExecutionBudgetMeter)
                or context.original_runtime_model_plan(meter) is not plan
            ):
                return False
            policies = get_expression_settings().policies
            return (
                RuntimePolicyEnforcer.authorize_external_provider_execution(
                    context=context, plan=plan, expression_policies=policies,
                )
            )

        if (
            not original_authority()
            or type(max_tokens) is not int or max_tokens <= 0
            or not await meter.check_duration()
        ):
            raise PermissionError(denial)
        try:
            principal = context.require_authenticated_user()
            tenant_id = uuid.UUID(str(context.tenant_id))
            if (
                not isinstance(credential_id, uuid.UUID)
                or str(tenant_id) != context.tenant_id
                or not context.user_id
                or context.user_id != context.user_id.strip()
                or len(context.user_id) > 255
                or not isinstance(provider_id, str)
                or not provider_id
                or provider_id != provider_id.strip()
                or len(provider_id) > 128
                or not isinstance(model_id, str)
                or not model_id
                or model_id != model_id.strip()
                or model_id == "auto"
                or len(model_id) > 255
                or not isinstance(context.correlation_id, str)
                or not context.correlation_id
                or len(context.correlation_id) > 128
                or any(
                    ord(char) < 32 or ord(char) == 127
                    for char in provider_id + model_id + context.correlation_id
                )
                or not principal.is_active
                or not principal.is_verified
            ):
                raise PermissionError(denial)
        except (ValueError, TypeError, AttributeError, PermissionError):
            raise PermissionError(denial) from None

        constraints = plan.provider_constraints
        exact_grant = {
            "provider_id": provider_id,
            "model_id": model_id,
            "credential_id": str(credential_id),
        }
        if (
            not plan.execution_id
            or not plan.policy_decision_id
            or not plan.matches_execution_scope(
                user_id=context.user_id,
                tenant_id=context.tenant_id,
                session_id=context.session_id,
            )
            or "model.personal_key.execute" not in plan.allowed_capabilities
            or not isinstance(constraints, dict)
            or constraints.get("personal_model_credential") != exact_grant
            or not isinstance(constraints.get("personal_model_credential_revision"), str)
            or constraints.get("external_allowed") is not True
            or constraints.get("local_only") is not False
            or not isinstance(constraints.get("eligible_providers"), (list, tuple, set))
            or not isinstance(constraints.get("forbidden_providers"), (list, tuple, set))
            or provider_id not in constraints["eligible_providers"]
            or provider_id in constraints["forbidden_providers"]
        ):
            raise PermissionError(denial)

        async with self._session_scope() as session:
            # AuthService locks account/session before the credential rows.
            # Use the same PostgreSQL transaction through the audit commit.
            try:
                if not session.in_transaction():
                    await session.begin()
                await context.revalidate_runtime_attachment_session(db_session=session)
            except Exception:
                raise PermissionError(denial) from None
            if (
                not await meter.check_duration()
                or not original_authority()
                or context.require_authenticated_user() is not principal
            ):
                raise PermissionError(denial)
            statement = (
                self._tenant_query(Credential, tenant_id)
                .join(
                    ProviderDefinition,
                    Credential.provider_id == ProviderDefinition.id,
                )
                .add_columns(ProviderDefinition)
                .options(selectinload(Credential.secrets))
                .where(
                    Credential.id == credential_id,
                    Credential.tenant_id == tenant_id,
                    Credential.created_by == context.user_id,
                    Credential.credential_type == self._OWNED_MODEL_CREDENTIAL_TYPE,
                    Credential.status == CredentialStatus.ACTIVE.value,
                    ProviderDefinition.tenant_id == tenant_id,
                    ProviderDefinition.provider_id == provider_id,
                    ProviderDefinition.is_system.is_(True),
                    ProviderDefinition.enabled.is_(True),
                    ProviderDefinition.provider_type == ProviderType.API_KEY.value,
                    or_(
                        Credential.expires_at.is_(None),
                        Credential.expires_at > datetime.now(timezone.utc),
                    ),
                )
                # Keep the credential and provider definitions stable until
                # the encrypted secret has been audited and the transaction
                # commits. All credential mutations lock the same parent row
                # before editing its status or secret children.
                .with_for_update(of=(Credential, ProviderDefinition))
            )
            row = (await session.execute(statement)).one_or_none()
            if row is None:
                raise PermissionError(denial)
            credential, provider = row
            if (
                credential.id != credential_id
                or credential.tenant_id != tenant_id
                or credential.created_by != context.user_id
                or credential.credential_type != self._OWNED_MODEL_CREDENTIAL_TYPE
                or credential.status != CredentialStatus.ACTIVE.value
                or credential.provider_id != provider.id
                or self._personal_credential_revision(credential)
                != constraints["personal_model_credential_revision"]
                # A previously issued plan cannot outlive owner opt-out,
                # rotation (which clears consent), or a changed model choice.
                # Check the same locked record before decryption or audit.
                or not self._has_personal_model_chat_consent(
                    credential.credential_metadata, model_id
                )
                or provider.tenant_id != tenant_id
                or provider.provider_id != provider_id
                or not provider.enabled
                or not provider.is_system
                or provider.provider_type != ProviderType.API_KEY.value
                or provider.config != {"managed_for": "model_api_key"}
                or (
                    credential.expires_at is not None
                    and (
                        not isinstance(credential.expires_at, datetime)
                        or credential.expires_at.tzinfo is None
                        or credential.expires_at.utcoffset() is None
                        or credential.expires_at <= datetime.now(timezone.utc)
                    )
                )
                or len(credential.secrets) != 1
            ):
                raise PermissionError(denial)

            secret = credential.secrets[0]
            if (
                secret.tenant_id != tenant_id
                or secret.credential_id != credential.id
                or secret.secret_type != "api_key"
                or not isinstance(secret.encrypted_value, str)
                or not secret.encrypted_value
            ):
                raise PermissionError(denial)
            # The original meter owns the single attempt. Never refund a
            # failed or cancelled release, or authorize a replacement meter.
            if (
                not original_authority()
                or not await meter.reserve_model_execution(
                    external=True, output_token_limit=max_tokens,
                )
                or await meter.remaining_admitted_duration_ms() <= 0
                or not original_authority()
                or context.require_authenticated_user() is not principal
            ):
                raise PermissionError(denial)
            try:
                plaintext = decrypt_data(secret.encrypted_value.encode("ascii"))
            except Exception:
                raise PermissionError(denial) from None
            if (
                not isinstance(plaintext, str)
                or not plaintext
                or plaintext != plaintext.strip()
                or len(plaintext.encode("utf-8")) > 4096
            ):
                raise PermissionError(denial)

            try:
                await self._audit(
                    session,
                    tenant_id=tenant_id,
                    user_id=context.user_id,
                    event_type=AuditEventType.ACCESS,
                    action="personal_model_credential_resolved",
                    resource_type="credential",
                    resource_id=str(credential.id),
                    credential_id=credential.id,
                    provider_id=provider.id,
                    correlation_id=context.correlation_id,
                    metadata={
                        "provider_id": provider_id,
                        "model_id": model_id,
                        "execution_id": plan.execution_id,
                        "policy_decision_id": plan.policy_decision_id,
                    },
                )
                # A failed durable audit denies the secret to the transport.
                await session.commit()
            except Exception:
                raise PermissionError(denial) from None
            if (
                await meter.remaining_admitted_duration_ms() <= 0
                or not original_authority()
                or context.require_authenticated_user() is not principal
            ):
                raise PermissionError(denial)
            return plaintext

    async def create_external_account(
        self, account_data: ExternalAccountCreate, tenant_id: uuid.UUID, user_id: str
    ) -> ExternalAccount:
        async with self._session_scope() as session:
            provider = await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.id == account_data.provider_id
            )
            if provider is None:
                raise ValueError("Provider not found in tenant")
            account = ExternalAccount(
                tenant_id=tenant_id,
                provider_id=account_data.provider_id,
                account_identifier=account_data.account_identifier,
                display_name=account_data.display_name,
                account_metadata=account_data.account_metadata,
                capabilities=account_data.capabilities,
                is_active=account_data.is_active,
            )
            session.add(account)
            await session.flush()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.CREATED,
                action="account_creation",
                resource_type="account",
                resource_id=str(account.id),
                account_id=account.id,
                provider_id=provider.id,
            )
            await session.commit()
            return account

    async def get_external_account(
        self, account_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> Optional[ExternalAccount]:
        async with self._session_scope() as session:
            query = self._tenant_query(ExternalAccount, tenant_id).options(
                selectinload(ExternalAccount.bindings)
            ).where(ExternalAccount.id == account_id)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def list_external_accounts(
        self,
        tenant_id: uuid.UUID,
        provider_id: Optional[str] = None,
        account_identifier: Optional[str] = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[ExternalAccount]:
        async with self._session_scope() as session:
            query = self._tenant_query(ExternalAccount, tenant_id).options(
                selectinload(ExternalAccount.bindings)
            )
            if provider_id:
                provider = await self._tenant_entity(
                    session, ProviderDefinition, tenant_id, ProviderDefinition.provider_id == provider_id
                )
                if provider is None:
                    return []
                query = query.where(ExternalAccount.provider_id == provider.id)
            if account_identifier:
                query = query.where(ExternalAccount.account_identifier == account_identifier)
            if active_only:
                query = query.where(ExternalAccount.is_active.is_(True))
            result = await session.execute(query.limit(limit).offset(offset))
            return list(result.scalars().all())

    async def update_external_account(
        self,
        account_id: uuid.UUID,
        update_data: ExternalAccountUpdate,
        tenant_id: uuid.UUID,
        user_id: str,
    ) -> Optional[ExternalAccount]:
        async with self._session_scope() as session:
            account = await self._tenant_entity(
                session, ExternalAccount, tenant_id, ExternalAccount.id == account_id
            )
            if account is None:
                return None
            patch = update_data.model_dump(exclude_unset=True)
            for field, value in patch.items():
                setattr(account, field, value)
            account.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.UPDATED,
                action="account_update",
                resource_type="account",
                resource_id=str(account.id),
                account_id=account.id,
                metadata={"updated_fields": sorted(patch)},
            )
            await session.commit()
            return account

    async def delete_external_account(
        self, account_id: uuid.UUID, tenant_id: uuid.UUID, user_id: str
    ) -> bool:
        async with self._session_scope() as session:
            account = await self._tenant_entity(
                session, ExternalAccount, tenant_id, ExternalAccount.id == account_id
            )
            if account is None:
                return False
            bindings = await session.execute(
                self._tenant_query(CredentialBinding, tenant_id).where(
                    CredentialBinding.external_account_id == account_id,
                    CredentialBinding.is_active.is_(True),
                )
            )
            if bindings.scalars().first() is not None:
                return False
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.DELETED,
                action="account_deletion",
                resource_type="account",
                resource_id=str(account.id),
                account_id=account.id,
            )
            await session.delete(account)
            await session.commit()
            return True

    async def create_binding(
        self, binding_data: CredentialBindingCreate, tenant_id: uuid.UUID, user_id: str
    ) -> CredentialBinding:
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == binding_data.credential_id
            )
            account = await self._tenant_entity(
                session, ExternalAccount, tenant_id, ExternalAccount.id == binding_data.external_account_id
            )
            if credential is None or account is None:
                raise ValueError("Credential and account must belong to the tenant")
            binding = CredentialBinding(
                tenant_id=tenant_id,
                credential_id=credential.id,
                external_account_id=account.id,
                is_active=binding_data.is_active,
                is_primary=binding_data.is_primary,
                binding_metadata=binding_data.binding_metadata,
            )
            session.add(binding)
            await session.flush()
            if binding.is_primary and binding.is_active:
                result = await session.execute(
                    self._tenant_query(CredentialBinding, tenant_id).where(
                        CredentialBinding.external_account_id == account.id,
                        CredentialBinding.id != binding.id,
                        CredentialBinding.is_primary.is_(True),
                        CredentialBinding.is_active.is_(True),
                    )
                )
                for other in result.scalars().all():
                    other.is_primary = False
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.BINDING_CREATED,
                action="binding_creation",
                resource_type="binding",
                resource_id=str(binding.id),
                credential_id=credential.id,
                account_id=account.id,
            )
            await session.commit()
            return binding

    async def get_binding(
        self, binding_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> Optional[CredentialBinding]:
        async with self._session_scope() as session:
            query = self._tenant_query(CredentialBinding, tenant_id).options(
                selectinload(CredentialBinding.credential),
                selectinload(CredentialBinding.external_account),
            ).where(CredentialBinding.id == binding_id)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def list_bindings(
        self,
        tenant_id: uuid.UUID,
        credential_id: Optional[uuid.UUID] = None,
        external_account_id: Optional[uuid.UUID] = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[CredentialBinding]:
        async with self._session_scope() as session:
            query = self._tenant_query(CredentialBinding, tenant_id)
            if credential_id:
                query = query.where(CredentialBinding.credential_id == credential_id)
            if external_account_id:
                query = query.where(CredentialBinding.external_account_id == external_account_id)
            if active_only:
                query = query.where(CredentialBinding.is_active.is_(True))
            result = await session.execute(query.limit(limit).offset(offset))
            return list(result.scalars().all())

    async def update_binding(
        self,
        binding_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        is_primary: Optional[bool] = None,
        binding_metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[CredentialBinding]:
        async with self._session_scope() as session:
            binding = await self._tenant_entity(
                session, CredentialBinding, tenant_id, CredentialBinding.id == binding_id
            )
            if binding is None:
                return None
            if is_primary is not None:
                binding.is_primary = is_primary
                if is_primary and binding.is_active:
                    result = await session.execute(
                        self._tenant_query(CredentialBinding, tenant_id).where(
                            CredentialBinding.external_account_id == binding.external_account_id,
                            CredentialBinding.id != binding.id,
                            CredentialBinding.is_primary.is_(True),
                            CredentialBinding.is_active.is_(True),
                        )
                    )
                    for other in result.scalars().all():
                        other.is_primary = False
            if binding_metadata is not None:
                binding.binding_metadata = binding_metadata
            binding.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.BINDING_UPDATED,
                action="binding_update",
                resource_type="binding",
                resource_id=str(binding.id),
                credential_id=binding.credential_id,
                account_id=binding.external_account_id,
            )
            await session.commit()
            return binding

    async def delete_binding(
        self, binding_id: uuid.UUID, tenant_id: uuid.UUID, user_id: str
    ) -> bool:
        async with self._session_scope() as session:
            binding = await self._tenant_entity(
                session, CredentialBinding, tenant_id, CredentialBinding.id == binding_id
            )
            if binding is None:
                return False
            binding.is_active = False
            binding.is_primary = False
            binding.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.BINDING_REVOKED,
                action="binding_revocation",
                resource_type="binding",
                resource_id=str(binding.id),
                credential_id=binding.credential_id,
                account_id=binding.external_account_id,
            )
            await session.commit()
            return True

    async def create_oauth_grant(
        self, grant_data: AuthGrantCreate, tenant_id: uuid.UUID, user_id: str
    ) -> AuthGrant:
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == grant_data.credential_id
            )
            provider = await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.id == grant_data.provider_id
            )
            if credential is None or provider is None:
                raise ValueError("Credential and provider must belong to the tenant")
            grant = AuthGrant(
                tenant_id=tenant_id,
                credential_id=credential.id,
                provider_id=provider.id,
                grant_type=grant_data.grant_type,
                authorization_code=(
                    encrypt_data(grant_data.authorization_code).decode("ascii")
                    if grant_data.authorization_code
                    else None
                ),
                access_token=(
                    encrypt_data(grant_data.access_token).decode("ascii")
                    if grant_data.access_token
                    else None
                ),
                refresh_token=(
                    encrypt_data(grant_data.refresh_token).decode("ascii")
                    if grant_data.refresh_token
                    else None
                ),
                scopes=grant_data.scopes,
                expires_at=grant_data.expires_at,
                redirect_uri=grant_data.redirect_uri,
                state=grant_data.state,
                code_challenge=grant_data.code_challenge,
                code_challenge_method=grant_data.code_challenge_method,
                is_completed=grant_data.is_completed,
            )
            session.add(grant)
            await session.flush()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.CREATED,
                action="oauth_grant_creation",
                resource_type="grant",
                resource_id=str(grant.id),
                credential_id=credential.id,
                provider_id=provider.id,
            )
            await session.commit()
            return grant

    async def complete_oauth_grant(
        self,
        grant_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        access_token: str,
        refresh_token: Optional[str] = None,
        scopes: Optional[List[str]] = None,
    ) -> Optional[AuthGrant]:
        async with self._session_scope() as session:
            grant = await self._tenant_entity(session, AuthGrant, tenant_id, AuthGrant.id == grant_id)
            if grant is None:
                return None
            grant.access_token = encrypt_data(access_token).decode("ascii")
            grant.refresh_token = encrypt_data(refresh_token).decode("ascii") if refresh_token else None
            grant.scopes = scopes or grant.scopes
            grant.is_completed = True
            grant.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.AUTHENTICATED,
                action="oauth_completion",
                resource_type="grant",
                resource_id=str(grant.id),
                credential_id=grant.credential_id,
                provider_id=grant.provider_id,
            )
            await session.commit()
            return grant

    async def refresh_oauth_token(
        self,
        credential_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        refresh_token: str,
        new_scopes: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Reject synthetic refresh; provider adapters own token exchange."""
        raise RuntimeError(
            "OAuth token refresh requires a governed provider adapter; "
            "Identity Vault will not synthesize provider tokens"
        )

    async def create_account_session(
        self, session_data: AccountSessionCreate, tenant_id: uuid.UUID, user_id: str
    ) -> AccountSession:
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == session_data.credential_id
            )
            account = await self._tenant_entity(
                session, ExternalAccount, tenant_id, ExternalAccount.id == session_data.external_account_id
            )
            if credential is None or account is None:
                raise ValueError("Credential and account must belong to the tenant")
            record = AccountSession(
                tenant_id=tenant_id,
                credential_id=credential.id,
                external_account_id=account.id,
                session_token=self._token_digest(session_data.session_token),
                access_token=encrypt_data(session_data.access_token).decode("ascii") if session_data.access_token else None,
                refresh_token=encrypt_data(session_data.refresh_token).decode("ascii") if session_data.refresh_token else None,
                token_type=self._enum_value(session_data.token_type),
                expires_at=session_data.expires_at,
                scopes=session_data.scopes,
                session_metadata=session_data.session_metadata,
                ip_address=session_data.ip_address,
                user_agent=session_data.user_agent,
            )
            session.add(record)
            await session.flush()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.AUTHENTICATED,
                action="account_session_creation",
                resource_type="session",
                resource_id=str(record.id),
                credential_id=credential.id,
                account_id=account.id,
            )
            await session.commit()
            return record

    async def get_account_session(
        self, session_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> Optional[AccountSession]:
        async with self._session_scope() as session:
            return await self._tenant_entity(
                session, AccountSession, tenant_id, AccountSession.id == session_id
            )

    async def list_account_sessions(
        self,
        tenant_id: uuid.UUID,
        credential_id: Optional[uuid.UUID] = None,
        external_account_id: Optional[uuid.UUID] = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[AccountSession]:
        async with self._session_scope() as session:
            query = self._tenant_query(AccountSession, tenant_id)
            if credential_id:
                query = query.where(AccountSession.credential_id == credential_id)
            if external_account_id:
                query = query.where(AccountSession.external_account_id == external_account_id)
            if active_only:
                query = query.where(AccountSession.is_active.is_(True))
            result = await session.execute(query.limit(limit).offset(offset))
            return list(result.scalars().all())

    async def invalidate_account_session(
        self,
        session_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: str,
        reason: Optional[str] = None,
    ) -> bool:
        async with self._session_scope() as session:
            record = await self._tenant_entity(
                session, AccountSession, tenant_id, AccountSession.id == session_id
            )
            if record is None:
                return False
            record.is_active = False
            record.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.EXPIRED,
                action="session_invalidation",
                resource_type="session",
                resource_id=str(record.id),
                credential_id=record.credential_id,
                account_id=record.external_account_id,
                metadata={"reason": reason} if reason else {},
            )
            await session.commit()
            return True

    async def record_login_attempt(
        self, attempt_data: LoginAttemptCreate, tenant_id: uuid.UUID, user_id: str
    ) -> LoginAttempt:
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == attempt_data.credential_id
            )
            if credential is None:
                raise ValueError("Credential not found in tenant")
            account = None
            if attempt_data.external_account_id:
                account = await self._tenant_entity(
                    session,
                    ExternalAccount,
                    tenant_id,
                    ExternalAccount.id == attempt_data.external_account_id,
                )
                if account is None:
                    raise ValueError("Account not found in tenant")
            attempt = LoginAttempt(
                tenant_id=tenant_id,
                credential_id=credential.id,
                external_account_id=account.id if account else None,
                attempt_type=attempt_data.attempt_type,
                status=self._enum_value(attempt_data.status),
                error_code=attempt_data.error_code,
                error_message=attempt_data.error_message,
                ip_address=attempt_data.ip_address,
                user_agent=attempt_data.user_agent,
                attempt_metadata=attempt_data.attempt_metadata,
            )
            session.add(attempt)
            await session.flush()
            event = (
                AuditEventType.AUTHENTICATED
                if self._enum_value(attempt_data.status) == LoginStatus.SUCCESS.value
                else AuditEventType.UPDATED
            )
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=event,
                action="authentication_attempt",
                resource_type="login_attempt",
                resource_id=str(attempt.id),
                credential_id=credential.id,
                account_id=account.id if account else None,
                metadata={"status": self._enum_value(attempt_data.status)},
            )
            await session.commit()
            return attempt

    async def create_token_lease(
        self, lease_data: TokenLeaseCreate, tenant_id: uuid.UUID, user_id: str
    ) -> TokenLease:
        async with self._session_scope() as session:
            credential = await self._tenant_entity(
                session, Credential, tenant_id, Credential.id == lease_data.credential_id
            )
            if credential is None:
                raise ValueError("Credential not found in tenant")
            lease = TokenLease(
                tenant_id=tenant_id,
                credential_id=credential.id,
                lease_token=self._token_digest(lease_data.lease_token),
                access_token=encrypt_data(lease_data.access_token).decode("ascii") if lease_data.access_token else None,
                expires_at=lease_data.expires_at,
                scopes=lease_data.scopes,
                lease_metadata=lease_data.lease_metadata,
            )
            session.add(lease)
            await session.flush()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.CREATED,
                action="token_lease_creation",
                resource_type="token_lease",
                resource_id=str(lease.id),
                credential_id=credential.id,
            )
            await session.commit()
            return lease

    async def get_token_lease(self, lease_token: str, tenant_id: uuid.UUID) -> Optional[TokenLease]:
        digest = self._token_digest(lease_token)
        async with self._session_scope() as session:
            return await self._tenant_entity(
                session,
                TokenLease,
                tenant_id,
                TokenLease.lease_token == digest,
                TokenLease.is_active.is_(True),
            )

    async def invalidate_token_lease(
        self,
        lease_token: str,
        tenant_id: uuid.UUID,
        user_id: str,
        reason: Optional[str] = None,
    ) -> bool:
        digest = self._token_digest(lease_token)
        async with self._session_scope() as session:
            lease = await self._tenant_entity(
                session, TokenLease, tenant_id, TokenLease.lease_token == digest
            )
            if lease is None:
                return False
            lease.is_active = False
            lease.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.EXPIRED,
                action="token_lease_invalidation",
                resource_type="token_lease",
                resource_id=str(lease.id),
                credential_id=lease.credential_id,
                metadata={"reason": reason} if reason else {},
            )
            await session.commit()
            return True

    async def discover_account_capabilities(
        self, account_id: uuid.UUID, tenant_id: uuid.UUID, user_id: str
    ) -> Optional[AccountCapabilityDiscovery]:
        async with self._session_scope() as session:
            account = await self._tenant_entity(
                session, ExternalAccount, tenant_id, ExternalAccount.id == account_id
            )
            if account is None:
                return None
            provider = await self._tenant_entity(
                session, ProviderDefinition, tenant_id, ProviderDefinition.id == account.provider_id
            )
            if provider is None:
                return None
            capabilities: List[AccountCapability] = []
            provider_key = provider.provider_id.lower()
            if provider.provider_type == ProviderType.OAUTH2.value:
                if "gmail" in provider_key or "google" in provider_key:
                    capabilities = [
                        AccountCapability.GMAIL_READ,
                        AccountCapability.GMAIL_SEND,
                        AccountCapability.CALENDAR_READ,
                        AccountCapability.CALENDAR_WRITE,
                        AccountCapability.DRIVE_READ,
                        AccountCapability.DRIVE_WRITE,
                    ]
                elif "github" in provider_key:
                    capabilities = [
                        AccountCapability.GITHUB_READ,
                        AccountCapability.GITHUB_WRITE,
                        AccountCapability.GITHUB_REPO,
                    ]
                elif "openai" in provider_key:
                    capabilities = [
                        AccountCapability.OPENAI_CHAT,
                        AccountCapability.OPENAI_EMBEDDINGS,
                    ]
            account.capabilities = [cap.value for cap in capabilities]
            account.last_verified_at = datetime.utcnow()
            account.updated_at = datetime.utcnow()
            await self._audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=AuditEventType.UPDATED,
                action="capability_discovery",
                resource_type="account",
                resource_id=str(account.id),
                account_id=account.id,
                provider_id=provider.id,
                metadata={"capabilities": account.capabilities},
            )
            await session.commit()
            return AccountCapabilityDiscovery(
                account_id=account.id,
                provider_id=provider.id,
                account_identifier=account.account_identifier,
                discovered_capabilities=capabilities,
                verified_at=account.last_verified_at,
                metadata={"provider_type": provider.provider_type},
            )

    async def get_credential_health(
        self, credential_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> Optional[CredentialHealthStatus]:
        credential = await self.get_credential(credential_id, tenant_id)
        if credential is None:
            return None
        issues: List[str] = []
        if credential.status in {
            CredentialStatus.EXPIRED.value,
            CredentialStatus.REFRESH_REQUIRED.value,
            CredentialStatus.INVALID.value,
            CredentialStatus.REVOKED.value,
        }:
            issues.append(f"Credential status is {credential.status}")
        if is_token_expired(credential.expires_at):
            issues.append("Token has expired")
        next_check = (
            datetime.utcnow() + timedelta(hours=credential.rotation_interval_hours)
            if credential.rotation_interval_hours
            else None
        )
        return CredentialHealthStatus(
            credential_id=credential.id,
            status=credential.status,
            health_score=calculate_health_score(credential),
            expires_at=credential.expires_at,
            needs_rotation=credential.status == CredentialStatus.REFRESH_REQUIRED.value,
            issues=issues,
            last_check=datetime.utcnow(),
            next_check=next_check,
        )

    async def list_credentials_needing_attention(
        self, tenant_id: uuid.UUID, limit: int = 100
    ) -> List[CredentialHealthStatus]:
        async with self._session_scope() as session:
            result = await session.execute(
                self._tenant_query(Credential, tenant_id).where(
                    or_(
                        Credential.status.in_(
                            [
                                CredentialStatus.EXPIRED.value,
                                CredentialStatus.REFRESH_REQUIRED.value,
                                CredentialStatus.INVALID.value,
                                CredentialStatus.REVOKED.value,
                            ]
                        ),
                        Credential.expires_at < datetime.utcnow(),
                    )
                ).limit(limit)
            )
            credentials = list(result.scalars().all())
        health: List[CredentialHealthStatus] = []
        for credential in credentials:
            item = await self.get_credential_health(credential.id, tenant_id)
            if item:
                health.append(item)
        return health

    async def get_credential_bindings(
        self, credential_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> List[CredentialBinding]:
        return await self.list_bindings(tenant_id=tenant_id, credential_id=credential_id)

    async def get_external_account_bindings(
        self, external_account_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> List[CredentialBinding]:
        return await self.list_bindings(tenant_id=tenant_id, external_account_id=external_account_id)

    async def get_audit_events(
        self,
        tenant_id: uuid.UUID,
        user_id: Optional[str] = None,
        credential_id: Optional[uuid.UUID] = None,
        account_id: Optional[uuid.UUID] = None,
        event_type: Optional[AuditEventType] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[CredentialAuditEvent]:
        async with self._session_scope() as session:
            query = self._tenant_query(CredentialAuditEvent, tenant_id)
            if user_id:
                query = query.where(CredentialAuditEvent.user_id == user_id)
            if credential_id:
                query = query.where(CredentialAuditEvent.credential_id == credential_id)
            if account_id:
                query = query.where(CredentialAuditEvent.account_id == account_id)
            if event_type:
                query = query.where(CredentialAuditEvent.event_type == event_type.value)
            result = await session.execute(
                query.order_by(CredentialAuditEvent.timestamp.desc()).limit(limit).offset(offset)
            )
            return list(result.scalars().all())

    async def get_audit_events_by_correlation_id(
        self, correlation_id: str, tenant_id: uuid.UUID
    ) -> List[CredentialAuditEvent]:
        async with self._session_scope() as session:
            result = await session.execute(
                self._tenant_query(CredentialAuditEvent, tenant_id).where(
                    CredentialAuditEvent.correlation_id == correlation_id
                )
            )
            return list(result.scalars().all())


_vault_service: CredentialVaultService | None = None


def get_credential_vault_service() -> CredentialVaultService:
    """One process-local Identity Vault service for all authenticated API ingress."""
    global _vault_service
    if _vault_service is None:
        _vault_service = CredentialVaultService()
    return _vault_service


__all__ = [
    "CredentialVaultService",
    "IdentityVaultConfig",
    "PluginCredentialConflict",
    "PluginCredentialDenied",
    "get_credential_vault_service",
]
