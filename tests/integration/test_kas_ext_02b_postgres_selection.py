"""Live PostgreSQL proof for KAS-EXT-02B under non-privileged RLS role."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderSelectionConflictError,
)
from ai_karen_engine.extensions.automation.selection_repository import (
    PostgresAutomationSelectionRepository,
)
from ai_karen_engine.persistence.postgres import get_postgres_engine
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope


def _postgres_configured() -> bool:
    return bool(os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL"))


pytestmark = pytest.mark.skipif(
    not _postgres_configured(),
    reason="DATABASE_URL / POSTGRES_URL required for live PostgreSQL proof",
)


@pytest.fixture
async def clean_postgres_pool():
    try:
        yield
    finally:
        await get_postgres_engine().async_engine.dispose()


async def _ensure_migration_96_applied() -> None:
    migration_sql = Path(
        "supabase/migrations/20261226010000_96_automation_provider_selection.sql"
    ).read_text(encoding="utf-8")
    engine = get_postgres_engine()
    async with engine.async_session_factory() as session:
        # Execute migration idempotently if local DB hasn't run it yet
        raw_conn = await session.connection()
        driver_conn = await raw_conn.get_raw_connection()
        await driver_conn.driver_connection.execute(migration_sql)
        await session.commit()


@pytest.mark.asyncio
async def test_kas_ext_02b_non_privileged_rls_cas_and_audit(clean_postgres_pool):
    await _ensure_migration_96_applied()
    repo = PostgresAutomationSelectionRepository()
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    actor = str(uuid.uuid4())

    # 1. Unpersisted default starts at revision 0
    initial = await repo.get_selection(tenant_a)
    assert initial.revision == 0
    assert initial.task_provider_id == "karen-tasks"

    # 2. CAS revision 0 -> 1 succeeds and writes atomic audit row
    rev1 = await repo.update_selection(
        tenant_id=tenant_a,
        actor_user_id=actor,
        task_provider_id="karen-tasks",
        workflow_provider_id="karen-jobs",
        scheduler_provider_id="karen-scheduler",
        editor_id="karen-studio",
        expected_revision=0,
        correlation_id="corr-init",
    )
    assert rev1.revision == 1

    # 3. Stale expected_revision=0 fails with AutomationProviderSelectionConflictError
    with pytest.raises(AutomationProviderSelectionConflictError):
        await repo.update_selection(
            tenant_id=tenant_a,
            actor_user_id=actor,
            task_provider_id="karen-tasks",
            workflow_provider_id="karen-jobs",
            scheduler_provider_id="karen-scheduler",
            editor_id="karen-studio",
            expected_revision=0,
        )

    # 4. CAS revision 1 -> 2 succeeds
    rev2 = await repo.update_selection(
        tenant_id=tenant_a,
        actor_user_id=actor,
        task_provider_id="karen-tasks",
        workflow_provider_id="karen-jobs",
        scheduler_provider_id="karen-scheduler",
        editor_id="karen-studio",
        expected_revision=1,
        correlation_id="corr-rev2",
    )
    assert rev2.revision == 2

    audit_rows = await repo.list_audit(tenant_a)
    assert len(audit_rows) >= 2
    assert audit_rows[0]["previous_revision"] == 1
    assert audit_rows[0]["new_revision"] == 2

    # 5. Resource ownership stays pinned even if workspace default changes
    owned = await repo.record_resource_ownership(
        tenant_id=tenant_a,
        resource_kind="workflow",
        resource_id="wf-pinned-1",
        provider_id="karen-jobs",
        installation_id="builtin:karen-jobs",
        connection_id=f"builtin:builtin:karen-jobs:{tenant_a}:karen-jobs",
    )
    assert owned.provider_id == "karen-jobs"
    resolved = await repo.resolve_resource_ownership(
        tenant_id=tenant_a,
        resource_kind="workflow",
        resource_id="wf-pinned-1",
    )
    assert resolved is not None
    assert resolved.connection_id == owned.connection_id

    # 6. Non-privileged `authenticated` role RLS isolation proof:
    # Tenant B session cannot read Tenant A's selection, audit, or ownership
    async with async_transaction_scope(tenant_id=tenant_b) as session:
        role_exists = (
            await session.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = 'authenticated'")
            )
        ).first()
        if role_exists is not None:
            await session.execute(text("SET LOCAL ROLE authenticated"))
        sel_rows = (
            await session.execute(
                text("SELECT tenant_id FROM public.automation_provider_selections")
            )
        ).fetchall()
        audit_b = (
            await session.execute(
                text("SELECT tenant_id FROM public.automation_provider_selection_audit")
            )
        ).fetchall()
        own_b = (
            await session.execute(
                text("SELECT tenant_id FROM public.automation_resource_ownership")
            )
        ).fetchall()
        assert all(str(r.tenant_id) != tenant_a for r in sel_rows)
        assert all(str(r.tenant_id) != tenant_a for r in audit_b)
        assert all(str(r.tenant_id) != tenant_a for r in own_b)

    # Cleanup test rows for tenant_a
    async with async_transaction_scope(tenant_id=tenant_a) as session:
        await session.execute(
            text("DELETE FROM public.automation_resource_ownership WHERE tenant_id = CAST(:tid AS uuid)"),
            {"tid": tenant_a},
        )
        await session.execute(
            text("DELETE FROM public.automation_provider_selection_audit WHERE tenant_id = CAST(:tid AS uuid)"),
            {"tid": tenant_a},
        )
        await session.execute(
            text("DELETE FROM public.automation_provider_selections WHERE tenant_id = CAST(:tid AS uuid)"),
            {"tid": tenant_a},
        )
