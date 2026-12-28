"""Durable PostgreSQL repository for workspace automation provider selection (KAS-EXT-02B)."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderSelection,
    AutomationProviderSelectionConflictError,
    AutomationResourceOwnership,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope


def _require_tenant_uuid(tenant_id: str) -> str:
    raw = str(tenant_id or "").strip()
    try:
        return str(uuid.UUID(raw))
    except ValueError as exc:
        raise ValueError("valid_tenant_uuid_required") from exc


def _row_to_selection(row: Any, *, tenant_id: str) -> AutomationProviderSelection:
    return AutomationProviderSelection(
        tenant_id=tenant_id,
        task_provider_id=str(row.task_provider_id),
        workflow_provider_id=str(row.workflow_provider_id),
        scheduler_provider_id=str(row.scheduler_provider_id),
        editor_id=str(row.editor_id),
        revision=int(row.revision),
    )


class PostgresAutomationSelectionRepository:
    """Tenant-scoped, RLS-enforced PostgreSQL persistence for provider selection."""

    async def get_selection(self, tenant_id: str) -> AutomationProviderSelection:
        tid = _require_tenant_uuid(tenant_id)
        async with async_transaction_scope(tenant_id=tid) as session:
            result = await session.execute(
                text(
                    """
                    SELECT tenant_id, task_provider_id, workflow_provider_id,
                           scheduler_provider_id, editor_id, revision
                    FROM public.automation_provider_selections
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                    """
                ),
                {"tenant_id": tid},
            )
            row = result.first()
            if row is None:
                return AutomationProviderSelection(tenant_id=tid, revision=0)
            return _row_to_selection(row, tenant_id=tid)

    async def update_selection(
        self,
        *,
        tenant_id: str,
        actor_user_id: str,
        task_provider_id: str,
        workflow_provider_id: str,
        scheduler_provider_id: str,
        editor_id: str,
        expected_revision: int,
        correlation_id: str = "",
    ) -> AutomationProviderSelection:
        tid = _require_tenant_uuid(tenant_id)
        actor = str(actor_user_id or "").strip()
        if not actor:
            raise ValueError("actor_user_id_required")

        async with async_transaction_scope(tenant_id=tid) as session:
            existing_res = await session.execute(
                text(
                    """
                    SELECT tenant_id, task_provider_id, workflow_provider_id,
                           scheduler_provider_id, editor_id, revision
                    FROM public.automation_provider_selections
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                    FOR UPDATE
                    """
                ),
                {"tenant_id": tid},
            )
            existing = existing_res.first()

            if existing is None:
                prev_selection = AutomationProviderSelection(tenant_id=tid, revision=0)
                if expected_revision != 0:
                    raise AutomationProviderSelectionConflictError(
                        f"expected_revision {expected_revision} does not match unpersisted revision 0"
                    )
                new_revision = 1
                try:
                    inserted = await session.execute(
                        text(
                            """
                            INSERT INTO public.automation_provider_selections (
                                tenant_id, task_provider_id, workflow_provider_id,
                                scheduler_provider_id, editor_id, revision, updated_by
                            ) VALUES (
                                CAST(:tenant_id AS uuid), :task_provider_id, :workflow_provider_id,
                                :scheduler_provider_id, :editor_id, :revision, :updated_by
                            )
                            RETURNING tenant_id, task_provider_id, workflow_provider_id,
                                      scheduler_provider_id, editor_id, revision
                            """
                        ),
                        {
                            "tenant_id": tid,
                            "task_provider_id": task_provider_id,
                            "workflow_provider_id": workflow_provider_id,
                            "scheduler_provider_id": scheduler_provider_id,
                            "editor_id": editor_id,
                            "revision": new_revision,
                            "updated_by": actor,
                        },
                    )
                except IntegrityError as exc:
                    raise AutomationProviderSelectionConflictError(
                        "concurrent_initial_selection_conflict"
                    ) from exc
                updated_row = inserted.one()
            else:
                prev_selection = _row_to_selection(existing, tenant_id=tid)
                target_revision = expected_revision
                if target_revision != prev_selection.revision:
                    raise AutomationProviderSelectionConflictError(
                        f"expected_revision {target_revision} does not match current revision {prev_selection.revision}"
                    )
                new_revision = prev_selection.revision + 1
                updated = await session.execute(
                    text(
                        """
                        UPDATE public.automation_provider_selections
                        SET task_provider_id = :task_provider_id,
                            workflow_provider_id = :workflow_provider_id,
                            scheduler_provider_id = :scheduler_provider_id,
                            editor_id = :editor_id,
                            revision = :new_revision,
                            updated_by = :updated_by,
                            updated_at = now()
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND revision = :expected_revision
                        RETURNING tenant_id, task_provider_id, workflow_provider_id,
                                  scheduler_provider_id, editor_id, revision
                        """
                    ),
                    {
                        "tenant_id": tid,
                        "task_provider_id": task_provider_id,
                        "workflow_provider_id": workflow_provider_id,
                        "scheduler_provider_id": scheduler_provider_id,
                        "editor_id": editor_id,
                        "new_revision": new_revision,
                        "expected_revision": target_revision,
                        "updated_by": actor,
                    },
                )
                updated_row = updated.first()
                if updated_row is None:
                    raise AutomationProviderSelectionConflictError(
                        "concurrent_selection_update_conflict"
                    )

            next_selection = _row_to_selection(updated_row, tenant_id=tid)
            await session.execute(
                text(
                    """
                    INSERT INTO public.automation_provider_selection_audit (
                        tenant_id, actor_user_id, previous_revision, new_revision,
                        previous_selection, new_selection, correlation_id
                    ) VALUES (
                        CAST(:tenant_id AS uuid), :actor_user_id, :previous_revision, :new_revision,
                        CAST(:previous_selection AS jsonb), CAST(:new_selection AS jsonb), :correlation_id
                    )
                    """
                ),
                {
                    "tenant_id": tid,
                    "actor_user_id": actor,
                    "previous_revision": prev_selection.revision,
                    "new_revision": next_selection.revision,
                    "previous_selection": json.dumps(prev_selection.model_dump()),
                    "new_selection": json.dumps(next_selection.model_dump()),
                    "correlation_id": str(correlation_id or ""),
                },
            )
            return next_selection

    async def record_resource_ownership(
        self,
        *,
        tenant_id: str,
        resource_kind: str,
        resource_id: str,
        provider_id: str,
        installation_id: str,
        connection_id: str,
    ) -> AutomationResourceOwnership:
        tid = _require_tenant_uuid(tenant_id)
        async with async_transaction_scope(tenant_id=tid) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO public.automation_resource_ownership (
                        tenant_id, resource_kind, resource_id,
                        provider_id, installation_id, connection_id
                    ) VALUES (
                        CAST(:tenant_id AS uuid), :resource_kind, :resource_id,
                        :provider_id, :installation_id, :connection_id
                    )
                    ON CONFLICT (tenant_id, resource_kind, resource_id) DO NOTHING
                    """
                ),
                {
                    "tenant_id": tid,
                    "resource_kind": resource_kind,
                    "resource_id": resource_id,
                    "provider_id": provider_id,
                    "installation_id": installation_id,
                    "connection_id": connection_id,
                },
            )
            res = await session.execute(
                text(
                    """
                    SELECT tenant_id, resource_kind, resource_id,
                           provider_id, installation_id, connection_id
                    FROM public.automation_resource_ownership
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND resource_kind = :resource_kind
                      AND resource_id = :resource_id
                    """
                ),
                {
                    "tenant_id": tid,
                    "resource_kind": resource_kind,
                    "resource_id": resource_id,
                },
            )
            row = res.one()
            if (row.provider_id, row.installation_id, row.connection_id) != (
                provider_id, installation_id, connection_id
            ):
                raise ValueError("resource_ownership_conflict")
            return AutomationResourceOwnership(
                tenant_id=str(row.tenant_id),
                resource_kind=str(row.resource_kind),
                resource_id=str(row.resource_id),
                provider_id=str(row.provider_id),
                installation_id=str(row.installation_id),
                connection_id=str(row.connection_id),
            )

    async def resolve_resource_ownership(
        self,
        *,
        tenant_id: str,
        resource_kind: str,
        resource_id: str,
    ) -> Optional[AutomationResourceOwnership]:
        tid = _require_tenant_uuid(tenant_id)
        async with async_transaction_scope(tenant_id=tid) as session:
            res = await session.execute(
                text(
                    """
                    SELECT tenant_id, resource_kind, resource_id,
                           provider_id, installation_id, connection_id
                    FROM public.automation_resource_ownership
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND resource_kind = :resource_kind
                      AND resource_id = :resource_id
                    """
                ),
                {
                    "tenant_id": tid,
                    "resource_kind": resource_kind,
                    "resource_id": resource_id,
                },
            )
            row = res.first()
            if row is None:
                return None
            return AutomationResourceOwnership(
                tenant_id=str(row.tenant_id),
                resource_kind=str(row.resource_kind),
                resource_id=str(row.resource_id),
                provider_id=str(row.provider_id),
                installation_id=str(row.installation_id),
                connection_id=str(row.connection_id),
            )

    async def list_audit(self, tenant_id: str, *, limit: int = 20) -> List[Dict[str, Any]]:
        tid = _require_tenant_uuid(tenant_id)
        async with async_transaction_scope(tenant_id=tid) as session:
            res = await session.execute(
                text(
                    """
                    SELECT id, tenant_id, actor_user_id, previous_revision, new_revision,
                           previous_selection, new_selection, correlation_id, recorded_at
                    FROM public.automation_provider_selection_audit
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                    ORDER BY recorded_at DESC
                    LIMIT :limit
                    """
                ),
                {"tenant_id": tid, "limit": limit},
            )
            return [
                {
                    "id": str(row.id),
                    "tenant_id": str(row.tenant_id),
                    "actor_user_id": str(row.actor_user_id),
                    "previous_revision": int(row.previous_revision),
                    "new_revision": int(row.new_revision),
                    "previous_selection": row.previous_selection,
                    "new_selection": row.new_selection,
                    "correlation_id": str(row.correlation_id),
                    "recorded_at": row.recorded_at.isoformat() if row.recorded_at else None,
                }
                for row in res.fetchall()
            ]


__all__ = ["PostgresAutomationSelectionRepository"]
