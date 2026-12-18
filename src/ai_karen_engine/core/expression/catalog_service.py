"""Authenticated lifecycle for inert Expression definitions; never an executor."""
from __future__ import annotations

import logging
from dataclasses import replace
from uuid import UUID
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.auth.auth_service import get_auth_service
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.core.ai_runtime.capability_registry import get_capability_registry
from ai_karen_engine.core.expression.catalog import Scope, ScopedExpression, discover_expressions, system_expressions
from ai_karen_engine.core.expression.contracts import ExpressionDefinition, ExpressionPreference, MAX_EXPRESSION_VERSION
from ai_karen_engine.core.expression.preference_bindings import (
    PreferenceProjection, PreferenceScope, patch_binding, project_preferences,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.persistence.repositories.expression_definition_repository import (
    ExpressionDefinitionRepository,
)

logger = logging.getLogger(__name__)


def _identity(context: ChatExecutionContext) -> tuple[UUID, UUID]:
    principal = context.require_authenticated_user()
    try:
        tenant, actor = UUID(principal.tenant_id), UUID(principal.user_id)
    except (TypeError, ValueError, AttributeError) as exc:
        raise PermissionError("Explicit authenticated scope required") from exc
    if not tenant.int or not actor.int:
        raise PermissionError("Explicit authenticated scope required")
    return tenant, actor


async def _authorize(
    session: AsyncSession, context: ChatExecutionContext, *,
    permission: Permission | None = None, workspace_write: bool = False,
    project_management: bool = False,
) -> frozenset[Permission]:
    # Reuse the original signed-session fence. Keep its account/session locks
    # until the metadata read or write commits; no second auth mechanism.
    await context.revalidate_runtime_attachment_session(db_session=session)
    principal = context.require_authenticated_user()
    allowed: frozenset[Permission] = frozenset()
    if permission is not None or project_management:
        manager = get_rbac_manager()
        auth = await get_auth_service()
        account = await auth.lock_user_account_in_transaction(
            user_id=principal.user_id, tenant_id=principal.tenant_id,
            db_session=session,
        )
        if account is None:
            raise PermissionError("Account unavailable")
        fresh = UserData(
            user_id=str(account.id), tenant_id=str(account.tenant_id),
            roles=[str(getattr(role, "value", role)) for role in account.roles],
        )
        allowed = frozenset(
            candidate for candidate in (Permission.EXPRESSION_MANAGE_OWN, Permission.EXPRESSION_MANAGE_WORKSPACE)
            if manager.has_permission(principal, candidate) and manager.has_permission(fresh, candidate)
        )
        if permission is not None and permission not in allowed:
            raise PermissionError("Expression management permission denied")
    # Workspace writers take the exclusive tenant lock directly. Never
    # upgrade two simultaneous shared locks into an exclusive lock.
    tenant_lock = "FOR UPDATE" if workspace_write else "FOR SHARE"
    active = (await session.execute(text(f"""
        SELECT id FROM public.tenants
        WHERE id = CAST(:tenant AS uuid) AND is_active IS TRUE
        {tenant_lock}
    """), {"tenant": principal.tenant_id})).scalar_one_or_none()
    if active is None:
        raise PermissionError("Tenant unavailable")
    return allowed


class ExpressionCatalogService:
    def __init__(self, repository: ExpressionDefinitionRepository | None = None) -> None:
        self._repository = repository or ExpressionDefinitionRepository()

    async def list_visible(self, *, context: ChatExecutionContext) -> tuple[ScopedExpression, ...]:
        tenant, actor = _identity(context)
        async with async_transaction_scope(str(tenant), user_id=str(actor)) as session:
            await _authorize(session, context)
            custom = await self._repository.list_visible(
                session, tenant_id=tenant, actor_id=actor,
            )
            system = system_expressions()
            try:
                for record in system:
                    record.definition.validate_capability_references(get_capability_registry())
            except ValueError as exc:
                raise RuntimeError("System Expression capability registration unavailable") from exc
            return discover_expressions(
                (*system, *custom), tenant_id=tenant, user_id=actor,
            )

    async def put(
        self, *, context: ChatExecutionContext, scope: Literal["personal", "workspace"], expression_id: str,
        expected_version: int, name: str, purpose: str,
        required_capabilities: tuple[str, ...], optional_capabilities: tuple[str, ...],
        enabled: bool,
    ) -> ScopedExpression:
        tenant, actor = _identity(context)
        if scope not in ("personal", "workspace"):
            raise ValueError("Only personal and workspace definitions can be edited")
        if type(expected_version) is not int or not 0 <= expected_version < MAX_EXPRESSION_VERSION:
            raise ValueError("Invalid expected Expression version")
        definition = ExpressionDefinition(
            expression_id=expression_id, version=expected_version + 1,
            name=name, purpose=purpose, required_capabilities=required_capabilities,
            optional_capabilities=optional_capabilities,
        )
        record = ScopedExpression(
            definition, scope, tenant, actor if scope == "personal" else None, enabled,
        )
        permission = (Permission.EXPRESSION_MANAGE_OWN if scope == "personal"
                      else Permission.EXPRESSION_MANAGE_WORKSPACE)
        async with async_transaction_scope(str(tenant), user_id=str(actor)) as session:
            await _authorize(session, context, permission=permission)
            definition.validate_capability_references(get_capability_registry())
            saved = await self._repository.put(
                session, record=record, actor_id=actor, expected_version=expected_version,
            )
        logger.info("expression.definition.committed", extra={
            "tenant_id": str(tenant), "user_id": str(actor), "scope": scope,
            "expression_id": expression_id, "version": saved.definition.version,
            "correlation_id": context.correlation_id,
        })
        return saved


    async def _binding_target(
        self, session: AsyncSession, *, tenant: UUID, actor: UUID,
        definition_scope: Scope, expression_id: str,
    ) -> ScopedExpression:
        if definition_scope == "system":
            record = next((item for item in system_expressions()
                           if item.definition.expression_id == expression_id), None)
        else:
            record = await self._repository.get_visible_for_binding(
                session, tenant_id=tenant, actor_id=actor,
                scope=definition_scope, expression_id=expression_id,
            )
        if record is None:
            raise ExpressionNotFound("Expression not found")
        if record.definition.expression_id == "conversation":
            raise ValueError("Conversation uses the canonical model selection")
        return record

    async def get_preferences(
        self, *, context: ChatExecutionContext, definition_scope: Scope, expression_id: str,
    ) -> PreferenceProjection:
        tenant, actor = _identity(context)
        async with async_transaction_scope(str(tenant), user_id=str(actor)) as session:
            allowed = await _authorize(session, context, project_management=True)
            record = await self._binding_target(session, tenant=tenant, actor=actor,
                                               definition_scope=definition_scope, expression_id=expression_id)
            personal, workspace = await self._repository.read_preference_containers(
                session, tenant_id=tenant, actor_id=actor,
            )
            projection = project_preferences(record, personal_container=personal, workspace_container=workspace,
                                             tenant_id=tenant, actor_id=actor)
            return self._with_management(projection, allowed)

    async def put_preference(
        self, *, context: ChatExecutionContext, definition_scope: Scope, expression_id: str,
        preference_scope: PreferenceScope, expected_definition_version: int,
        expected_revision: int, preference: ExpressionPreference,
    ) -> PreferenceProjection:
        tenant, actor = _identity(context)
        if preference_scope not in ("personal", "workspace"):
            raise ValueError("Invalid preference scope")
        permission = (Permission.EXPRESSION_MANAGE_OWN if preference_scope == "personal"
                      else Permission.EXPRESSION_MANAGE_WORKSPACE)
        async with async_transaction_scope(str(tenant), user_id=str(actor)) as session:
            allowed = await _authorize(session, context, permission=permission,
                                       workspace_write=preference_scope == "workspace", project_management=True)
            record = await self._binding_target(session, tenant=tenant, actor=actor,
                                               definition_scope=definition_scope, expression_id=expression_id)
            personal, workspace = await self._repository.read_preference_containers(
                session, tenant_id=tenant, actor_id=actor,
            )
            current = personal if preference_scope == "personal" else workspace
            updated, binding = patch_binding(
                current, record, tenant_id=tenant, actor_id=actor, preference_scope=preference_scope,
                expected_revision=expected_revision, expected_definition_version=expected_definition_version,
                preference=preference,
            )
            if preference.mode in ("automatic", "custom"):
                record.definition.validate_capability_references(get_capability_registry())
            if preference.mode == "custom":
                # This slice accepts configured shared provider IDs only.
                # Personal Vault connection IDs require their own scoped catalog
                # integration; never treat an arbitrary ID as a credential grant.
                from ai_karen_engine.config.llm_provider_config import get_provider_config_manager

                if preference.provider is None:
                    raise ValueError("Custom Expression preference requires a provider")
                provider = get_provider_config_manager().get_provider(preference.provider)
                if provider is None or not provider.enabled:
                    raise ValueError("Expression provider is not configured or enabled")
            if preference_scope == "personal":
                personal = updated
            else:
                workspace = updated
            projection = project_preferences(record, personal_container=personal, workspace_container=workspace,
                                             tenant_id=tenant, actor_id=actor)
            await self._repository.write_preference_block(
                session, tenant_id=tenant, actor_id=actor, preference_scope=preference_scope, updated=updated,
            )
        logger.info("expression.preference.committed", extra={
            "tenant_id": str(tenant), "user_id": str(actor), "scope": preference_scope,
            "definition_scope": definition_scope, "expression_id": expression_id,
            "definition_version": projection.definition_version, "revision": binding.revision,
            "correlation_id": context.correlation_id,
        })
        return self._with_management(projection, allowed)

    @staticmethod
    def _with_management(projection: PreferenceProjection, allowed: frozenset[Permission]) -> PreferenceProjection:
        return replace(
            projection,
            can_manage_personal=Permission.EXPRESSION_MANAGE_OWN in allowed,
            can_manage_workspace=(projection.definition_scope != "personal"
                                  and Permission.EXPRESSION_MANAGE_WORKSPACE in allowed),
        )


class ExpressionNotFound(LookupError):
    """No visible exact definition in this principal's catalog."""
