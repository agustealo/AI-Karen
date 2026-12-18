"""Expression gateway response-type contracts.

Team-visible inventory of the observable response types the canonical
Expression gateway (``src/ai_karen_engine/core/expression/gateway.py``)
may produce for a chat turn, and which test owns each contract. This
module pins the contracts that had no dedicated owner before it was
added. It changes no production source and no CI gate.

Observable response-type matrix
-------------------------------
Verified model completions (``response_source`` in
``MODEL_GENERATION_RESPONSE_SOURCES``)
- buffered primary receipt, ``fallback_level == 0``:
  ``test_gateway.py``, engine suites.
- structured non-streaming completion (``response_schema`` set,
  ``token_sink`` None): pinned HERE.
Degraded completions (still verified model receipts)
- engine-level fallback (``model_engine_fallback``) and intra-engine
  provider fallback (``provider_fallback``), hop stacking without
  hiding: ``test_gateway_fallbacks.py``,
  ``test_gateway_generation_integrity.py``.
- token-limited partial output (``output_token_limit``): engine suite.
Streaming response types
- native token stream: ``test_openai_engine_native_token_stream.py``.
- terminal ``partial_provider_stream_unverified`` (never append a
  second model after a visible delta):
  ``test_expression_stream_fallback_integrity.py``,
  ``test_gateway_generation_integrity.py``.
Terminal denials (never a fallback, never laundered)
- ``ExecutionDeadlineExceeded`` during execution:
  ``test_d7_deadline_enforcement.py``.
- invalid budget shape before routing (0 / negative / non-int):
  pinned HERE.
- structured+streaming conflict
  (``structured_response_streaming_unsupported``): pinned HERE.
- ``NativeRetirementUnverified`` pass-through: pinned HERE.
- ``ExecutionAdmissionRejected`` and private-evidence denial:
  admission / local-only owners.
Rejections recorded in ``skipped_engines`` and routing events
- ``disabled``, ``circuit_open``, ``external_engines_forbidden``,
  ``external_admin_permission_required``,
  ``private_evidence_local_only``, ``non_model_output_rejected``,
  ``empty_output``, ``invalid_output``,
  ``structured_response_engine_unsupported`` (skip record only).
Exhaustion
- ``EngineUnavailableError("No model engine produced ...")`` after
  every eligible engine: fallback / integrity suites.
Availability truth behind the Models & Runtime screen
- ``availability()`` reason matrix: pinned HERE.
Saved Expression preferences (routing hints, never grants)
- inherit / disabled / automatic / custom resolution and the
  workspace-disabled ceiling: ``test_contracts.py``.
- scoped specialized bindings (Coding, Reasoning, Decision support,
  Research, Image analysis): ``test_preference_bindings.py``.

Coverage claims above were verified by reading the named files directly;
GitHub code search is unreliable on this repository (documented in
#1605).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from ai_karen_engine.core.expression.contracts import ExpressionResult, ExpressionTask
from ai_karen_engine.core.expression.errors import (
    EngineUnavailableError,
    ExecutionDeadlineExceeded,
)
from ai_karen_engine.core.expression.gateway import ExpressionGateway
from ai_karen_engine.core.expression.settings import EngineConfig, ExpressionSettings
from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified


def _task(
    *,
    sink=None,
    response_schema: dict | None = None,
    timeout_ms: int = 30000,
) -> ExpressionTask:
    return ExpressionTask(
        task_id="response-type-contract",
        kind="chat",
        messages=[{"role": "user", "content": "Answer the question."}],
        response_mode="text",
        required_capabilities=[],
        forbidden_capabilities=[],
        timeout_ms=timeout_ms,
        token_sink=sink,
        response_schema=response_schema,
        preferred_provider="auto",
    )


def _receipt(
    task: ExpressionTask,
    *,
    engine_id: str = "local",
    provider: str = "ollama-local",
    model: str = "observed-model",
    source: str = "provider_runtime",
    text: str = "A model generated this explanation.",
) -> ExpressionResult:
    return ExpressionResult(
        task_id=task.task_id,
        text=text,
        provider=provider,
        model=model,
        engine_id=engine_id,
        engine_mode="openai_compatible",
        runtime_engine="ollama" if engine_id == "local" else "cloud",
        response_source=source,
        attempts=[],
        skipped=[],
        latency_ms=2.0,
        degraded=False,
    )


# ---------------------------------------------------------------------------
# Input-shape response types evaluated before any routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_structured_response_with_streaming_conflict_is_rejected() -> None:
    """A structured contract plus a token sink is an unimplementable shape."""

    async def sink(text: str) -> None:
        raise AssertionError("no engine may stream a structured contract")

    gateway = ExpressionGateway(ExpressionSettings())
    with pytest.raises(EngineUnavailableError, match="structured_response_streaming_unsupported"):
        await gateway.generate(_task(sink=sink, response_schema={"type": "object"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_ms", [0, -100, "30000", None, True])
async def test_invalid_execution_budget_shape_is_terminal_before_routing(
    timeout_ms,
) -> None:
    """Non-int or non-positive budgets fail closed before any engine call."""

    def get_engine(_engine_id: str, _engine_type: str):
        raise AssertionError("no engine may be constructed for an invalid budget")

    gateway = ExpressionGateway(ExpressionSettings())
    with patch(
        "ai_karen_engine.core.expression.gateway.get_engine",
        side_effect=get_engine,
    ):
        with pytest.raises(
            ExecutionDeadlineExceeded, match="execution_budget_exhausted_duration"
        ):
            await gateway.generate(_task(timeout_ms=timeout_ms))


# ---------------------------------------------------------------------------
# Structured (response_schema) non-streaming response types
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_structured_non_streaming_response_reaches_verified_model_receipt() -> None:
    """Structured contracts route to openai_compatible engines and complete."""
    schema = {"type": "object", "required": ["answer"]}

    class Engine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            assert task.response_schema == schema
            assert task.token_sink is None
            return _receipt(task, model="structured-model")

    with patch(
        "ai_karen_engine.core.expression.gateway.get_engine", return_value=Engine()
    ):
        result = await ExpressionGateway(ExpressionSettings()).generate(
            _task(response_schema=schema)
        )

    assert result.text == "A model generated this explanation."
    assert result.degraded is False
    assert result.metadata["fallback_level"] == 0
    assert result.metadata["skipped_engines"] == []
    assert [
        (item["engine_id"], item["outcome"])
        for item in result.metadata["engine_attempt_timings"]
    ] == [("local", "verified_model")]


@pytest.mark.asyncio
async def test_structured_task_skips_non_openai_engine_and_exhausts() -> None:
    """Structured contracts never dispatch to engines of another type."""
    visited: list[str] = []

    class Engine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            visited.append(task.task_id)
            return _receipt(task)

    settings = ExpressionSettings(active_engine="local", engine_fallback_order=["local"])
    settings.engines["local"] = EngineConfig(enabled=True, type="builtin_provider_engine")

    with patch(
        "ai_karen_engine.core.expression.gateway.get_engine", return_value=Engine()
    ):
        with pytest.raises(EngineUnavailableError, match="No model engine produced"):
            await ExpressionGateway(settings).generate(
                _task(response_schema={"type": "object"})
            )

    assert visited == []


# ---------------------------------------------------------------------------
# Native retirement is a terminal response type, not a fallback trigger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_native_retirement_unverified_is_terminal_and_not_laundered() -> None:
    """NativeRetirementUnverified is re-raised as-is and ends the turn."""
    visited: list[str] = []

    class Engine:
        async def generate(self, task: ExpressionTask) -> ExpressionResult:
            visited.append("local")
            raise NativeRetirementUnverified("native weights retired")

    with patch(
        "ai_karen_engine.core.expression.gateway.get_engine", return_value=Engine()
    ):
        with pytest.raises(NativeRetirementUnverified):
            await ExpressionGateway(ExpressionSettings()).generate(_task())

    assert visited == ["local"]


# ---------------------------------------------------------------------------
# Availability truth surface (Models & Runtime screen backend)
# ---------------------------------------------------------------------------


def test_availability_healthy_local_engine() -> None:
    assert ExpressionGateway(ExpressionSettings()).availability() == (True, None)


def test_availability_reports_configuration_unavailable() -> None:
    settings = ExpressionSettings(configuration_available=False)
    assert ExpressionGateway(settings).availability() == (
        False,
        "expression_configuration_unavailable",
    )


def test_availability_reports_no_engines_configured() -> None:
    settings = ExpressionSettings(active_engine="disabled", engine_fallback_order=[])
    assert ExpressionGateway(settings).availability() == (
        False,
        "No expression engines configured",
    )


def test_availability_reports_disabled_active_engine() -> None:
    settings = ExpressionSettings(active_engine="local", engine_fallback_order=["local"])
    settings.engines["local"].enabled = False
    assert ExpressionGateway(settings).availability() == (False, "local:disabled")


def test_availability_reports_external_engines_forbidden_for_cloud() -> None:
    settings = ExpressionSettings(active_engine="cloud", engine_fallback_order=["cloud"])
    settings.engines["cloud"].enabled = True
    assert ExpressionGateway(settings).availability() == (
        False,
        "cloud:external_engines_forbidden",
    )


def test_availability_allows_enabled_cloud_when_external_policy_permits() -> None:
    settings = ExpressionSettings(active_engine="cloud", engine_fallback_order=["cloud"])
    settings.engines["cloud"].enabled = True
    settings.policies.allow_external_engines = True
    assert ExpressionGateway(settings).availability() == (True, None)


def test_availability_reports_open_circuit() -> None:
    settings = ExpressionSettings(active_engine="local", engine_fallback_order=["local"])
    gateway = ExpressionGateway(settings)
    for _ in range(gateway.circuits.failure_threshold):
        gateway.circuits.mark_failure("expression.engine.local")
    assert gateway.availability() == (False, "local:circuit_open")
