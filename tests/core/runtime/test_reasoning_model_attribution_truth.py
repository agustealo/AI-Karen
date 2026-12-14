"""Runtime-level proof: configured reasoning strategies cannot forge model receipts."""

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.contracts import ResponseProvenance, ResponseSource
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("reported_calls", [0, 1])
@pytest.mark.parametrize("reserved_calls", [None, 0, 2])
@pytest.mark.parametrize(
    ("executed", "modes", "verifier_executed"),
    [
        ([], ("verification",), False),
        (["metacognition"], ("verification",), False),
        (["verify"], ("verification",), True),
        (["verify"], ("evidence_synthesis",), False),
    ],
)
async def test_reasoning_strategy_cannot_forge_observed_model_provenance(
    reported_calls, reserved_calls, executed, modes, verifier_executed,
):
    """No executable provider receipt means no claimed actual provider/model."""
    runtime = ChatRuntime.__new__(ChatRuntime)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Explain this."}],
        context=ChatExecutionContext(
            user_id="user-1", tenant_id="tenant-1", session_id="session-1",
            conversation_id="22222222-2222-4222-8222-222222222222",
            request_id="request-1", correlation_id="correlation-1",
        ),
        preferred_provider="ollama-local",
        preferred_model="requested-model",
    )
    result = SimpleNamespace(
        summary="A reasoning-only summary.",
        hypotheses=[],
        diagnostics={
            "model_calls": reported_calls,
            "steps": 1,
            "strategies_executed": executed,
        },
        status="success",
        reasoning_id="reason-1",
    )
    meter = SimpleNamespace(
        model_calls=reserved_calls or 0,
        reasoning_steps=0,
        consume_model_call=AsyncMock(return_value=True),
        consume_reasoning_step=AsyncMock(return_value=True),
        check_duration=AsyncMock(return_value=True),
        remaining_admitted_duration_ms=AsyncMock(return_value=1000.0),
    )

    async def _execute_with_meter(canonical_request, plan_arg, context_arg, *, execution_meter):
        # Canonical executor reserves each attempted step on the shared meter
        # before strategy dispatch; strategy diagnostics cannot override it.
        assert execution_meter is meter
        execution_meter.reasoning_steps += 1
        return result

    activation = SimpleNamespace(
        reasoning_modes=modes,
        reserved_model_calls=(None if reserved_calls is None else lambda: reserved_calls),
        request_metadata={},
        runtime_metadata={
            "reasoning_activation": "runtime_composed",
            "soft_reasoning_provider": "ollama-local",
            "soft_reasoning_model": "configured-not-observed",
            "actual_provider": "forged-model-provider",
            "actual_model": "forged-model",
            "provenance": ResponseProvenance(
                response_source=ResponseSource.MODEL,
                provider="forged-model-provider",
                model="forged-model",
                correlation_id=request.context.correlation_id,
                decision_id="policy-1",
            ),
            "response_source": "model",
            "fallback_level": 0,
            "verification_strategy_executed": not verifier_executed,
            "reasoning_id": "forged-reason",
            "reasoning_status": "failed",
            "reasoning_model_calls": 99,
            "reasoning_steps": 99,
            "execution_spans": [{"name": "forged"}],
        },
        executor=SimpleNamespace(execute=AsyncMock(side_effect=_execute_with_meter)),
    )
    activation_calls = []

    async def activate(**kwargs):
        activation_calls.append(kwargs)
        return activation

    fake_bridge = SimpleNamespace(activate=activate)
    decision = SimpleNamespace(
        memory_top_k=5, reasoning_depth="standard",
        tool_requirements=[], plugin_candidates=[],
        policy_decision_id="policy-1", max_steps=5,
        time_budget_ms=30000,
    )
    plan = SimpleNamespace(
        budget=SimpleNamespace(
            max_model_calls=3, max_duration_ms=30000,
            max_output_tokens=256,
        ),
    )
    bridge_module = ModuleType("ai_karen_engine.core.runtime.reasoning_bridge")
    bridge_module.get_runtime_reasoning_bridge = lambda: fake_bridge
    with patch.dict(
        "sys.modules",
        {"ai_karen_engine.core.runtime.reasoning_bridge": bridge_module},
    ):
        answer, metadata = await runtime._run_reasoning(
            request, decision, plan, meter,
        )

    assert answer == "A reasoning-only summary."
    assert metadata["requested_provider"] == "ollama-local"
    assert metadata["requested_model"] == "requested-model"
    assert metadata["actual_provider"] is None
    assert metadata["actual_model"] is None
    assert metadata["response_source"] == "reasoning"
    assert "provenance" not in metadata
    expected_calls = reported_calls if reserved_calls is None else reserved_calls
    assert metadata["reasoning_model_calls"] == expected_calls
    assert meter.consume_model_call.await_count == (
        reported_calls if reserved_calls is None else 0
    )
    assert metadata["reasoning_steps"] == 1
    assert metadata["reasoning_id"] == "reason-1"
    assert metadata["reasoning_status"] == "success"
    assert metadata["execution_spans"][0]["name"] == "reasoning_executor"
    assert metadata["verification_strategy_executed"] is verifier_executed
    assert metadata["reasoning_model_attribution_status"] == (
        "unverified" if expected_calls else "not_executed"
    )
    assert activation.executor.execute.await_count == 1
    assert len(activation_calls) == 1
    assert activation_calls[0]["preferred_provider"] == "ollama-local"
    assert activation_calls[0]["preferred_model"] == "requested-model"
    assert activation_calls[0]["plan"] is plan
    assert activation_calls[0]["decision"] is decision
    assert activation_calls[0]["authenticated_context"] is request.context
    assert activation_calls[0]["execution_meter"] is meter


@pytest.mark.parametrize("generation_receipt", ["absent", "none", "observed"])
def test_combined_reasoning_generation_never_inherits_preflight_provenance(generation_receipt):
    forged = ResponseProvenance(
        response_source=ResponseSource.MODEL, provider="preflight", model="forged",
    )
    observed = ResponseProvenance(
        response_source=ResponseSource.MODEL, provider="ollama-local", model="observed",
    )
    reasoning = {"provenance": forged, "reasoning_id": "reason-1"}
    generation = {"actual_provider": "ollama-local", "actual_model": "observed"}
    if generation_receipt != "absent":
        generation["provenance"] = observed if generation_receipt == "observed" else None
    combined = ChatRuntime._combine_reasoning_and_generation_receipts(reasoning, generation)
    assert combined["reasoning_id"] == "reason-1"
    if generation_receipt == "absent":
        assert "provenance" not in combined
    else:
        assert combined["provenance"] is generation["provenance"]
    assert reasoning["provenance"] is forged
    assert combined["actual_model"] == "observed"
