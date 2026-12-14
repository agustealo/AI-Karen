"""Regression tests for D9 cold-pool startup warmup and truthful degraded recall."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.memory.retrieval.neuro_recall import DEFAULT_RECALL_LATENCY_BUDGET_MS
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
from ai_karen_engine.persistence import postgres as pg_mod
from ai_karen_engine.server import application_runtime as app_rt


def test_neuro_recall_default_budget_remains_300ms() -> None:
    assert DEFAULT_RECALL_LATENCY_BUDGET_MS == 300


@pytest.mark.asyncio
async def test_postgres_pool_warmup_runs_concurrent_pings_and_handles_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed = 0

    class _FakeSession:
        async def execute(self, stmt):
            nonlocal executed
            executed += 1
            await asyncio.sleep(0.01)

    class _FakeEngine:
        @asynccontextmanager
        async def get_async_session(self):
            yield _FakeSession()

    monkeypatch.setattr(pg_mod, "get_postgres_engine", lambda: _FakeEngine())
    assert await app_rt._warm_postgres_connection_pool(concurrency=4, timeout_seconds=2.0) is True
    assert executed == 4

    class _SlowEngine:
        @asynccontextmanager
        async def get_async_session(self):
            await asyncio.sleep(5.0)
            yield _FakeSession()

    monkeypatch.setattr(pg_mod, "get_postgres_engine", lambda: _SlowEngine())
    assert await app_rt._warm_postgres_connection_pool(concurrency=4, timeout_seconds=0.05) is False

    # A failed ping must cancel and await all siblings before startup resumes.
    started = 0
    cancelled = 0

    class _FailureSession:
        async def execute(self, stmt):
            nonlocal started, cancelled
            started += 1
            if started == 4:
                raise RuntimeError("simulated connection failure")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled += 1
                raise

    class _FailureEngine:
        @asynccontextmanager
        async def get_async_session(self):
            yield _FailureSession()

    monkeypatch.setattr(pg_mod, "get_postgres_engine", lambda: _FailureEngine())
    assert await app_rt._warm_postgres_connection_pool(concurrency=4, timeout_seconds=1.0) is False
    assert started == 4
    assert cancelled == 3


def test_compound_personal_recall_discloses_degraded_memory_instead_of_fabricating() -> None:
    cognitive = SimpleNamespace(
        tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
        user_id="189b2e9f-0eaf-463c-8acc-913cac38fe0a",
        authorized_sources=frozenset({"memory"}),
        denied_sources=frozenset(),
        unresolved_sources=frozenset(),
        evidence=(),
        metadata={
            "memory_degraded": True,
            "memory_degradation_reason": "recall_deadline_exceeded",
        },
    )
    decision = ExecutionDecision(
        intent="memory.recall",
        memory_recall_required=True,
        reason_codes=["explicit_personal_memory_recall"],
        cognitive_context=cognitive,
        policy_constraints={},
    )
    result = ChatRuntime._grounded_personal_response(
        decision,
        tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
        user_id="189b2e9f-0eaf-463c-8acc-913cac38fe0a",
    )
    assert result is not None
    answer, meta = result
    assert "temporarily unavailable" in answer.lower()
    assert "saved memories" in answer.lower()
    assert meta["memory_degraded"] is True
    assert meta["memory_degradation_reason"] == "recall_deadline_exceeded"
    assert meta["response_source"] == "governed_memory_degraded_disclosure"
    assert meta["actual_provider"] is None


@pytest.mark.asyncio
async def test_degraded_recall_injects_anti_fabrication_guidance_on_general_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cognitive = SimpleNamespace(
        tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
        user_id="189b2e9f-0eaf-463c-8acc-913cac38fe0a",
        authorized_sources=frozenset({"memory"}),
        denied_sources=frozenset(),
        unresolved_sources=frozenset(),
        evidence=(),
        metadata={
            "memory_degraded": True,
            "memory_degradation_reason": "recall_deadline_exceeded",
        },
    )
    decision = ExecutionDecision(
        intent="conversation.general",
        memory_recall_required=True,
        cognitive_context=cognitive,
        policy_constraints={},
    )
    req = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Remind me what city I mentioned last week?"}],
        context=ChatExecutionContext(
            user_id="189b2e9f-0eaf-463c-8acc-913cac38fe0a",
            tenant_id="57cb36a9-28c0-4531-bc86-c4b5540cfe56",
            session_id="s-1",
        ),
    )

    async def fake_persona(_req):
        return SimpleNamespace(status="unavailable")

    monkeypatch.setattr(ChatRuntime, "_freeze_persona_snapshot", staticmethod(fake_persona))
    runtime = ChatRuntime.__new__(ChatRuntime)
    msgs, _telemetry = await runtime._assemble_prompt_with_telemetry(req, decision)
    guidance = [m["content"] for m in msgs if m.get("source") == "discourse_guidance"]
    assert len(guidance) == 1
    assert "temporarily unavailable" in guidance[0].lower()
    assert "do not guess, invent, or fabricate" in guidance[0].lower()


def test_generic_memory_intent_does_not_intercept_followup_when_recall_degrades() -> None:
    """ML intent alone cannot replace conversation synthesis with an outage."""
    cognitive = SimpleNamespace(
        evidence=(),
        metadata={"memory_degraded": True, "memory_degradation_reason": "recall_deadline_exceeded"},
    )
    decision = ExecutionDecision(
        intent="memory.recall",
        memory_recall_required=True,
        reason_codes=[],
        cognitive_context=cognitive,
        policy_constraints={},
    )
    assert ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    ) is None


def test_memory_context_without_metadata_remains_supported() -> None:
    """Existing context witnesses without metadata must not crash recall."""
    decision = ExecutionDecision(
        intent="memory.recall",
        cognitive_context=SimpleNamespace(evidence=()),
        policy_constraints={},
    )
    assert ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    ) is None
