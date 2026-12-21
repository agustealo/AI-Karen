from __future__ import annotations

import copy
import json
from datetime import timezone
from types import SimpleNamespace

import pytest

from ai_karen_engine.services.auth.auth_service import UserStatus
from ai_karen_engine.services.automation.legacy_job_migration import (
    LegacyAutomationMigrationError,
    LegacyAutomationMigrationRequired,
    assert_legacy_job_cutover_complete,
    migrate_legacy_jobs,
)

TENANT_ID = "00000000-0000-0000-0000-000000000001"
USER_ID = "00000000-0000-0000-0000-000000000002"


class FakeAuth:
    def __init__(self, tenant_id=TENANT_ID):
        self.account = SimpleNamespace(
            id=USER_ID,
            tenant_id=tenant_id,
            status=UserStatus.ACTIVE,
        )

    async def list_users(self, *, tenant_id, limit, offset):
        if tenant_id != self.account.tenant_id:
            return []
        return [self.account]


class FakeRepository:
    """In-memory double that preserves the repository transaction contract."""

    def __init__(self):
        self.jobs = {}
        self.tasks = {}
        self.fail_after_task_insert = False

    async def get_job(self, job_id, tenant_id, *, created_by=None):
        record = self.jobs.get(job_id)
        if not record or record["tenant_id"] != tenant_id:
            return None
        if created_by is not None and record["created_by"] != created_by:
            return None
        return copy.deepcopy(record)

    async def get_task(self, task_id, tenant_id, *, created_by=None):
        record = self.tasks.get(task_id)
        if not record or record["tenant_id"] != tenant_id:
            return None
        if created_by is not None and record["created_by"] != created_by:
            return None
        return copy.deepcopy(record)

    async def create_legacy_job_bundle(
        self, *, tenant_id, created_by, task_records, job_record,
    ):
        before_jobs = copy.deepcopy(self.jobs)
        before_tasks = copy.deepcopy(self.tasks)
        try:
            for task in task_records:
                existing = self.tasks.get(task["id"])
                if existing is not None:
                    if existing["created_by"] != created_by or any(
                        existing.get(field) != task.get(field)
                        for field in (
                            "name", "description", "primaryAgent",
                            "primaryAgentInstructions", "taskType",
                        )
                    ):
                        raise ValueError("task collision")
                else:
                    stored = copy.deepcopy(task)
                    stored.update({"tenant_id": tenant_id, "created_by": created_by})
                    self.tasks[task["id"]] = stored
            if self.fail_after_task_insert:
                raise RuntimeError("simulated job insert failure")

            existing_job = self.jobs.get(job_record["id"])
            already_present = existing_job is not None
            if existing_job is not None:
                if existing_job["created_by"] != created_by or any(
                    existing_job.get(field) != job_record.get(field)
                    for field in ("name", "description", "tasks", "trigger", "status")
                ):
                    raise ValueError("job collision")
            else:
                stored_job = copy.deepcopy(job_record)
                stored_job.update({"tenant_id": tenant_id, "created_by": created_by})
                self.jobs[job_record["id"]] = stored_job
            return {"already_present": already_present}
        except Exception:
            self.jobs = before_jobs
            self.tasks = before_tasks
            raise


def _write_legacy(
    path,
    *,
    status="Pending",
    agent="assistant",
    tasks=None,
    extra=None,
):
    payload = {
        "job_keep_id": {
            "id": "job_keep_id",
            "name": "Legacy job",
            "description": "Preserve me",
            "tasks": tasks or [
                {"name": "Step", "agent": agent, "instructions": "Do the step"},
            ],
            "trigger": "Manual Run",
            "status": status,
            "last_results": [{"step": "old", "success": True}],
            "created_at": "2026-09-01T12:00:00",
            "updated_at": "2026-09-01T12:10:00",
        }
    }
    if extra:
        payload["job_keep_id"].update(extra)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _resolver(_agent_id):
    return True


def test_nonempty_legacy_store_blocks_silent_cutover(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, status="Running")

    with pytest.raises(LegacyAutomationMigrationRequired):
        assert_legacy_job_cutover_complete(source)


@pytest.mark.asyncio
async def test_migration_creates_saved_task_references_and_removes_source_after_verification(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(
        source,
        tasks=[
            {"name": "First", "agent": "assistant", "instructions": "Do first"},
            {"name": "Second", "agent": "assistant", "instructions": "Do second"},
        ],
    )
    repo = FakeRepository()

    result = await migrate_legacy_jobs(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        source_path=source,
        repository=repo,
        auth_service=FakeAuth(),
        agent_mapping={"assistant": "analyst"},
        agent_resolver=_resolver,
    )

    assert result.imported == 1
    assert result.already_present == 0
    assert result.removed_source is True
    assert not source.exists()
    job = repo.jobs["job_keep_id"]
    assert job["tenant_id"] == TENANT_ID
    assert job["created_by"] == USER_ID
    assert [step.keys() for step in job["tasks"]] == [{"task_id"}, {"task_id"}]
    assert [repo.tasks[step["task_id"]]["primaryAgent"] for step in job["tasks"]] == [
        "analyst", "analyst",
    ]
    assert job["last_results"] == [{"step": "old", "success": True}]
    assert job["created_at"].tzinfo == timezone.utc
    assert job["updated_at"].tzinfo == timezone.utc


@pytest.mark.asyncio
async def test_migration_is_idempotent_when_source_is_retained(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source)
    repo = FakeRepository()
    kwargs = {
        "tenant_id": TENANT_ID,
        "user_id": USER_ID,
        "source_path": source,
        "repository": repo,
        "auth_service": FakeAuth(),
        "agent_mapping": {"assistant": "analyst"},
        "agent_resolver": _resolver,
        "remove_source": False,
    }

    first = await migrate_legacy_jobs(**kwargs)
    second = await migrate_legacy_jobs(**kwargs)

    assert first.imported == 1 and first.already_present == 0
    assert second.imported == 0 and second.already_present == 1
    assert source.exists()
    assert len(repo.jobs) == 1 and len(repo.tasks) == 1


@pytest.mark.asyncio
async def test_migration_refuses_running_or_unreconciled_jobs_and_keeps_source(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, status="Running")

    with pytest.raises(LegacyAutomationMigrationError, match="active or unreconciled"):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=FakeRepository(),
            auth_service=FakeAuth(),
            agent_mapping={"assistant": "analyst"},
            agent_resolver=_resolver,
        )

    assert source.exists()


@pytest.mark.asyncio
async def test_placeholder_agent_requires_explicit_mapping(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, agent="Configured Agent")

    with pytest.raises(LegacyAutomationMigrationError, match="explicit registered agent mapping"):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=FakeRepository(),
            auth_service=FakeAuth(),
            agent_resolver=_resolver,
        )
    assert source.exists()


@pytest.mark.asyncio
async def test_migration_rejects_malformed_timestamp_and_keeps_source(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, extra={"created_at": "not-a-timestamp"})

    with pytest.raises(LegacyAutomationMigrationError, match="invalid created_at timestamp"):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=FakeRepository(),
            auth_service=FakeAuth(),
            agent_mapping={"assistant": "analyst"},
            agent_resolver=_resolver,
        )

    assert source.exists()


@pytest.mark.asyncio
async def test_atomic_bundle_rolls_back_task_insert_on_job_failure(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, agent="assistant")
    repo = FakeRepository()
    repo.fail_after_task_insert = True

    with pytest.raises(LegacyAutomationMigrationError, match="Durable migration failed"):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=repo,
            auth_service=FakeAuth(),
            agent_mapping={"assistant": "analyst"},
            agent_resolver=_resolver,
        )

    assert repo.jobs == {}
    assert repo.tasks == {}
    assert source.exists()


@pytest.mark.asyncio
async def test_migration_refuses_foreign_existing_job_and_keeps_source(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, agent="assistant")
    repo = FakeRepository()
    repo.jobs["job_keep_id"] = {
        "id": "job_keep_id",
        "name": "Other owner's job",
        "description": "Do not overwrite",
        "tasks": [],
        "trigger": "Manual Run",
        "status": "Pending",
        "tenant_id": TENANT_ID,
        "created_by": "00000000-0000-0000-0000-000000000099",
    }

    with pytest.raises(LegacyAutomationMigrationError, match="Durable migration failed"):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=repo,
            auth_service=FakeAuth(),
            agent_mapping={"assistant": "analyst"},
            agent_resolver=_resolver,
        )

    assert source.exists()


@pytest.mark.asyncio
async def test_abandoned_attempt_identity_is_preserved(tmp_path):
    source = tmp_path / "automation_jobs.json"
    attempt = "00000000-0000-0000-0000-000000000099"
    _write_legacy(
        source,
        status="Abandoned",
        agent="assistant",
        extra={"abandoned_execution_id": attempt},
    )
    repo = FakeRepository()

    await migrate_legacy_jobs(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        source_path=source,
        repository=repo,
        auth_service=FakeAuth(),
        agent_mapping={"assistant": "analyst"},
        agent_resolver=_resolver,
        remove_source=False,
    )

    assert repo.jobs["job_keep_id"]["status"] == "Abandoned"
    assert repo.jobs["job_keep_id"]["abandoned_execution_id"] == attempt


@pytest.mark.asyncio
async def test_migration_refuses_owner_from_another_tenant_and_keeps_source(tmp_path):
    source = tmp_path / "automation_jobs.json"
    _write_legacy(source, agent="assistant")

    with pytest.raises(LegacyAutomationMigrationError):
        await migrate_legacy_jobs(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            source_path=source,
            repository=FakeRepository(),
            auth_service=FakeAuth(
                tenant_id="00000000-0000-0000-0000-000000000099"
            ),
            agent_mapping={"assistant": "analyst"},
            agent_resolver=_resolver,
        )

    assert source.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping", [
    {},
    {"01": {"task_id": "task-a", "keep_instructions": True}},
    {"0": {"task_id": "task-a", "keep_instructions": "true"}},
    {"0": {"task_id": " task-a", "keep_instructions": True}},
    {"0": {"task_id": "task-a"}},
    {"0": {"task_id": "task-a", "keep_instructions": False, "agent": "arbitrary"}},
])
async def test_postgres_recovery_refuses_ambiguous_mapping(mapping):
    from ai_karen_engine.services.automation.legacy_job_migration import recover_postgres_job_references

    with pytest.raises(LegacyAutomationMigrationError, match="mapping|step index"):
        await recover_postgres_job_references(
            tenant_id=TENANT_ID, user_id=USER_ID, job_id="legacy", step_mapping=mapping,
            repository=object(),
        )


@pytest.mark.asyncio
async def test_postgres_recovery_requires_apply_confirmation():
    from ai_karen_engine.services.automation.legacy_job_migration import recover_postgres_job_references

    with pytest.raises(LegacyAutomationMigrationError, match="quiescence/backup"):
        await recover_postgres_job_references(
            tenant_id=TENANT_ID, user_id=USER_ID, job_id="legacy",
            step_mapping={"0": {"task_id": "task-a", "keep_instructions": False}},
            expected_revision="a" * 64, repository=object(),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("verified,authorized", [(True, True), (False, True), (True, False)])
async def test_postgres_recovery_rechecks_owner_entitlement_in_transaction(monkeypatch, verified, authorized):
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.services.automation import execution, definitions
    from ai_karen_engine.services.automation.legacy_job_migration import recover_postgres_job_references

    session = object()
    principal = UserData(user_id=USER_ID, tenant_id=TENANT_ID, is_active=True, is_verified=verified)
    observed = []

    async def resolve(*, user_id, tenant_id, db_session):
        assert (user_id, tenant_id, db_session) == (USER_ID, TENANT_ID, session)
        return principal

    def require(user):
        assert user is principal
        observed.append("authorization")
        if not authorized:
            raise PermissionError("task_definition_create_not_authorized")

    class Repo:
        async def recover_legacy_job_references(self, job_id, tenant_id, **kwargs):
            assert (job_id, tenant_id, kwargs["created_by"]) == ("legacy", TENANT_ID, USER_ID)
            assert kwargs["expected_revision"] is None
            await kwargs["authorize_recovery"](session)
            observed.append("planned")
            return {"status": "planned"}

    monkeypatch.setattr(execution, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(definitions, "_require_task_creation", require)
    args = dict(tenant_id=TENANT_ID, user_id=USER_ID, job_id="legacy",
                step_mapping={"0": {"task_id": "task-a", "keep_instructions": False}}, repository=Repo())
    if verified and authorized:
        assert await recover_postgres_job_references(**args) == {"status": "planned"}
        assert observed == ["authorization", "planned"]
    else:
        with pytest.raises(LegacyAutomationMigrationError):
            await recover_postgres_job_references(**args)
        assert "planned" not in observed


@pytest.mark.asyncio
async def test_postgres_recovery_driver_details_are_not_exposed():
    from sqlalchemy.exc import SQLAlchemyError
    from ai_karen_engine.services.automation.legacy_job_migration import recover_postgres_job_references

    class Repo:
        async def recover_legacy_job_references(self, *args, **kwargs):
            raise SQLAlchemyError("driver failure: raw private legacy instructions")

    with pytest.raises(LegacyAutomationMigrationError, match="verify persisted state") as exc:
        await recover_postgres_job_references(
            tenant_id=TENANT_ID, user_id=USER_ID, job_id="legacy",
            step_mapping={"0": {"task_id": "task-a", "keep_instructions": False}}, repository=Repo(),
        )
    assert "private" not in str(exc.value)
    assert exc.value.__suppress_context__
