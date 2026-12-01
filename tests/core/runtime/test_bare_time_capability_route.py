"""Exact one-word clock requests must not fall through to hallucinated chat.

CORTEX owns intent; RuntimePolicy owns authorization; the time plugin owns
the observation. Conceptual 'time' questions remain model conversations.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.core.runtime.direct_capability_executor import (
    DirectCapabilityExecutor,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision


@pytest.mark.parametrize(
    "prompt",
    ["time", "Time", "TIME?", " time ", "time.", "current time", "time now", "The hour", "hour?"],
)
def test_bare_clock_requests_require_governed_time_query(prompt: str) -> None:
    decision = resolve_capability_decision(prompt)
    assert decision.intent == "time.current"
    assert decision.requires_tool is True
    assert decision.requires_live_data is True
    assert decision.allow_llm_only is False
    assert decision.capability == "time_query"
    assert decision.preferred_plugin == "time-query"
    assert decision.missing_requirements == []


@pytest.mark.parametrize(
    "prompt",
    [
        "what is time",
        "explain time",
        "time complexity",
        "what is time complexity",
        "time in physics",
        "the hour of the wolf",
        "time in literature",
        "time series forecasting",
    ],
)
def test_conceptual_time_questions_remain_generative_conversations(
    prompt: str,
) -> None:
    decision = resolve_capability_decision(prompt)
    assert decision.intent != "time.current"
    assert decision.requires_chat_capable_model is True


def test_one_word_clock_is_direct_capability_not_a_new_orchestrator() -> None:
    decision = resolve_capability_decision("time")
    topology = {}
    capabilities = {}
    assert CortexExecutionDecider._apply_direct_capability_route(
        decision, topology=topology, capabilities=capabilities,
    )
    assert topology["plugin_candidates"] == ["time-query"]
    assert topology["tool_requirements"] == []
    assert capabilities["required"] == ["time_query"]

    assert DirectCapabilityExecutor().can_handle(
        ExecutionDecision(
            intent=decision.intent,
            policy_constraints={"direct_capability": True},
        )
    )
    assert not DirectCapabilityExecutor().can_handle(
        ExecutionDecision(
            intent=decision.intent,
            policy_constraints={"direct_capability": False},
        )
    )


def test_selected_timezone_is_used_only_with_authorized_provenance() -> None:
    executor = DirectCapabilityExecutor()
    direct = SimpleNamespace(metadata={})
    allowed = executor._plugin_parameters(
        "time.current", "time", direct, None,
        resolved_context={"timezone": "America/Detroit"},
    )
    assert allowed["mode"] == "time"
    assert allowed["timezone"] == "America/Detroit"

    direct.metadata = {
        "timezone": "Asia/Tokyo",
        # A raw client claim without a trusted source is not user selection.
    }
    ignored = executor._plugin_parameters(
        "time.current", "time", direct, None,
        resolved_context={"timezone": "America/Detroit"},
    )
    assert ignored["timezone"] == "America/Detroit"



def _real_time_query_handler():
    # This extension's deployed directory is named time-query, not
    # time_query. Use its canonical extension loader rather than importing a
    # fictional underscore-named module or duplicating clock logic.
    from pathlib import Path

    import ai_karen_engine.extensions.plugin_kernel as kernel
    from ai_karen_engine.extensions.platform.core.host.loader import (
        ExtensionLoader,
    )

    directory = Path(kernel.__file__).resolve().parent / "plugins" / "time-query"
    return ExtensionLoader._import_handler(directory)


@pytest.mark.asyncio
async def test_unselected_timezone_is_explicit_utc_not_container_local_time() -> None:
    handler = _real_time_query_handler()
    payload = await handler.handle_current_time("time", {"context": {}})
    assert payload["status"] == "success"
    assert payload["timezone"] == "UTC"
    assert payload["source_detail"]["timezone_source"] == "utc_fallback"
    assert payload["value"] == payload["time"]


@pytest.mark.asyncio
async def test_selected_timezone_beats_utc_fallback() -> None:
    handler = _real_time_query_handler()
    observed = await handler.handle_current_time(
        "time", {"timezone": "America/Detroit", "context": {}},
    )
    assert observed["status"] == "success"
    assert observed["timezone"] in {"EST", "EDT"}
    assert observed["source_detail"]["timezone_source"] == "zoneinfo"
    assert observed["resolution_meta"]["resolvedTimezone"] == "America/Detroit"


@pytest.mark.parametrize(
    "prompt",
    [
        "Date", "date?", "The date?", "THE DATE.",
        "what's the date?", "what is today's date?",
    ],
)
def test_short_date_requests_use_authorized_time_capability(prompt: str) -> None:
    decision = resolve_capability_decision(prompt)
    assert decision.intent == "time.current"
    assert decision.requires_tool is True
    assert decision.allow_llm_only is False
    assert decision.capability == "time_query"
    parameters = DirectCapabilityExecutor()._plugin_parameters(
        decision.intent, prompt, SimpleNamespace(metadata={}), None,
        resolved_context={"timezone": "America/Detroit"},
    )
    assert parameters["mode"] == "date"
    assert parameters["timezone"] == "America/Detroit"


@pytest.mark.parametrize(
    "prompt", ["the date of the French Revolution", "date parsing in Python"]
)
def test_conceptual_date_requests_do_not_claim_current_clock(prompt: str) -> None:
    assert resolve_capability_decision(prompt).intent != "time.current"


@pytest.mark.asyncio
async def test_simple_date_answer_uses_tool_observation_without_model_invention() -> None:
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    runtime = ChatRuntime.__new__(ChatRuntime)

    async def model_must_not_run(*args, **kwargs):
        raise AssertionError("A simple current-date request must not invoke a model")

    async def no_composition(*args, **kwargs):
        return None

    runtime._synthesize_search_evidence = model_must_not_run
    runtime._plan_verified_surface = no_composition
    observed_text = "The current date in America/Detroit is 2026-11-22."
    answer, metadata = await runtime._compose_direct_capability_answer(
        SimpleNamespace(messages=[{"role": "user", "content": "The date?"}]),
        SimpleNamespace(intent="time.current"),
        object(), object(),
        SimpleNamespace(text=observed_text, success=True),
        {"structured_content": {}},
    )
    assert answer == observed_text
    assert metadata["answer_composition_status"] == "source_observation"
