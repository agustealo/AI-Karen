"""A single authorized live read stays direct even when ML hints workflow."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext


def test_search_stays_direct_capability_despite_workflow_hints():
    executive = CortexExecutionDecider.__new__(CortexExecutionDecider)
    result = SimpleNamespace(
        intent="general_assist",
        intent_confidence=0.0,
        interpretation=None,
        topics=[],
        memory_relevance=0.0,
        topology_signals={
            "dependency_chain": True,
            "multiple_actions": True,
            "agent_delegation": True,
        },
        risk_signals={},
        capability_hints={},
    )
    executive._intelligence = SimpleNamespace(
        analyze=AsyncMock(return_value=result),
    )
    ctx = ChatExecutionContext(
        user_id="u", tenant_id="t", session_id="s",
        conversation_id="c", request_id="r", correlation_id="r",
    )
    analysis = asyncio.run(
        executive._analyze_request(
            "Search the internet for the latest Jamaica news and summarize with sources.",
            ctx,
            metadata={"saved_task_live_search": True},
        )
    )
    assert analysis["workflow_id"] is None
    assert analysis.get("required_capabilities") == ["web.search"]
    assert analysis.get("tool_requirements") == [] or "web_search" in analysis.get("tool_requirements", [])
