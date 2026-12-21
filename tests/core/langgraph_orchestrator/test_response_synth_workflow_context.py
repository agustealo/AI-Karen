"""Contract tests for the graph -> Runtime generation boundary.

The workflow generation admission refuses checkpoint reasoning
(``workflow_evidence_receipt_required``): a graph may reference admitted
evidence, never smuggle nested reasoning into the model contract.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage

from ai_karen_engine.core.langgraph_orchestrator.nodes.response_synth import (
    ResponseSynthesisNode,
)
from ai_karen_engine.core.model_runtime.runtime_contracts import ProviderExecutionResult


def _generation_result(text: str = "synthesized") -> ProviderExecutionResult:
    return ProviderExecutionResult(
        text=text,
        requested_provider=None,
        requested_model=None,
        selected_provider="test-provider",
        selected_model="test-model",
        actual_provider="test-provider",
        actual_model="test-model",
    )


class _RecordingRuntime:
    def __init__(self) -> None:
        self.requests = []

    async def execute(self, request):
        self.requests.append(request)
        return _generation_result()


def _state_with_reasoning() -> dict:
    return {
        "messages": [HumanMessage(content="summarize the invoices")],
        "reasoning_result": {"conclusion": "two invoices are overdue"},
        "runtime_policy": {"policy_decision_id": "policy-1", "topology": "workflow"},
        "request_id": "request-1",
        "correlation_id": "correlation-1",
        "tenant_id": "tenant-a",
        "user_id": "user-a",
        "session_id": "session-1",
        "conversation_id": "conversation-1",
        "tool_results": [],
        "memory_context": {},
    }


@pytest.mark.asyncio
async def test_generation_request_excludes_graph_reasoning():
    runtime = _RecordingRuntime()
    node = ResponseSynthesisNode(workflow_generation_runtime=runtime)

    request = await node._compose_response(_state_with_reasoning())

    assert request == "synthesized"
    assert len(runtime.requests) == 1
    admitted = runtime.requests[0].workflow_context
    assert "reasoning_result" not in admitted
    assert admitted["tool_results"] == []
    assert set(admitted) == {"plan", "tool_results", "safety_evaluation"}


@pytest.mark.asyncio
async def test_reasoning_still_feeds_graph_local_response():
    runtime = _RecordingRuntime()
    node = ResponseSynthesisNode(workflow_generation_runtime=runtime)

    state = await node(_state_with_reasoning())

    assert state["llm_response"] == "synthesized"
    assert state["synthesis_metadata"]["has_reasoning_result"] is True
