from __future__ import annotations

import asyncio
from uuid import uuid4
from types import SimpleNamespace

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionResult,
    ChatExecutionStatus,
    ChatRuntimeMetadata,
)
from ai_karen_engine.services.automation import execution
from ai_karen_engine.services.auth.auth_service import UserStatus


@pytest.fixture
def fresh_execution_principal(monkeypatch):
    async def fresh(*, user_id, tenant_id, db_session):
        assert db_session is not None
        return UserData(user_id=user_id, tenant_id=tenant_id, roles=["user"])

    monkeypatch.setattr(execution, "resolve_scheduled_principal", fresh)


@pytest.fixture(autouse=True)
def persisted_task_source(monkeypatch):
    from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient

    async def lock(session, *, item_id, claim_token, tenant_id):
        return {"tenant_id": tenant_id, "created_by": "user-a",
                "job_type": "Task", "target_id": "task-a"}

    monkeypatch.setattr(PostgresQueueClient, "lock_automation_dispatch_claim", staticmethod(lock))


class FakeRepository:
    def __init__(self):
        self.completed = []
        self.claims = []
        self.request_keys = []

    def in_transaction(self):
        return True

    async def mark_task_running(
        self, task_id, tenant_id, *, claim_token, lease_seconds, created_by,
        authorize_claim, idempotency_key=None, authorize_source=None,
    ):
        await authorize_claim(self)
        if authorize_source is not None:
            await authorize_source(self)
            await authorize_source(self)
        self.claims.append((task_id, tenant_id, claim_token, lease_seconds))
        self.request_keys.append(idempotency_key)
        if task_id == "missing":
            return None
        return {
            "id": task_id,
            "name": "Saved task",
            "description": "Do work",
            "primaryAgent": "agent-a",
            "primaryAgentInstructions": "",
            "taskType": "saved_task",
            "subAgents": [],
            "tenant_id": tenant_id,
        }

    async def get_task(self, task_id, tenant_id, *, created_by=None):
        return None if task_id == "missing" else {"id": task_id}

    async def renew_task_claim(
        self, task_id, tenant_id, *, claim_token, lease_seconds,
    ):
        return True

    async def complete_task(
        self,
        task_id,
        tenant_id,
        *,
        claim_token,
        status,
        last_error,
        runtime_task_id=None,
        result_receipt=None,
    ):
        record = {
            "id": task_id,
            "status": status,
            "lastError": last_error,
            "runtimeTaskId": runtime_task_id,
        }
        self.completed.append(record)
        return record


@pytest.mark.asyncio
async def test_saved_task_execution_persists_runtime_identity(monkeypatch, fresh_execution_principal):
    repo = FakeRepository()

    async def runtime(task, *, user, request_id=None, correlation_id=None):
        assert task["primaryAgent"] == "agent-a"
        assert user.tenant_id == "tenant-a"
        assert request_id == "request-a"
        assert correlation_id == "corr-a"
        return ChatExecutionResult(
            answer="done",
            status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )

    monkeypatch.setattr(execution, "execute_task_definition", runtime)
    outcome = await execution._execute_scheduled_saved_task("task-a", source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())), occurrence_key=execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture"),
        user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]),
        request_id="request-a",
        correlation_id="corr-a",
        repository=repo,
    )

    assert outcome.task["status"] == "ReviewRequired"
    assert repo.completed[-1]["status"] == "ReviewRequired"
    assert repo.completed[-1]["runtimeTaskId"] == "corr-a"


@pytest.mark.asyncio
async def test_saved_task_cancellation_is_terminal(monkeypatch, fresh_execution_principal):
    repo = FakeRepository()

    async def runtime(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(execution, "execute_task_definition", runtime)

    with pytest.raises(asyncio.CancelledError):
        await execution._execute_scheduled_saved_task("task-a", source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())), occurrence_key=execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture"),
            user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]),
            repository=repo,
        )

    assert repo.completed[-1]["status"] == "Failed"
    assert repo.completed[-1]["lastError"] == "Task execution cancelled"


@pytest.mark.asyncio
async def test_scheduled_principal_uses_fresh_database_backed_roles(monkeypatch):
    account = SimpleNamespace(
        id="user-a",
        email="user@example.com",
        username="user-a",
        roles=["user", "operator"],
        tenant_id="tenant-a",
        full_name="User A",
        preferences={},
        is_verified=True,
        status=UserStatus.ACTIVE,
    )

    class FakeAuth:
        def __init__(self):
            self.list_calls = 0

        async def list_users(self, *, tenant_id, limit, offset):
            self.list_calls += 1
            assert tenant_id == "tenant-a"
            assert offset == 0
            return [account]

        async def get_user_by_id(self, user_id):
            raise AssertionError("cache-backed lookup must not authorize schedules")

    auth = FakeAuth()

    async def auth_service():
        return auth

    monkeypatch.setattr(execution, "get_auth_service", auth_service)

    principal = await execution.resolve_scheduled_principal(
        user_id="user-a",
        tenant_id="tenant-a",
    )

    assert principal.user_id == "user-a"
    assert principal.tenant_id == "tenant-a"
    assert principal.roles == ["user", "operator"]
    assert auth.list_calls == 1


@pytest.mark.asyncio
async def test_scheduled_principal_fails_closed_when_fresh_user_is_absent(monkeypatch):
    class FakeAuth:
        async def list_users(self, *, tenant_id, limit, offset):
            return []

    async def auth_service():
        return FakeAuth()

    monkeypatch.setattr(execution, "get_auth_service", auth_service)

    with pytest.raises(execution.AutomationPrincipalUnavailable):
        await execution.resolve_scheduled_principal(
            user_id="stale-user",
            tenant_id="tenant-a",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("original,fresh", [
    ({"roles": ["readonly"]}, {"roles": ["user"]}),
    ({"permissions": ["task_definition:create_own"]}, {"roles": ["user"]}),
    ({"roles": ["user"], "is_active": False}, {"roles": ["user"]}),
    ({"roles": ["user"], "is_verified": False}, {"roles": ["user"]}),
    ({"roles": ["user"]}, {"roles": ["readonly"]}),
    ({"roles": ["user"]}, {"roles": ["user"], "is_active": False}),
    ({"roles": ["user"]}, {"roles": ["user"], "is_verified": False}),
    ({"roles": ["user", "admin"]}, {"roles": ["user"]}),
    ({"roles": ["user"], "permissions": ["admin:system"]}, {"roles": ["user"]}),
    ({"roles": ["user"]}, {"roles": ["user"], "tenant_id": "tenant-b"}),
    ({"roles": ["user"]}, {"roles": ["user"], "user_id": "user-b"}),
])
async def test_saved_task_denies_original_or_revoked_authority_before_claim(monkeypatch, original, fresh):
    repo = FakeRepository()
    identity = {"user_id": "user-a", "tenant_id": "tenant-a"}
    async def resolve(**_kwargs):
        return UserData(**{**identity, **fresh})
    async def forbidden(*_args, **_kwargs):
        pytest.fail("Denied principal reached runtime")
    monkeypatch.setattr(execution, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(execution, "execute_task_definition", forbidden)
    with pytest.raises(execution.AutomationTaskExecutionForbidden):
        await execution._execute_scheduled_saved_task("task-a", source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())), occurrence_key=execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture"), user=UserData(**{**identity, **original}), repository=repo,
        )
    assert repo.claims == []
    assert repo.completed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error,expected", [
    (execution.AutomationPrincipalUnavailable("missing"), execution.AutomationTaskExecutionForbidden),
    (RuntimeError("auth down"), execution.AutomationExecutionError),
])
async def test_saved_task_fresh_authority_failure_never_claims(monkeypatch, error, expected):
    repo = FakeRepository()
    async def resolve(**_kwargs):
        raise error
    monkeypatch.setattr(execution, "resolve_scheduled_principal", resolve)
    with pytest.raises(expected):
        await execution._execute_scheduled_saved_task("task-a", source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())), occurrence_key=execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture"), user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]),
            repository=repo,
        )
    assert repo.claims == []
    assert repo.completed == []


@pytest.mark.asyncio
async def test_fresh_account_cannot_expand_original_execution_authority(monkeypatch):
    repo = FakeRepository()
    original = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    async def resolve(**_kwargs):
        return UserData(user_id="user-a", tenant_id="tenant-a", roles=["user", "admin"])
    async def runtime(_task, *, user, request_id, correlation_id):
        assert user is original
        assert user.roles == ["user"]
        assert "admin:system" not in user.permissions
        return ChatExecutionResult(
            answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )
    monkeypatch.setattr(execution, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(execution, "execute_task_definition", runtime)
    result = await execution._execute_scheduled_saved_task("task-a", source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())), occurrence_key=execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture"), user=original, repository=repo)
    assert result.task["status"] == "ReviewRequired"
    assert len(repo.claims) == 1



@pytest.mark.asyncio
async def test_transactional_principal_lookup_uses_canonical_account_lock(monkeypatch):
    transaction = object()
    account = SimpleNamespace(
        id="user-a", email="user@example.com", username="user-a",
        roles=["user"], tenant_id="tenant-a", full_name="User A",
        preferences={}, is_verified=True, status=UserStatus.ACTIVE,
    )

    class FakeAuth:
        async def lock_user_account_in_transaction(self, *, user_id, tenant_id, db_session):
            assert (user_id, tenant_id) == ("user-a", "tenant-a")
            assert db_session is transaction
            return account

        async def list_users(self, **kwargs):
            pytest.fail("Transactional admission must not use a separate read")

    async def auth_service():
        return FakeAuth()

    monkeypatch.setattr(execution, "get_auth_service", auth_service)
    principal = await execution.resolve_scheduled_principal(
        user_id="user-a", tenant_id="tenant-a", db_session=transaction,
    )
    assert principal.user_id == "user-a"
    assert principal.tenant_id == "tenant-a"
    assert principal.roles == ["user"]



@pytest.mark.asyncio
async def test_manual_task_requires_session_before_claim(monkeypatch):
    repo = FakeRepository()

    async def forbidden(*args, **kwargs):
        pytest.fail("Sessionless manual task reached runtime")

    monkeypatch.setattr(execution, "execute_task_definition", forbidden)
    with pytest.raises(execution.AutomationTaskExecutionForbidden):
        await execution.execute_saved_task(
            "task-a", user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]),
            repository=repo, idempotency_key=uuid4(),
        )
    assert repo.claims == [] and repo.completed == []


@pytest.mark.asyncio
async def test_manual_claim_and_runtime_share_exact_context(monkeypatch):
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

    repo = FakeRepository()
    original = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    admitted = []

    async def guard(context, *, db_session):
        assert db_session is repo
        assert context.authenticated_user is original
        admitted.append(context)

    async def runtime(task, *, user, request_id, correlation_id, context):
        assert context is admitted[0]
        assert user is original
        assert context.request_id == request_id
        assert context.correlation_id == correlation_id
        return ChatExecutionResult(
            answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )

    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_task_execution_session", guard)
    monkeypatch.setattr(execution, "execute_task_definition", runtime)
    result = await execution.execute_saved_task(
        "task-a", user=original, repository=repo, idempotency_key=uuid4(),
    )
    assert result.task["status"] == "ReviewRequired"
    assert len(admitted) == len(repo.claims) == 1



@pytest.mark.asyncio
async def test_scheduled_request_reaches_shared_receipt_authority(monkeypatch, fresh_execution_principal):
    repo = FakeRepository()
    user = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    key = execution.legacy_queue_occurrence_key(
        tenant_id="tenant-a", owner_id="user-a", item_id="persisted-item",
    )

    async def runtime(task, *, user, request_id, correlation_id):
        return ChatExecutionResult(answer="done", status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id))

    monkeypatch.setattr(execution, "execute_task_definition", runtime)
    await execution._execute_scheduled_saved_task(
        "task-a", user=user, repository=repo, occurrence_key=key,
        source_claim=execution.ScheduledSourceClaim("queue", "persisted-item", str(uuid4())),
    )
    assert repo.request_keys == [key]
    with pytest.raises(ValueError, match="stable scheduled occurrence"):
        await execution._execute_scheduled_saved_task(
            "task-a", user=user, repository=repo, occurrence_key=uuid4(),
            source_claim=execution.ScheduledSourceClaim("queue", "persisted-item", str(uuid4())),
        )
    assert repo.request_keys == [key]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_source", ["expired", "wrong_owner", "wrong_target", "wrong_occurrence"])
async def test_scheduled_source_rejection_never_reaches_runtime(monkeypatch, fresh_execution_principal, bad_source):
    from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient
    repo = FakeRepository()
    user = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    key = execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="fixture")

    async def lock(session, *, item_id, claim_token, tenant_id):
        assert session is repo
        if bad_source == "expired":
            return None
        return {"tenant_id": tenant_id,
                "created_by": "other" if bad_source == "wrong_owner" else "user-a",
                "job_type": "Task",
                "target_id": "other" if bad_source == "wrong_target" else "task-a"}

    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid scheduler source reached runtime")

    monkeypatch.setattr(PostgresQueueClient, "lock_automation_dispatch_claim", staticmethod(lock))
    monkeypatch.setattr(execution, "execute_task_definition", forbidden)
    if bad_source == "wrong_occurrence":
        key = execution.legacy_queue_occurrence_key(tenant_id="tenant-a", owner_id="user-a", item_id="other")
    with pytest.raises(execution.ScheduledSourceClaimLost):
        await execution._execute_scheduled_saved_task(
            "task-a", user=user, repository=repo, occurrence_key=key,
            source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())),
        )
    assert repo.claims == [] and repo.request_keys == [] and repo.completed == []


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        (None, execution.AutomationTargetNotFound),
        ({"id": "task-a", "status": "ReviewRequired"}, execution.AutomationTaskAwaitingReview),
        ({"id": "task-a", "status": "Running"}, execution.AutomationTaskBusy),
        ({"id": "task-a", "status": "Pending"}, execution.AutomationTaskBusy),
    ],
)
def test_claim_conflict_classifies_review_state_separately(task, expected):
    error = execution.claim_busy_error(task)
    assert isinstance(error, expected)
    if expected is execution.AutomationTaskAwaitingReview:
        assert "awaiting review" in str(error)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "answer", "expected_reason"),
    [
        (ChatExecutionStatus.OK, "   ", "runtime_execution_failed"),
        (ChatExecutionStatus.GATE, "blocked by policy", "runtime_gate"),
    ],
)
async def test_empty_or_gated_delivery_is_failed_not_reviewed(
    monkeypatch, fresh_execution_principal, status, answer, expected_reason,
):
    """Refusals and empty reports are never recorded as reviewable success."""
    repo = FakeRepository()

    async def runtime(task, *, user, request_id=None, correlation_id=None):
        return ChatExecutionResult(
            answer=answer,
            status=status,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id or "corr"),
        )

    monkeypatch.setattr(execution, "execute_task_definition", runtime)
    with pytest.raises(execution.AutomationExecutionError):
        await execution._execute_scheduled_saved_task(
            "task-a",
            source_claim=execution.ScheduledSourceClaim("queue", "fixture", str(uuid4())),
            occurrence_key=execution.legacy_queue_occurrence_key(
                tenant_id="tenant-a", owner_id="user-a", item_id="fixture",
            ),
            user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]),
            repository=repo,
        )
    record = repo.completed[-1]
    assert record["status"] == "Failed"
    assert record["lastError"] == expected_reason
