"""Regression tests for D5: mid-stream cancellation and durable AG-UI event journal integrity."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from ai_karen_engine.api_routes.chat import runtime as chat_route
from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified
from ai_karen_engine.core.runtime.chat_run_lifecycle import (
    ChatRunCancellationRequested,
    ChatRunCoordinator,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
    ChatStreamChunk,
    ChatStreamEventType,
)
from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease


class _InMemoryStatefulRunRepository:
    """Simulates SqlChatRunRepository's exact cancelling -> cancelled journal state machine."""

    def __init__(self) -> None:
        self.status = "running"
        self.cancel_flag = False
        self.terminal_at = None
        self.lease_token: str | None = "lease-1"
        self.events: list[dict[str, Any]] = []

    async def renew(self, lease: ChatRunLease) -> bool:
        return self.status == "running" and not self.cancel_flag

    async def cancel_requested(self, lease: ChatRunLease) -> bool:
        return self.cancel_flag or self.status in {"cancelling", "cancelled"}

    async def completed(self, lease: ChatRunLease) -> bool:
        return self.status == "completed"

    async def finish(
        self, lease: ChatRunLease, *, status: str, error_code: str | None = None,
    ) -> bool:
        if self.terminal_at is not None:
            return False
        self.status = status
        self.terminal_at = "2026-12-13T21:15:00Z"
        self.lease_token = None
        return True

    async def append_projected_event(
        self, lease: ChatRunLease, *, event: dict[str, Any],
    ) -> int:
        etype = event.get("type")
        if etype == "RUN_ERROR":
            if self.status not in {"failed", "cancelled", "orphaned"} or self.terminal_at is None:
                raise ValueError("chat_projection_run_not_active")
        elif etype == "TEXT_MESSAGE_END":
            if self.status in {"failed", "cancelled"}:
                if self.terminal_at is None or self.lease_token is not None:
                    raise ValueError("chat_projection_run_not_active")
                starts = sum(1 for e in self.events if e.get("type") == "TEXT_MESSAGE_START")
                ends = sum(1 for e in self.events if e.get("type") == "TEXT_MESSAGE_END")
                if starts != 1 or ends != 0:
                    raise ValueError("chat_projection_run_not_active")
            elif self.status != "running" or self.cancel_flag:
                raise ValueError("chat_projection_run_not_active")
        else:
            if self.status != "running" or self.cancel_flag:
                raise ValueError("chat_projection_run_not_active")

        if any(e.get("type") in {"RUN_FINISHED", "RUN_ERROR"} for e in self.events):
            raise ValueError("chat_projection_terminal_already_recorded")
        self.events.append(event)
        return len(self.events)


def _lease() -> ChatRunLease:
    return ChatRunLease(
        execution_id="00000000-0000-0000-0000-000000000001",
        tenant_id="00000000-0000-0000-0000-000000000002",
        user_id="00000000-0000-0000-0000-000000000003",
        conversation_id="00000000-0000-0000-0000-000000000004",
        transport_run_id="run-d5",
        request_id="req-d5",
        correlation_id="corr-d5",
        lease_token="lease-1",
    )


def _request() -> ChatExecutionRequest:
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "Write a guide"}],
        context=ChatExecutionContext(
            user_id="00000000-0000-0000-0000-000000000003",
            tenant_id="00000000-0000-0000-0000-000000000002",
            conversation_id="00000000-0000-0000-0000-000000000004",
            request_id="req-d5",
            correlation_id="corr-d5",
        ),
    )


def _enable_journal(monkeypatch, coordinator: ChatRunCoordinator) -> None:
    monkeypatch.setattr(
        chat_route,
        "get_runtime_settings",
        lambda: SimpleNamespace(
            features=SimpleNamespace(
                enable_ag_ui_bridge=True,
                enable_ag_ui_durable_runs=True,
                enable_ag_ui_event_journal=True,
            )
        ),
    )
    monkeypatch.setattr(chat_route, "get_chat_run_coordinator", lambda: coordinator)


@pytest.mark.asyncio
async def test_d5_mid_stream_cancellation_commits_cancelled_before_journaling_terminal_envelope(
    monkeypatch, caplog,
):
    """Reproduces the exact Stage 06 live race where Stop arrives mid-stream before a token append."""
    repo = _InMemoryStatefulRunRepository()
    coordinator = ChatRunCoordinator(repository=repo)
    _enable_journal(monkeypatch, coordinator)

    upstream_closed = False

    async def fake_execute_stream(_req):
        nonlocal upstream_closed
        try:
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT,
                content="First token ",
                correlation_id="corr-d5",
            )
            # Consumer clicks Stop right after first token is journaled;
            # DB transitions to 'cancelling' before second token appends.
            repo.status = "cancelling"
            repo.cancel_flag = True
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT,
                content="In-flight token after stop",
                correlation_id="corr-d5",
            )
        finally:
            upstream_closed = True

    monkeypatch.setattr(
        chat_route,
        "get_chat_runtime",
        lambda: SimpleNamespace(execute_stream=fake_execute_stream),
    )

    caplog.set_level(logging.ERROR, logger=chat_route.logger.name)
    packets = [
        packet
        async for packet in chat_route._ag_ui_sse(
            _request(), thread_id="thread-d5", run_id="run-d5", run_lease=_lease(),
        )
    ]

    assert upstream_closed is True
    assert repo.status == "cancelled"
    assert repo.terminal_at is not None
    # Exact durable journal order: RUN_STARTED -> TEXT_MESSAGE_START -> first delta -> TEXT_MESSAGE_END -> RUN_ERROR
    event_types = [e["type"] for e in repo.events]
    assert event_types == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_ERROR",
    ]
    assert repo.events[-1]["code"] == "CHAT_STREAM_CANCELLED"
    # Second token after Stop must NEVER be journaled
    assert all(
        "In-flight token" not in str(e.get("delta", ""))
        for e in repo.events
    )
    # ZERO journal / projection error logs
    assert [r.message for r in caplog.records] == []
    # Wire SSE delivered durable cursor IDs for TEXT_MESSAGE_END and RUN_ERROR
    assert any("CHAT_STREAM_CANCELLED" in p and p.startswith("id: 5\n") for p in packets)


@pytest.mark.asyncio
async def test_d5_cancellation_before_first_content_journals_clean_run_error(monkeypatch, caplog):
    repo = _InMemoryStatefulRunRepository()
    coordinator = ChatRunCoordinator(repository=repo)
    _enable_journal(monkeypatch, coordinator)

    async def fake_execute_stream(_req):
        repo.status = "cancelling"
        repo.cancel_flag = True
        yield ChatStreamChunk(
            type=ChatStreamEventType.STATUS,
            content="Thinking...",
            correlation_id="corr-d5",
        )

    monkeypatch.setattr(
        chat_route,
        "get_chat_runtime",
        lambda: SimpleNamespace(execute_stream=fake_execute_stream),
    )
    caplog.set_level(logging.ERROR, logger=chat_route.logger.name)
    _ = [
        p
        async for p in chat_route._ag_ui_sse(
            _request(), thread_id="thread-d5", run_id="run-d5", run_lease=_lease(),
        )
    ]
    assert repo.status == "cancelled"
    assert [e["type"] for e in repo.events] == ["RUN_STARTED", "RUN_ERROR"]
    assert repo.events[-1]["code"] == "CHAT_STREAM_CANCELLED"
    assert [r.message for r in caplog.records] == []


@pytest.mark.asyncio
async def test_d5_unverified_native_retirement_during_mid_stream_cancel_does_not_journal_cancelled(
    monkeypatch,
):
    repo = _InMemoryStatefulRunRepository()
    coordinator = ChatRunCoordinator(repository=repo)
    _enable_journal(monkeypatch, coordinator)

    async def fake_execute_stream(_req):
        try:
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT,
                content="Partial ",
                correlation_id="corr-d5",
            )
            repo.status = "cancelling"
            repo.cancel_flag = True
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT,
                content="Second",
                correlation_id="corr-d5",
            )
        finally:
            raise NativeRetirementUnverified()

    monkeypatch.setattr(
        chat_route,
        "get_chat_runtime",
        lambda: SimpleNamespace(execute_stream=fake_execute_stream),
    )

    packets = [
        p
        async for p in chat_route._ag_ui_sse(
            _request(), thread_id="thread-d5", run_id="run-d5", run_lease=_lease(),
        )
    ]
    assert repo.status == "cancelling"
    assert not any(e["type"] == "RUN_ERROR" for e in repo.events)
    assert any("CHAT_NATIVE_RETIREMENT_UNVERIFIED" in p and not p.startswith("id: ") for p in packets)
