"""Authenticated lifecycle for inert Expression definitions; never an executor."""
from __future__ import annotations

import logging
from uuid import UUID
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.auth.auth_service import get_auth_service
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.core.ai_runtime.capability_registry import get_capability_registry
from ai_karen_engine.core.expression.catalog import ScopedExpression, discover_expressions
from ai_karen_engine.core.expression.contracts import ExpressionDefinition, MAX_EXPRESSION_VERSION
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
    permission: Permission | None = None,
) -> None:
    # Reuse the original signed-session fence. Keep its account/session locks
    # until the metadata read or write commits; no second auth mechanism.
    await context.revalidate_runtime_attachment_session(db_session=session)
    principal = context.require_authenticated_user()
    if permission is not None:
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
        if not (manager.has_permission(principal, permission)
                and manager.has_permission(fresh, permission)):
            raise PermissionError("Expression management permission denied")
    active = (await session.execute(text("""
        SELECT id FROM public.tenants
        WHERE id = CAST(:tenant AS uuid) AND is_active IS TRUE
        FOR SHARE
    """), {"tenant": principal.tenant_id})).scalar_one_or_none()
    if active is None:
        raise PermissionError("Tenant unavailable")


def system_expressions() -> tuple[ScopedExpression, ...]:
    """Only the foundational definition; no declaration is runtime readiness."""
    return (ScopedExpression(
        ExpressionDefinition(
            "conversation", 1, "Conversation", "General conversation and assistance",
            ("chat.generate",),
        ), "system",
    ),)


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
            return discover_expressions(
                (*system_expressions(), *custom), tenant_id=tenant, user_id=actor,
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
