from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request

from ai_karen_engine.api_routes.automation import tasks
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionResult,
    ChatExecutionStatus,
    ChatRuntimeMetadata,
)
from ai_karen_engine.services.automation.definitions import AutomationNotFoundError
from ai_karen_engine.services.automation.execution import SavedTaskExecution


def _record(task_id: str = "task-a") -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": task_id,
        "name": "Saved task",
        "description": "Do the work",
        "primaryAgent": "assistant",
        "primaryAgentInstructions": "",
        "taskType": "saved_task",
        "subAgents": [],
        "lastRun": None,
        "status": "Pending",
        "created_at": now,
        "updated_at": now,
        "lastError": None,
        "runCount": 0,
        "runtimeTaskId": None,
    }


def _request() -> Request:
    request = Request({"type": "http"})
    request.state.request_id = "request-ingress-1"
    request.state.correlation_id = "correlation-ingress-1"
    return request


class FakeDefinitions:
    async def get_task(self, task_id, *, user):
        if user.tenant_id != "tenant-a" or task_id != "task-a":
            raise AutomationNotFoundError("Task not found")
        return _record(task_id)

    async def list_tasks(self, *, user, status=None, agent_name=None):
        if user.tenant_id == "tenant-a":
            return [_record()]
        return []

    async def delete_task(self, task_id, *, user):
        if user.tenant_id != "tenant-a":
            raise AutomationNotFoundError("Task not found")


@pytest.mark.asyncio
async def test_list_tasks_delegates_tenant_scope_to_definition_authority(monkeypatch):
    monkeypatch.setattr(
        tasks,
        "get_automation_definition_service",
        lambda: FakeDefinitions(),
    )
    result = await tasks.list_tasks(
        status=None,
        agent_name=None,
        user=UserData(user_id="user-a", tenant_id="tenant-a"),
    )
    assert [task.id for task in result] == ["task-a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["get", "delete"])
async def test_cross_tenant_definition_access_is_hidden(operation, monkeypatch):
    monkeypatch.setattr(
        tasks,
        "get_automation_definition_service",
        lambda: FakeDefinitions(),
    )
    user = UserData(user_id="user-b", tenant_id="tenant-b")

    with pytest.raises(HTTPException) as exc_info:
        if operation == "get":
            await tasks.get_task("task-a", user=user)
        else:
            await tasks.delete_task("task-a", user=user)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_execute_task_preserves_ingress_identity(monkeypatch):
    key = uuid4()

    async def execute(task_id, *, user, idempotency_key, request_id=None, correlation_id=None):
        assert idempotency_key == key
        assert task_id == "task-a"
        assert user.tenant_id == "tenant-a"
        assert request_id == "request-ingress-1"
        assert correlation_id == "correlation-ingress-1"
        result = ChatExecutionResult(
            answer="real runtime result",
            status=ChatExecutionStatus.OK,
            metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
        )
        record = _record(task_id)
        record["status"] = "ReviewRequired"
        record["runtimeTaskId"] = correlation_id
        return SavedTaskExecution(task=record, result=result)

    monkeypatch.setattr(tasks, "execute_saved_task", execute)

    response = await tasks.execute_task(
        "task-a",
        request=_request(),
        execution_request=tasks.TaskExecutionRequest(idempotency_key=key),
        user=UserData(user_id="user-a", tenant_id="tenant-a"),
    )

    assert response["runtime_task_id"] == "correlation-ingress-1"
    assert response["response"] == "real runtime result"
    assert response["status"] == "ReviewRequired"
    assert "review required" in response["message"].lower()


@pytest.mark.asyncio
async def test_execute_task_propagates_cancellation(monkeypatch):
    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(tasks, "execute_saved_task", cancel)

    with pytest.raises(asyncio.CancelledError):
        await tasks.execute_task(
            "task-a",
            request=_request(),
            execution_request=tasks.TaskExecutionRequest(idempotency_key=uuid4()),
            user=UserData(user_id="user-a", tenant_id="tenant-a"),
        )


@pytest.mark.asyncio
async def test_create_task_denies_unentitled_principal_before_registry_or_database(monkeypatch):
    from ai_karen_engine.services.automation.definitions import AutomationDefinitionService

    class ForbiddenRepository:
        async def create_task(self, **kwargs):
            pytest.fail("Denied creation must not write")

    service = AutomationDefinitionService(repository=ForbiddenRepository())

    async def forbidden_normalize(*args, **kwargs):
        pytest.fail("Denied creation must not resolve an agent")

    monkeypatch.setattr(service, "_normalize_task_record", forbidden_normalize)
    monkeypatch.setattr(tasks, "get_automation_definition_service", lambda: service)
    with pytest.raises(HTTPException) as exc_info:
        await tasks.create_task(
            tasks.TaskDefinitionRequest(name="Task", description="Work", primaryAgent="research"),
            user=UserData(user_id="user-a", tenant_id="tenant-a", roles=["readonly"]),
        )
    assert exc_info.value.status_code == 403



@pytest.mark.asyncio
async def test_manual_execute_http_requires_issued_session_principal(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from ai_karen_engine.auth import auth_middleware
    from ai_karen_engine.core.security.auth_config import auth_config

    principal = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    principal._runtime_session_witness = (principal, object())
    authenticated = []
    executions = []
    bypass = False
    payload = principal

    async def authenticate(request, *, issue_witness=False):
        assert issue_witness is True
        authenticated.append(request)
        return payload

    key = uuid4()

    async def execute(task_id, *, user, idempotency_key, request_id, correlation_id):
        assert idempotency_key == key
        assert user is principal
        executions.append(task_id)
        record = _record(task_id)
        record["status"] = "ReviewRequired"
        return SavedTaskExecution(
            task=record,
            result=ChatExecutionResult(
                answer="done", status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(correlation_id=correlation_id),
            ),
        )

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: bypass)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticate)
    monkeypatch.setattr(tasks, "execute_saved_task", execute)
    app = FastAPI()
    app.include_router(tasks.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        url = tasks.router.prefix + "/task-a/execute"
        response = await client.post(url, json={"idempotency_key": str(key)})
        assert response.status_code == 200, response.text
        assert executions == ["task-a"]
        missing = await client.post(url, json={})
        assert missing.status_code == 422
        invalid = await client.post(url, json={"idempotency_key": "not-a-uuid"})
        assert invalid.status_code == 422
        payload = dict(principal)
        response = await client.post(url, json={"idempotency_key": str(key)})
        assert response.status_code == 401
        bypass = True
        response = await client.post(url, json={"idempotency_key": str(key)})
        assert response.status_code == 403
    assert len(authenticated) == 4
    assert executions == ["task-a"]



@pytest.mark.asyncio
@pytest.mark.parametrize("same_task", [True, False])
async def test_consumed_request_never_reports_runtime_success(monkeypatch, same_task):
    from ai_karen_engine.services.automation.execution import TaskExecutionRequestConflict

    attempt = str(uuid4())

    async def replay(*args, **kwargs):
        raise TaskExecutionRequestConflict(execution_id=attempt if same_task else None)

    monkeypatch.setattr(tasks, "execute_saved_task", replay)
    with pytest.raises(HTTPException) as raised:
        await tasks.execute_task(
            "task-a", request=_request(),
            execution_request=tasks.TaskExecutionRequest(idempotency_key=uuid4()),
            user=UserData(user_id="user-a", tenant_id="tenant-a"),
        )
    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == "execution_request_consumed"
    assert raised.value.detail.get("execution_id") == (attempt if same_task else None)
    assert "response" not in raised.value.detail
