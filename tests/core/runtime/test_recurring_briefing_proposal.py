from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.intelligence.contracts import IntelligenceAnalysisResult
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.direct_capability_executor import DirectCapabilityExecutor


async def _briefing_decision(request):
    class Intelligence:
        async def analyze(self, *args, **kwargs):
            return IntelligenceAnalysisResult()

    decider = CortexExecutionDecider(force_graph=False)
    decider._intelligence = Intelligence()
    decision = await decider.decide(request)
    assert decision.recurring_briefing is not None
    return decision


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "I want a daily update about the latest news in Jamaica",
    "I want a daily update about the latest news in Jamaica at 07:00 in UTC using agent researcher",
])
async def test_daily_briefing_stages_proposal_without_scheduling(monkeypatch, query):
    import ai_karen_engine.core.runtime.direct_capability_executor as executor_module
    from ai_karen_engine.services.automation import definitions

    async def eligible(*args, **kwargs):
        return ["researcher"]

    def forbidden():
        raise AssertionError("A proposal must not persist an automation")

    monkeypatch.setattr(DirectCapabilityExecutor, "_discover_eligible_agents", staticmethod(eligible))
    monkeypatch.setattr(executor_module, "_propose_iana_timezone", lambda *args: "America/New_York")
    monkeypatch.setattr(definitions, "get_automation_definition_service", forbidden)
    user_id, tenant_id = str(uuid4()), str(uuid4())
    context = ChatExecutionContext(
        user_id=user_id, tenant_id=tenant_id, session_id="briefing-session",
        request_id="briefing-request", correlation_id="briefing-correlation",
        conversation_id="briefing-conversation",
        authenticated_user=UserData(user_id=user_id, tenant_id=tenant_id),
    )
    request = ChatExecutionRequest(messages=[{"role": "user", "content": query}], context=context)

    class Meter:
        async def consume_tool_call(self):
            return True

    result = await DirectCapabilityExecutor().execute(
        request=request, decision=await _briefing_decision(request),
        plan=SimpleNamespace(allowed_capabilities=["automation.create"]), meter=Meter(),
    )
    assert result.success
    assert result.payload["status"] == "awaiting_confirmation"
    assert result.payload["automation_created"] is False
    assert result.payload["automation_proposal"]["objective"] == "Update about the latest news in Jamaica"
    assert result.payload["automation_proposal"]["persisted"] is False

@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [
    "at 07:00 in UTC using agent unknown_agent",
    "at 07:00 in Mars/Olympus using agent researcher",
])
async def test_briefing_rejects_unverified_schedule_fields(monkeypatch, suffix):
    async def eligible(*args, **kwargs):
        return ["researcher"]

    monkeypatch.setattr(DirectCapabilityExecutor, "_discover_eligible_agents", staticmethod(eligible))
    user_id, tenant_id = str(uuid4()), str(uuid4())
    context = ChatExecutionContext(
        user_id=user_id, tenant_id=tenant_id, session_id="briefing-session",
        request_id="briefing-request", correlation_id="briefing-correlation",
        conversation_id="briefing-conversation",
        authenticated_user=UserData(user_id=user_id, tenant_id=tenant_id),
    )
    query = f"I want a daily update about Jamaica {suffix}"
    request = ChatExecutionRequest(messages=[{"role": "user", "content": query}], context=context)

    class Meter:
        async def consume_tool_call(self):
            return True

    result = await DirectCapabilityExecutor().execute(
        request=request, decision=await _briefing_decision(request),
        plan=SimpleNamespace(allowed_capabilities=["automation.create"]), meter=Meter(),
    )
    assert not result.success
    assert not result.payload.get("automation_created", False)
