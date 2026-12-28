"""Live PostgreSQL proof for KAS-EXT-02B under non-privileged RLS role."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderSelectionConflictError,
)
from ai_karen_engine.extensions.automation.gateway import AutomationGateway
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.persistence.repositories.automation_repository import SqlAutomationRepository
from ai_karen_engine.services.job_service import JobService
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


async def _require_migrations_applied() -> None:
    # Tests do not run DDL on a shared local database. Use the existing migration
    # authority before launching this suite.
    async with async_transaction_scope() as session:
        relation = await session.scalar(text(
            "SELECT to_regclass('public.automation_provider_selections')"
        ))
        trigger_count = await session.scalar(text("""
            SELECT count(*) FROM pg_trigger
            WHERE tgname IN ('automation_pin_native_task',
                             'automation_pin_native_workflow',
                             'automation_pin_native_schedule')
              AND NOT tgisinternal AND tgenabled = 'O'
        """))
        assert relation is not None, "Apply migration 96 before this proof"
        assert trigger_count == 3, "Apply migration 97 before this proof"


async def _assert_authenticated_role(session) -> None:
    await session.execute(text("SET LOCAL ROLE authenticated"))
    row = (await session.execute(text("""
        SELECT current_user AS role, rolsuper, rolbypassrls FROM pg_roles
        WHERE rolname = current_user
    """))).one()
    assert row.role == "authenticated" and not row.rolsuper and not row.rolbypassrls


@pytest.mark.asyncio
async def test_kas_ext_02b_non_privileged_rls_cas_and_audit(clean_postgres_pool):
    await _require_migrations_applied()
    repo = PostgresAutomationSelectionRepository()
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    actor = str(uuid.uuid4())

    try:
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

        # Persist a changed selection in this isolated random tenant, then resolve
        # through a new gateway instance. This is a repository proof, not a live
        # external provider admission.
        changed = await repo.update_selection(
            tenant_id=tenant_a, actor_user_id=actor, task_provider_id="karen-tasks",
            workflow_provider_id="test-external-default",
            scheduler_provider_id="karen-scheduler", editor_id="karen-studio",
            expected_revision=2,
        )
        assert changed.revision == 3
        gateway = AutomationGateway(selection_repository=PostgresAutomationSelectionRepository())
        assert (await gateway.get_selection_async(tenant_a)).workflow_provider_id == "test-external-default"
        _, connection, _ = await gateway.resolve_workflow_for_resource_async(
            tenant_id=tenant_a, resource_id="wf-pinned-1"
        )
        assert connection.provider_id == "karen-jobs"
        with pytest.raises(ValueError, match="resource_ownership_unresolved"):
            await gateway.resolve_workflow_for_resource_async(
                tenant_id=tenant_b, resource_id="wf-pinned-1"
            )

        # RLS must prove positive visibility and then negative visibility under
        # the exact non-privileged role, not an optional role switch.
        async with async_transaction_scope(tenant_id=tenant_a) as session:
            await _assert_authenticated_role(session)
            for table in ("automation_provider_selections",
                          "automation_provider_selection_audit",
                          "automation_resource_ownership"):
                assert await session.scalar(text(
                    f"SELECT count(*) FROM public.{table} WHERE tenant_id = CAST(:tid AS uuid)"
                ), {"tid": tenant_a}) > 0

        async with async_transaction_scope(tenant_id=tenant_b) as session:
            await _assert_authenticated_role(session)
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
    finally:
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

@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("KAREN_KAS_NATIVE_PROOF") != "1",
    reason="Requires explicit opt-in and a dedicated local test tenant/user",
)
async def test_native_creation_atomically_pins_ownership(clean_postgres_pool):
    """No provider is inferred from selection; native insert and ownership are atomic.

    Uses an explicitly provisioned disposable local account. This test proves
    JobService creation and actual repository writes, not HTTP authentication
    or a live model run. Schedule is disabled and never executes.
    """
    await _require_migrations_applied()
    tenant = str(uuid.UUID(os.environ["KAREN_KAS_TEST_TENANT_ID"]))
    owner = str(uuid.UUID(os.environ["KAREN_KAS_TEST_USER_ID"]))
    principal = UserData(user_id=owner, tenant_id=tenant, roles=["user"],
                         username="kas-proof", email="kas-proof@example.invalid",
                         is_active=True, is_verified=True)
    tag = uuid.uuid4().hex
    task_id, schedule_id, conflict_id = (
        f"kas-proof-task-{tag}", f"kas-proof-schedule-{tag}", f"kas-proof-conflict-{tag}"
    )
    job_id = None
    automation = SqlAutomationRepository()
    repo = PostgresAutomationSelectionRepository()
    job_service = JobService(repository=automation)
    task_record = {
        "id": task_id, "name": f"KAS proof {tag}", "description": "Never execute",
        "primaryAgent": "kas-proof-unused", "taskType": "research",
    }
    try:
        # The real canonical repository inserts task rows; actual JobService
        # validates and creates a manual job from the owned saved task.
        await automation.create_task(tenant_id=tenant, created_by=owner, record=task_record)
        job = await job_service.create_job(
            {"name": f"KAS proof {tag}", "description": "Never execute",
             "tasks": [{"task_id": task_id}]}, user_context=principal,
        )
        job_id = job["id"]
        await automation.create_cron(
            tenant_id=tenant, created_by=owner,
            record={"id": schedule_id, "taskName": f"KAS proof {tag}",
                    "schedule": "0 7 * * *", "type": "Job", "targetId": job_id,
                    "enabled": False, "action": "execute"},
            next_run_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        for kind, resource_id, provider in (
            ("task", task_id, "karen-tasks"),
            ("workflow", job_id, "karen-jobs"),
            ("schedule", schedule_id, "karen-scheduler"),
        ):
            binding = await repo.resolve_resource_ownership(
                tenant_id=tenant, resource_kind=kind, resource_id=resource_id
            )
            assert binding is not None
            assert binding.provider_id == provider
            assert binding.installation_id == f"builtin:{provider}"
            assert binding.connection_id == f"builtin:builtin:{provider}:{tenant}:{provider}"

        gateway = AutomationGateway(selection_repository=repo)
        _, conn, resolved_id = await gateway.resolve_workflow_for_resource_async(
            tenant_id=tenant, resource_id=job_id
        )
        assert conn.provider_id == "karen-jobs" and resolved_id == job_id

        # A conflicting binding must roll back the native resource insert.
        await repo.record_resource_ownership(
            tenant_id=tenant, resource_kind="task", resource_id=conflict_id,
            provider_id="test-other", installation_id="test-install",
            connection_id="test-connection",
        )
        with pytest.raises(IntegrityError):
            await automation.create_task(tenant_id=tenant, created_by=owner,
                                         record={**task_record, "id": conflict_id})
        assert await automation.get_task(conflict_id, tenant, created_by=owner) is None
        with pytest.raises(ValueError, match="resource_ownership_conflict"):
            await repo.record_resource_ownership(
                tenant_id=tenant, resource_kind="task", resource_id=task_id,
                provider_id="test-other", installation_id="test-install",
                connection_id="test-connection",
            )
    finally:
        # Delete only uniquely named fixtures; no tenant deletion or schema DDL.
        await automation.delete_cron(schedule_id, tenant, created_by=owner)
        if job_id is not None:
            await automation.delete_job(job_id, tenant, created_by=owner)
        await automation.delete_task(task_id, tenant, created_by=owner)
        async with async_transaction_scope(tenant, user_id=owner) as session:
            await session.execute(text("""
                DELETE FROM public.automation_resource_ownership
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND resource_id = ANY(CAST(:ids AS text[]))
            """), {"tenant": tenant, "ids": [task_id, schedule_id, conflict_id]
                                      + ([job_id] if job_id is not None else [])})
