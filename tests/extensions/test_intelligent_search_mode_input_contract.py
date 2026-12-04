"""KIS-AUDIT-03: explicit mode inputs and structured schema validation."""

import importlib
from types import SimpleNamespace

import pytest

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetSearchRequest,
)

plugin = importlib.import_module(
    "ai_karen_engine.extensions.plugins.intelligent-search.handler"
)
WebSearchDispatcher = plugin.WebSearchDispatcher


class PreparedHandler:
    async def prepare(self, query, context):
        return {"query": query, "requested_context": context}


class RecordingService:
    def __init__(self):
        self.calls = []

    async def execute(self, query, config_override=None, context=None):
        self.calls.append((query, config_override, context))
        return {
            "status": "ok",
            "provider": "test-provider",
            "sources": [{"url": "https://example.com/grounded"}],
            "results": [],
        }


def dispatcher(mode):
    # Exercise the real constructor so failure/replay paths have the same
    # logger and lifecycle state as a loaded extension. No network init.
    manifest = SimpleNamespace(
        name="intelligent-search", settings={},
        rbac=SimpleNamespace(default_enabled=True),
    )
    value = WebSearchDispatcher(manifest, SimpleNamespace())
    value._handlers = {mode: PreparedHandler()}
    value._internet_service = RecordingService()
    return value


@pytest.mark.asyncio
async def test_weather_location_provides_effective_query_to_existing_provider():
    search = dispatcher("weather")
    response = await search.run({
        "mode": "weather", "query": "", "context": {"location": "Detroit, MI"}
    })
    assert response["can_execute"] is True
    assert search._internet_service.calls[0][0] == "weather in Detroit, MI"
    assert search._internet_service.calls[0][1]["mode"] == "weather"


@pytest.mark.asyncio
async def test_stock_ticker_supplies_search_query_not_market_price():
    search = dispatcher("stock_market")
    response = await search.run({
        "mode": "stock_market", "query": "", "context": {"ticker": "AAPL"}
    })
    assert response["can_execute"] is True
    assert search._internet_service.calls[0][0] == "AAPL stock market news"


@pytest.mark.asyncio
async def test_stock_company_name_supplies_search_query():
    search = dispatcher("stock_market")
    response = await search.run({
        "mode": "stock_market", "query": "",
        "context": {"company_name": "Example Holdings"}
    })
    assert response["can_execute"] is True
    assert search._internet_service.calls[0][0] == "Example Holdings stock market news"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,context,status", [
    ("weather", {}, "needs_location"),
    ("stock_market", {}, "needs_query"),
    ("general", {}, "needs_query"),
])
async def test_missing_input_returns_error_without_external_request(
    mode, context, status
):
    search = dispatcher(mode)
    response = await search.run({"mode": mode, "query": "", "context": context})
    assert response["status"] == status
    assert response["success"] is False
    assert response["sources"] == []
    assert response["results"] == []
    assert search._internet_service.calls == []


def test_json_schema_is_normalized_for_existing_runtime_extractor():
    request = InternetSearchRequest.from_payload(
        "extract price",
        {"extraction": {
            "type": "schema",
            "schema": '{"fields":{"price":"USD ([0-9]+)"}}',
        }},
    )
    assert request.extraction["schema"] == {
        "fields": {"price": "USD ([0-9]+)"}
    }


@pytest.mark.parametrize("schema", [
    '{"fields":',
    '"text"',
    "1",
    "x" * 17000,
])
def test_invalid_schema_does_not_silently_skip_extraction(schema):
    with pytest.raises(ValueError, match="Extraction schema"):
        InternetSearchRequest.from_payload(
            "extract price", {"extraction": {"schema": schema}}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,query,options,expected_query", [
    ("general", "release notes", {}, "release notes"),
    ("news", "recent releases", {}, "recent releases"),
    ("docs", "FastAPI documentation", {}, "FastAPI documentation"),
    ("deep_research", "public research", {}, "public research"),
    ("structured_extract", "extract price", {}, "extract price"),
    ("weather", "", {"location": "Detroit, MI"}, "weather in Detroit, MI"),
    ("stock_market", "", {"ticker": "AAPL"}, "AAPL stock market news"),
])
async def test_standalone_modes_forward_original_issuer_grant(
    mode, query, options, expected_query,
):
    from unittest.mock import AsyncMock
    from ai_karen_engine.core.runtime.policy import PolicyEvaluationRequest, RuntimePolicyEnforcer
    from ai_karen_engine.extensions.contracts import ExtensionExecutionContext

    issuer = RuntimePolicyEnforcer()
    decision = await issuer.evaluate(PolicyEvaluationRequest(
        user_id="user-1", tenant_id="tenant-1", session_id="session-1",
        correlation_id="corr-1", action="plugin_execution", plugin_id="intelligent-search",
    ))
    assert decision.allowed
    plan = decision.to_authorized_plan()
    ctx = ExtensionExecutionContext(
        request_id="request-1", correlation_id="corr-1", user_id="user-1",
        tenant_id="tenant-1", session_id="session-1",
        policy_decision_id=plan.policy_decision_id,
        allowed_capabilities=list(plan.allowed_capabilities),
        resource_scope=dict(plan.resource_scope),
    )
    payload = {"mode": mode, "query": query, "context": options}
    ctx.bind_standalone_search_authority(issuer, decision, plan, payload)
    original, meter = ctx.standalone_search_authority(
        "intelligent-search", payload=payload, transition="claimed",
    )
    assert original is plan
    assert await meter.reserve_tool_call()
    search = dispatcher(mode)
    transport = AsyncMock(return_value={
        "status": "ok", "sources": [{"url": "https://example.com/grounded"}], "results": [],
    })
    search._internet_service = SimpleNamespace(execute=transport)
    result = await search.run(payload, ctx)
    assert result["can_execute"] is True
    transport.assert_awaited_once()
    args, kwargs = transport.await_args
    assert args == (expected_query,)
    assert kwargs["config_override"]["mode"] == mode
    assert kwargs["authorized_plan"] is plan
    assert kwargs["execution_meter"] is meter
    assert kwargs["context"].budget is plan.budget
    assert kwargs["context"].policy_decision_id == plan.policy_decision_id
    assert kwargs["context"].user_id == ctx.user_id
    assert kwargs["context"].tenant_id == ctx.tenant_id
    assert kwargs["context"].session_id == ctx.session_id
    assert kwargs["context"].request_id == ctx.request_id
    assert kwargs["context"].correlation_id == ctx.correlation_id
    replay = await search.run(payload, ctx)
    assert replay["can_execute"] is False
    transport.assert_awaited_once()
