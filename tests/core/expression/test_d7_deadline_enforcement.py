"""Regression tests for D7: authoritative monotonic execution deadline enforcement."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.expression.contracts import ExpressionResult, ExpressionTask
from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
from ai_karen_engine.core.expression.gateway import ExpressionGateway
from ai_karen_engine.core.expression.settings import (
    EngineConfig,
    ExpressionPolicyConfig,
    ExpressionSettings,
)
from ai_karen_engine.core.model_runtime.provider_execution import (
    EndpointProtocol,
    ProviderEndpoint,
    ProviderExecutionError,
    RuntimeEngine,
    _post_chat_completions,
)


def _gateway_with_engines(engines: dict[str, object]) -> ExpressionGateway:
    settings = ExpressionSettings(
        active_engine="local",
        engine_fallback_order=list(engines.keys()),
        engines={
            engine_id: EngineConfig(
                enabled=True,
                type="openai_compatible",
                fallback_eligible=True,
            )
            for engine_id in engines
        },
        policies=ExpressionPolicyConfig(
            allow_external_engines=False,
            default_timeout_ms=120000,
        ),
    )
    gw = ExpressionGateway(settings=settings)
    return gw


def _task(timeout_ms: int = 80, remaining_execution_ms=None) -> ExpressionTask:
    return ExpressionTask(
        task_id="d7-test-task",
        kind="chat",
        messages=[{"role": "user", "content": "hello"}],
        response_mode="text",
        required_capabilities=[],
        forbidden_capabilities=[],
        preferred_provider="ollama",
        preferred_model="qwen2.5-coder:1.5b",
        timeout_ms=timeout_ms,
        remaining_execution_ms=remaining_execution_ms,
    )


@pytest.mark.asyncio
async def test_d7_enforces_task_timeout_even_when_remaining_execution_ms_is_omitted(monkeypatch):
    cancelled = False

    class SlowEngine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            nonlocal cancelled
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                cancelled = True
                raise
            raise AssertionError("slow engine should have been cancelled")

    gw = _gateway_with_engines({"local": SlowEngine()})
    monkeypatch.setattr(
        "ai_karen_engine.core.expression.gateway.get_engine",
        lambda engine_id, _t: SlowEngine(),
    )

    t0 = time.monotonic()
    with pytest.raises(ExecutionDeadlineExceeded, match="execution_budget_exhausted_duration"):
        await gw.generate(_task(timeout_ms=80, remaining_execution_ms=None))
    elapsed = time.monotonic() - t0
    assert cancelled is True
    assert elapsed < 0.8


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_timeout", [0, -100, True, False, None, 12.5])
async def test_d7_rejects_invalid_timeout_ms_without_remaining_callback(bad_timeout):
    gw = _gateway_with_engines({"local": object()})
    task = _task(timeout_ms=100)
    task.timeout_ms = bad_timeout  # type: ignore[assignment]
    with pytest.raises(ExecutionDeadlineExceeded, match="execution_budget_exhausted_duration"):
        await gw.generate(task)


@pytest.mark.asyncio
async def test_d7_remaining_execution_ms_can_only_shorten_never_widen(monkeypatch):
    observed_timeouts: list[int] = []

    class RecordingEngine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            observed_timeouts.append(task.timeout_ms)
            await asyncio.sleep(1.0)
            raise AssertionError("should time out")

    gw = _gateway_with_engines({"local": RecordingEngine()})
    monkeypatch.setattr(
        "ai_karen_engine.core.expression.gateway.get_engine",
        lambda engine_id, _t: RecordingEngine(),
    )

    async def tight_remaining() -> float:
        return 60.0

    t0 = time.monotonic()
    with pytest.raises(ExecutionDeadlineExceeded):
        await gw.generate(_task(timeout_ms=5000, remaining_execution_ms=tight_remaining))
    elapsed = time.monotonic() - t0
    assert elapsed < 0.6
    assert observed_timeouts and observed_timeouts[0] <= 60


@pytest.mark.asyncio
async def test_d7_fallback_attempt_narrows_budget_and_never_resets_clock(monkeypatch):
    observed_timeouts: list[int] = []

    class PrimarySlowFail:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            observed_timeouts.append(task.timeout_ms)
            await asyncio.sleep(0.08)
            raise RuntimeError("primary failed")

    class SecondaryEngine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            observed_timeouts.append(task.timeout_ms)
            return ExpressionResult(
                task_id=task.task_id,
                text="ok",
                provider="ollama-local",
                model="qwen2.5-coder:1.5b",
                engine_id="ollama",
                engine_mode="openai_compatible",
                runtime_engine="ollama",
                response_source="provider_runtime",
                attempts=[],
                skipped=[],
                latency_ms=1.0,
            )

    engines = {"local": PrimarySlowFail(), "ollama": SecondaryEngine()}
    gw = _gateway_with_engines(engines)
    monkeypatch.setattr(
        "ai_karen_engine.core.expression.gateway.get_engine",
        lambda engine_id, _t: engines[engine_id],
    )

    task = _task(timeout_ms=250, remaining_execution_ms=None)
    task.preferred_provider = "auto"
    res = await gw.generate(task)
    assert res.text == "ok"
    assert len(observed_timeouts) == 2
    assert observed_timeouts[1] < observed_timeouts[0]
    assert task.timeout_ms == 250  # caller's task object restored


@pytest.mark.asyncio
async def test_d7_post_chat_completions_caps_endpoint_default_timeout(monkeypatch):
    captured_timeouts: list[float] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            class _SlowStream:
                async def __aenter__(self):
                    await asyncio.sleep(2.0)
                    return SimpleNamespace(status_code=200)

                async def __aexit__(self, *args):
                    return False

            return _SlowStream()

    def fake_client(timeout_seconds: float):
        captured_timeouts.append(timeout_seconds)
        return FakeClient()

    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.provider_execution._provider_http_client",
        fake_client,
    )
    endpoint = ProviderEndpoint(
        provider_id="ollama",
        display_name="Ollama",
        endpoint_type="local",
        protocol=EndpointProtocol.OPENAI_COMPATIBLE,
        runtime_engine=RuntimeEngine.OLLAMA,
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5-coder:1.5b",
        timeout_seconds=120.0,
        enabled=True,
    )

    t0 = time.monotonic()
    with pytest.raises(ProviderExecutionError, match="provider_deadline_exceeded"):
        await _post_chat_completions(
            endpoint,
            "http://127.0.0.1:11434/v1",
            {"model": "qwen2.5-coder:1.5b", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 16},
            timeout_ms=80,
        )
    elapsed = time.monotonic() - t0
    assert captured_timeouts == [pytest.approx(0.08)]
    assert elapsed < 0.8
