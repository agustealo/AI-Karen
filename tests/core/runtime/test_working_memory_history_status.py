"""KPERSONAL-01B: working-memory conversation history failure classification."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatExecutionRequest, ChatRuntime
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision, ExecutionTopology


def _make_context() -> MagicMock:
    ctx = MagicMock()
    ctx.request_id = "req-01b"
    ctx.correlation_id = "corr-01b"
    ctx.tenant_id = "tenant-01b"
    ctx.user_id = "user-01b"
    ctx.session_id = "sess-01b"
    ctx.conversation_id = "conv-01b"
    ctx.has_runtime_attachment_scope.return_value = False
    return ctx


@pytest.mark.asyncio
async def test_failed_history_retrieval_sets_unavailable_not_empty() -> None:
    runtime = ChatRuntime()
    request = ChatExecutionRequest(
        context=_make_context(),
        messages=[{"role": "user", "content": "Where am I right now?"}],
        metadata={},
    )
    mock_gateway = AsyncMock()
    mock_history = MagicMock()
    mock_history.status = "failed"
    mock_history.success = False
    mock_history.reason = "database_timeout"
    mock_history.messages = []
    mock_gateway.load_history.return_value = mock_history
    runtime._conversation_gateway = mock_gateway

    with patch.object(runtime, "_freeze_persona_snapshot") as mock_snap:
        snap = MagicMock()
        snap.status = "ready"
        snap.memory_filter_required = False
        mock_snap.return_value = snap

        await runtime._prepare_conversation_continuation(request)

    assert request.metadata["conversation_history_status"] == "unavailable"
    assert request.metadata["conversation_history_reason"] == "database_timeout"
    assert request.metadata["history_message_count"] == 0


@pytest.mark.asyncio
async def test_successful_empty_history_still_sets_empty() -> None:
    runtime = ChatRuntime()
    request = ChatExecutionRequest(
        context=_make_context(),
        messages=[{"role": "user", "content": "Hello"}],
        metadata={},
    )
    mock_gateway = AsyncMock()
    mock_history = MagicMock()
    mock_history.status = "success"
    mock_history.success = True
    mock_history.messages = []
    mock_gateway.load_history.return_value = mock_history
    runtime._conversation_gateway = mock_gateway

    with patch.object(runtime, "_freeze_persona_snapshot") as mock_snap:
        snap = MagicMock()
        snap.status = "ready"
        snap.memory_filter_required = False
        mock_snap.return_value = snap

        await runtime._prepare_conversation_continuation(request)

    assert request.metadata["conversation_history_status"] == "empty"
    assert request.metadata["history_message_count"] == 0


@pytest.mark.asyncio
async def test_unavailable_history_disclosed_in_prompt_discourse_guidance() -> None:
    runtime = ChatRuntime()
    request = ChatExecutionRequest(
        context=_make_context(),
        messages=[{"role": "user", "content": "What did we decide earlier?"}],
        metadata={"conversation_history_status": "unavailable"},
    )
    decision = ExecutionDecision(
        topology=ExecutionTopology.DIRECT,
        intent="general.chat",
        reason_codes=["direct"],
        memory_recall_required=False,
        token_budget=4096,
    )

    with patch.object(runtime, "_freeze_persona_snapshot") as mock_snap:
        snap = MagicMock()
        snap.status = "ready"
        snap.tone = "warm"
        snap.verbosity = "concise"
        snap.language_style = "natural"
        mock_snap.return_value = snap

        messages, telemetry = await runtime._assemble_prompt_with_telemetry(request, decision)

    assert telemetry["conversation_history_status"] == "unavailable"
    joined = "\n".join(str(m.get("content", "")) for m in messages)
    assert "Conversation history unavailable" in joined
