from __future__ import annotations

import uuid

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime import task_execution
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionResult,
    ChatExecutionStatus,
    ChatRuntimeMetadata,
)


@pytest.mark.asyncio
async def test_task_execution_delegates_to_chat_runtime_with_trusted_identity(monkeypatch):
    captured = {}

    class FakeRuntime:
        async def execute(self, request):
            captured["request"] = request
            return ChatExecutionResult(
                answer="completed",
                status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(
                    correlation_id=request.context.correlation_id,
                    response_source="test",
                ),
            )

    monkeypatch.setattr(task_execution, "get_chat_runtime", lambda: FakeRuntime())

    user = UserData(
        user_id="user-a",
        tenant_id="tenant-a",
        roles=["member"],
        permissions=["scheduler:read", "scheduler:write"],
    )
    task = {
        "id": "task-1",
        "name": "Research invoices",
        "description": "Find the April invoice and summarize it.",
        "primaryAgent": "research-agent",
        "primaryAgentInstructions": "Use only authorized sources.",
        "taskType": "research",
        "subAgents": [
            {
                "name": "Verifier",
                "instructions": "Verify the source.",
                "agentId": "verification-agent",
            }
        ],
    }

    result = await task_execution.execute_task_definition(
        task,
        user=user,
        request_id="request-ingress-1",
        correlation_id="correlation-ingress-1",
    )

    assert result.answer == "completed"
    request = captured["request"]
    assert request.context.user_id == "user-a"
    assert request.context.tenant_id == "tenant-a"
    assert request.context.roles == ["member"]
    assert request.context.permissions == ["scheduler:read", "scheduler:write"]
    assert request.context.authenticated_user is user
    assert request.context.request_id == "request-ingress-1"
    assert request.context.correlation_id == "correlation-ingress-1"
    assert str(uuid.UUID(request.context.session_id or "")) == request.context.session_id
    assert str(uuid.UUID(request.context.conversation_id or "")) == request.context.conversation_id
    assert not str(request.context.conversation_id).startswith("task:")
    assert request.preferred_provider is None
    assert request.preferred_model is None
    assert request.metadata["source"] == "saved_task"
    assert request.metadata["task_definition_id"] == "task-1"
    assert request.metadata["prompt_contract"] == "task-definition.v2"
    assert request.metadata["requested_agents"] == [
        "research-agent",
        "verification-agent",
    ]
    # Advisory declaration only: RuntimePolicy never grants agents without
    # verified delegation authority, so the task runs on the single-agent graph.
    assert request.metadata["agent_delegation"] is False
    assert request.metadata["force_graph"] is True
    assert "Find the April invoice" in request.messages[0]["content"]


@pytest.mark.asyncio
async def test_task_execution_internal_call_uses_one_fallback_identity(monkeypatch):
    captured = {}

    class FakeRuntime:
        async def execute(self, request):
            captured["request"] = request
            return ChatExecutionResult(
                answer="completed",
                status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(
                    correlation_id=request.context.correlation_id,
                ),
            )

    monkeypatch.setattr(task_execution, "get_chat_runtime", lambda: FakeRuntime())
    user = UserData(user_id="user-a", tenant_id="tenant-a")

    await task_execution.execute_task_definition(
        {
            "id": "task-1",
            "name": "x",
            "description": "y",
            "primaryAgent": "assistant",
        },
        user=user,
    )

    request = captured["request"]
    assert request.context.request_id
    assert request.context.correlation_id == request.context.request_id
    assert str(uuid.UUID(request.context.session_id or "")) == request.context.session_id
    assert str(uuid.UUID(request.context.conversation_id or "")) == request.context.conversation_id


@pytest.mark.asyncio
async def test_task_execution_rejects_missing_trusted_identity():
    user = UserData(user_id="", tenant_id="tenant-a")

    with pytest.raises(ValueError, match="user_id"):
        await task_execution.execute_task_definition(
            {"id": "task-1", "name": "x", "description": "y"},
            user=user,
        )

    user = UserData(user_id="user-a", tenant_id="default")
    with pytest.raises(ValueError, match="tenant_id"):
        await task_execution.execute_task_definition(
            {"id": "task-1", "name": "x", "description": "y"},
            user=user,
        )



@pytest.mark.asyncio
async def test_task_adapter_preserves_admitted_context_and_rejects_scope_drift(monkeypatch):
    from dataclasses import replace

    user = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    task = {"id": "task-1", "name": "x", "description": "y"}
    context = task_execution.build_task_execution_context(
        "task-1", user=user, request_id="request-1", correlation_id="corr-1",
    )
    calls = []

    class FakeRuntime:
        async def execute(self, request):
            calls.append(request.context)
            return ChatExecutionResult(
                answer="done", status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(correlation_id=request.context.correlation_id),
            )

    monkeypatch.setattr(task_execution, "get_chat_runtime", lambda: FakeRuntime())
    args = dict(user=user, request_id="request-1", correlation_id="corr-1")
    await task_execution.execute_task_definition(task, context=context, **args)
    assert len(calls) == 1 and calls[0] is context
    for invalid in (
        replace(context, tenant_id="tenant-b"),
        replace(context, request_id="different"),
        replace(context, authenticated_user=UserData(
            user_id="user-a", tenant_id="tenant-a", roles=["user"],
        )),
    ):
        with pytest.raises(PermissionError, match="task_execution_context_changed"):
            await task_execution.execute_task_definition(task, context=invalid, **args)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_live_search_task_executes_objective_with_typed_retrieval(monkeypatch):
    """A briefing task runs as the public search it describes, not a model chat."""
    captured = {}

    class FakeRuntime:
        async def execute(self, request):
            captured["request"] = request
            return ChatExecutionResult(
                answer="retrieved evidence", status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(correlation_id=request.context.correlation_id),
            )

    monkeypatch.setattr(task_execution, "get_chat_runtime", lambda: FakeRuntime())
    user = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    task = {
        "id": "task-news",
        "name": "curate the latest Jamaica news",
        "description": "curate the latest Jamaica news",
        "primaryAgent": "default_native_agent",
        "primaryAgentInstructions": "curate the latest Jamaica news",
        "taskType": "curate_the_latest_jamaica_news",
    }

    await task_execution.execute_task_definition(task, user=user)

    request = captured["request"]
    assert request.messages[0]["content"] == "curate the latest Jamaica news"
    assert request.search_retrieval_options.mode == "general"
    assert request.search_retrieval_options.prefer_recent is True
    assert request.metadata["prompt_contract"] == "task-live-search.v1"
    assert request.metadata["live_search_required"] is True
    assert request.metadata["force_graph"] is False
    assert request.metadata["agent_delegation"] is False
    assert request.metadata["requested_agents"] == ["default_native_agent"]


@pytest.mark.asyncio
async def test_live_search_task_with_verification_contract_keeps_structured_wrapper(monkeypatch):
    captured = {}

    class FakeRuntime:
        async def execute(self, request):
            captured["request"] = request
            return ChatExecutionResult(
                answer="{}", status=ChatExecutionStatus.OK,
                metadata=ChatRuntimeMetadata(correlation_id=request.context.correlation_id),
            )

    monkeypatch.setattr(task_execution, "get_chat_runtime", lambda: FakeRuntime())
    user = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    task = {
        "id": "task-news-schema",
        "name": "curate the latest Jamaica news",
        "description": "curate the latest Jamaica news",
        "primaryAgent": "default_native_agent",
        "verificationContract": {
            "version": "structured-output.v1",
            "schema": {"type": "object", "required": ["headline"]},
        },
    }

    await task_execution.execute_task_definition(task, user=user)
    request = captured["request"]
    assert request.search_retrieval_options is None
    assert request.metadata["prompt_contract"] == "task-definition.v2"
    assert "Execute the following saved task definition" in request.messages[0]["content"]
    assert "structured_content" in request.messages[0]["content"]
