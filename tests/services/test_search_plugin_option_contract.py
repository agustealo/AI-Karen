"""IS-001: one canonical request adapter preserves plugin search restrictions."""

from types import SimpleNamespace

import pytest

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService,
    InternetSearchRequest,
)


def test_prepared_mode_policies_are_consumed_by_runtime_request():
    prepared = {
        "mode": "news",
        "max_urls": 8,
        "freshness_bias": 0.95,
        "search_profile": {
            "prefer_recent": True,
            "prefer_official_sources": False,
            "allow_forum_results": False,
        },
        "domain_policy": {
            "allowed_domains": ["https://allowed.example", "https://blocked.allowed.example"],
            "blocked_domains": ["blocked.allowed.example"],
        },
        "time_policy": {
            "time_range": "w",
            "published_after": "2026-11-01",
            "published_before": "2026-11-23",
        },
        # Untrusted informational hints must not become the execution identity.
        "context_hints": {"user_id": "spoofed", "tenant_id": "another-tenant"},
    }

    request = InternetSearchRequest.from_payload("release updates", prepared)

    assert request.max_urls == 8
    assert request.freshness_bias == 0.95
    assert request.prefer_recent is True
    assert request.prefer_official_sources is False
    assert request.allow_forum_results is False
    assert request.allowed_domains == ["allowed.example", "blocked.allowed.example"]
    assert request.blocked_domains == ["blocked.allowed.example"]
    assert request.time_range == "w"
    assert request.published_after == "2026-11-01"
    assert request.published_before == "2026-11-23"

    strategy = request.strategy_overrides()
    service = object.__new__(InternetCapabilityService)
    assert service._is_url_allowed("https://allowed.example/page", strategy)
    assert not service._is_url_allowed("https://blocked.allowed.example/page", strategy)
    assert not service._is_url_allowed("https://blocked.allowed.example:443/page", strategy)
    assert not service._is_url_allowed("https://someone@blocked.allowed.example/page", strategy)
    assert not service._is_url_allowed("https://elsewhere.example/page", strategy)
    assert not service._is_url_allowed("https:///missing-host", strategy)
    assert "context_hints" not in strategy


def test_explicit_top_level_service_options_remain_compatible():
    request = InternetSearchRequest.from_payload(
        "source policy",
        {
            "allowed_domains": ["top.example"],
            "blocked_domains": ["denied.top.example"],
            "time_range": "d",
            "prefer_recent": False,
            "search_profile": {"prefer_recent": True},
            "domain_policy": {"allowed_domains": ["nested.example"]},
            "time_policy": {"time_range": "w"},
        },
    )
    assert request.allowed_domains == ["top.example"]
    assert request.blocked_domains == ["denied.top.example"]
    assert request.time_range == "d"
    assert request.prefer_recent is False


class _SearchClient:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def search(self, *, query, max_results, time_range=None):
        self.calls.append((query, max_results, time_range))
        return SimpleNamespace(
            provider="provider-test",
            results=[
                SimpleNamespace(url="https://denied.allowed.example/item", title="Denied", snippet=""),
                SimpleNamespace(url="https://outside.example/item", title="Outside", snippet=""),
                SimpleNamespace(url="https://allowed.example/item", title="Allowed", snippet=""),
            ],
        )


@pytest.mark.asyncio
async def test_discovery_filters_disallowed_sources_before_crawling():
    client = _SearchClient()
    request = InternetSearchRequest.from_payload(
        "reliable facts",
        {
            "max_urls": 3,
            "domain_policy": {
                "allowed_domains": ["allowed.example", "denied.allowed.example"],
                "blocked_domains": ["denied.allowed.example"],
            },
            "time_policy": {"time_range": "w"},
        },
    )
    service = InternetCapabilityService(search_client=client)
    urls, providers = await service._get_relevant_urls(
        [request.query], request.strategy_overrides(), request, 3
    )

    assert urls == ["https://allowed.example/item"]
    assert providers == ["provider-test"]
    assert client.calls == [("reliable facts", 3, "w")]


@pytest.mark.asyncio
async def test_web_search_tool_preserves_declared_retrieval_restrictions():
    from unittest.mock import AsyncMock

    from ai_karen_engine.services.tooling.tool_service import ToolInput
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
    from ai_karen_engine.core.runtime.policy import PolicyEvaluationRequest, RuntimePolicyEnforcer

    runtime = ChatExecutionContext(
        user_id="user-1", tenant_id="tenant-1", session_id="session-1",
        request_id="req-1", correlation_id="corr-1",
        authenticated_user=UserData(user_id="user-1", tenant_id="tenant-1"),
    )
    issuer = RuntimePolicyEnforcer()
    decision = await issuer.evaluate(PolicyEvaluationRequest(
        user_id=runtime.user_id, tenant_id=runtime.tenant_id,
        session_id=runtime.session_id, correlation_id=runtime.correlation_id,
        action="web_search", tool_id="web_search",
        requested_capabilities=["web.search"],
    ))
    assert decision.allowed
    plan = decision.to_authorized_plan()
    issuer.bind_chat_model_policy(context=runtime, decision=decision)
    meter = ExecutionBudgetMeter(plan.budget)
    runtime.bind_runtime_model_authority(plan, meter)
    assert await meter.reserve_tool_call()
    tool = WebSearchTool()
    service = SimpleNamespace(execute=AsyncMock(return_value={"results": []}))
    tool._service = service
    result = await tool.execute(ToolInput(
        tool_name="web_search",
        parameters={
            "query": "release notes",
            "mode": "docs",
            "max_urls": 3,
            "allowed_domains": ["example.org"],
            "blocked_domains": ["private.example.org"],
            "time_range": "w",
            "prefer_recent": False,
        },
        user_context={
            **{key: getattr(runtime, key) for key in (
                "user_id", "tenant_id", "session_id", "request_id",
                "correlation_id", "conversation_id",
            )},
            "policy_decision_id": plan.policy_decision_id,
            "authorized_plan": plan, "execution_meter": meter,
            "runtime_search_context": runtime,
        },
        governed_execution=True,
    ))
    assert result.success
    assert service.execute.await_args.kwargs["execution_meter"] is meter
    options = service.execute.await_args.kwargs["config_override"]
    request = InternetSearchRequest.from_payload("release notes", options)
    assert request.allowed_domains == ["example.org"]
    assert request.blocked_domains == ["private.example.org"]
    assert request.time_range == "w"
    assert request.prefer_recent is False
    assert request.max_urls == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("parameters", [
    {"allowed_domains": [" "]},
    {"blocked_domains": [42]},
    {"mode": "weather", "allowed_domains": ["example.org"]},
])
async def test_web_search_tool_rejects_unsupported_or_invalid_restrictions(parameters):
    from unittest.mock import AsyncMock

    from ai_karen_engine.services.tooling.tool_service import ToolInput
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    tool = WebSearchTool()
    service = SimpleNamespace(execute=AsyncMock())
    tool._service = service
    result = await tool.execute(ToolInput(
        tool_name="web_search",
        parameters={"query": "release notes", **parameters},
    ))
    assert not result.success
    service.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["general", "weather"])
async def test_zero_external_budget_blocks_search_and_weather_before_network(mode):
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.runtime.contracts import ExecutionContext

    service = InternetCapabilityService()
    service._get_relevant_urls = AsyncMock()
    context = ExecutionContext(
        request_id="budget-test",
        correlation_id="budget-test",
        user_id="test-user",
        tenant_id="test-tenant",
        allowed_capabilities=["web.search"],
        budget=SimpleNamespace(max_external_requests=0),
    )
    from ai_karen_engine.services.search import weather_observation_provider
    from unittest.mock import patch

    with patch.object(weather_observation_provider, "fetch_weather_observation", new_callable=AsyncMock) as weather:
        result = await service.execute(
            "weather in Detroit" if mode == "weather" else "release notes",
            config_override={"mode": mode},
            context=context,
        )
        weather.assert_not_awaited()
    service._get_relevant_urls.assert_not_awaited()
    assert result["status"] == "permission_denied"
    assert not result.get("sources")
    assert not result.get("results")


def test_zero_external_budget_does_not_force_a_source():
    service = object.__new__(InternetCapabilityService)
    request = InternetSearchRequest.from_payload("release notes", {"max_urls": 5})
    assert service._effective_max_urls(
        {}, request, SimpleNamespace(max_external_requests=0)
    ) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1])
async def test_nonpositive_acquisition_limits_do_not_start_io(limit):
    from unittest.mock import AsyncMock, Mock

    service = object.__new__(InternetCapabilityService)
    service._resolve_search_client = Mock()
    service.crawler = SimpleNamespace(fetch_many=AsyncMock(), fetch_url=AsyncMock())
    request = InternetSearchRequest.from_payload("release notes", {})
    urls = ["https://example.org/release"]
    attempts = []
    assert await service._get_relevant_urls(
        [request.query], {}, request, limit
    ) == ([], [])
    assert service._select_domain_diverse_urls(urls, limit) == []
    assert await service._crawl_many(
        urls, request, page_budget=limit, attempt_sink=attempts
    ) == []
    assert attempts == []
    service._resolve_search_client.assert_not_called()
    service.crawler.fetch_many.assert_not_awaited()
    service.crawler.fetch_url.assert_not_awaited()


@pytest.mark.asyncio
async def test_governed_crawl_rejects_unmetered_adapter():
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.runtime.contracts import ExecutionBudget, ExecutionBudgetMeter

    meter = ExecutionBudgetMeter(ExecutionBudget(max_external_requests=2))
    service = object.__new__(InternetCapabilityService)
    service.crawler = SimpleNamespace(fetch_many=AsyncMock(return_value=[]))
    request = InternetSearchRequest.from_payload("release notes", {})
    with pytest.raises(PermissionError, match="Crawler cannot enforce"):
        await service._crawl_many(
            ["https://example.org/one"], request, page_budget=2, execution_meter=meter
        )
    service.crawler.fetch_many.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_tool_rejects_unbound_meter_before_service():
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.runtime.contracts import ExecutionBudget, ExecutionBudgetMeter
    from ai_karen_engine.services.tooling.tool_service import ToolInput
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    tool = WebSearchTool()
    service = SimpleNamespace(execute=AsyncMock())
    tool._service = service
    result = await tool.execute(ToolInput(
        tool_name="web_search",
        parameters={"query": "release notes"},
        user_context={"execution_meter": ExecutionBudgetMeter(ExecutionBudget())},
    ))
    assert not result.success
    service.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,extra,expected", [
    ("docs", {"docs_hints": {"product": "FastAPI", "version": "0.115", "target_doc_types": ["reference"]}},
     {"docs_query_terms": ("FastAPI", "0.115", "reference")}),
    ("deep_research", {"max_subqueries": 3}, {"max_subqueries": 3}),
])
async def test_web_search_tool_preserves_advanced_mode_specific_options(mode, extra, expected):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
    from ai_karen_engine.core.runtime.policy import PolicyEvaluationRequest, RuntimePolicyEnforcer
    from ai_karen_engine.services.tooling.tool_service import ToolInput
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    runtime = ChatExecutionContext(
        user_id="user-1", tenant_id="tenant-1", session_id="session-1",
        request_id="req-1", correlation_id="corr-1",
        authenticated_user=UserData(user_id="user-1", tenant_id="tenant-1"),
    )
    issuer = RuntimePolicyEnforcer()
    decision = await issuer.evaluate(PolicyEvaluationRequest(
        user_id=runtime.user_id, tenant_id=runtime.tenant_id,
        session_id=runtime.session_id, correlation_id=runtime.correlation_id,
        action="web_search", tool_id="web_search",
        requested_capabilities=["web.search"],
    ))
    assert decision.allowed
    plan = decision.to_authorized_plan()
    issuer.bind_chat_model_policy(context=runtime, decision=decision)
    meter = ExecutionBudgetMeter(plan.budget)
    runtime.bind_runtime_model_authority(plan, meter)
    assert await meter.reserve_tool_call()
    tool = WebSearchTool()
    service = SimpleNamespace(execute=AsyncMock(return_value={"mode": mode, "status": "ok"}))
    tool._service = service
    result = await tool.execute(ToolInput(
        tool_name="web_search",
        parameters={"query": "topic", "mode": mode, **extra},
        user_context={
            **{key: getattr(runtime, key) for key in (
                "user_id", "tenant_id", "session_id", "request_id", "correlation_id", "conversation_id",
            )},
            "policy_decision_id": plan.policy_decision_id,
            "authorized_plan": plan, "execution_meter": meter,
            "runtime_search_context": runtime,
        },
        governed_execution=True,
    ))
    assert result.success
    args = service.execute.await_args.kwargs
    assert args["authorized_plan"] is plan
    assert args["execution_meter"] is meter
    request = InternetSearchRequest.from_payload("topic", args["config_override"])
    assert request.mode == mode
    for key, value in expected.items():
        assert getattr(request, key) == value


def test_docs_hints_apply_to_discovery_not_original_question():
    service = InternetCapabilityService(search_client=_SearchClient(), max_expanded_queries=2)
    request = InternetSearchRequest.from_payload(
        "release notes", {
            "mode": "docs",
            "docs_hints": {
                "product": "PostgreSQL", "version": "17",
                "target_doc_types": ["documentation", "documentation"],
            },
        },
    )
    assert service._plan_discovery_queries(request, "docs") == [
        "release notes PostgreSQL 17 documentation",
    ]
    assert request.query == "release notes"
    assert service._plan_discovery_queries(request, "general") == ["release notes"]


@pytest.mark.asyncio
async def test_deep_research_cap_reaches_actual_search_client():
    client = _SearchClient()
    service = InternetCapabilityService(search_client=client, max_expanded_queries=2)
    request = InternetSearchRequest.from_payload(
        "What is PostgreSQL", {"mode": "deep_research", "research_plan": {"max_subqueries": 1}},
    )
    queries = service._plan_discovery_queries(request, "deep_research")
    assert queries == ["What is PostgreSQL"]
    await service._get_relevant_urls(
        [*queries, "PostgreSQL"], {}, request, 3,
    )
    assert client.calls == [("What is PostgreSQL", 3, None)]


@pytest.mark.parametrize("limit", [True, 0, -1, 6, "2"])
def test_invalid_research_limit_is_not_silently_ignored(limit):
    with pytest.raises(ValueError, match="max_subqueries"):
        InternetSearchRequest.from_payload("research", {"research_plan": {"max_subqueries": limit}})


@pytest.mark.asyncio
async def test_structured_extraction_cannot_trigger_legacy_model_fallback():
    from unittest.mock import AsyncMock

    service = object.__new__(InternetCapabilityService)
    service._extract_llm_fallback = AsyncMock(side_effect=AssertionError("model call not authorized"))
    request = InternetSearchRequest.from_payload(
        "extract fields", {"extraction": {"type": "llm", "instruction": "extract price", "allow_llm_fallback": True}},
    )
    results = await service._apply_extraction([{"text": "Price USD 100", "extracted_content": {"unverified": "old"}}], request)
    assert results == [{"text": "Price USD 100"}]
    service._extract_llm_fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_deterministic_schema_extraction_still_works_without_model():
    service = object.__new__(InternetCapabilityService)
    request = InternetSearchRequest.from_payload(
        "extract price", {"extraction": {"type": "schema", "schema": {"fields": {"price": r"USD ([0-9]+)"}}}},
    )
    results = await service._apply_extraction([{"text": "Price USD 100"}], request)
    assert results[0]["extracted_content"] == {"price": "100"}


@pytest.mark.parametrize("kind", ["llm", "schema", "instruction"])
def test_browser_sdk_never_constructs_an_ungoverned_model_strategy(kind):
    from ai_karen_engine.integrations.web.crawl4ai_integration import Crawl4AIIntegration

    crawler = object.__new__(Crawl4AIIntegration)
    crawler.available = True
    assert crawler._build_extraction_strategy({
        "type": kind, "instruction": "Extract price", "provider": "untrusted",
    }) is None


@pytest.mark.asyncio
async def test_weather_service_preserves_original_meter_and_budget_denial(monkeypatch):
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.runtime.contracts import (
        AuthorizedExecutionPlan, ExecutionBudget, ExecutionBudgetMeter, ExecutionContext,
    )
    from ai_karen_engine.services.search import weather_observation_provider

    budget = ExecutionBudget(max_external_requests=1)
    plan = AuthorizedExecutionPlan(
        execution_id="weather-execution", policy_decision_id="weather-policy",
        authorized_user_id="user-a", authorized_tenant_id="tenant-a",
        authorized_session_id="session-a", allowed_capabilities=["web.search"],
        budget=budget,
    )
    meter = ExecutionBudgetMeter(budget)
    context = ExecutionContext(
        request_id="weather-request", correlation_id="weather-correlation",
        user_id="user-a", tenant_id="tenant-a", session_id="session-a",
        policy_decision_id=plan.policy_decision_id, allowed_capabilities=["web.search"],
        budget=budget,
    )
    adapter = AsyncMock(side_effect=PermissionError("External weather request budget exhausted or invalid."))
    monkeypatch.setattr(weather_observation_provider, "fetch_weather_observation", adapter)
    service = InternetCapabilityService()
    query = "Weather in Detroit"
    result = await service.execute(
        query, config_override={"mode": "weather"}, context=context,
        authorized_plan=plan, execution_meter=meter,
    )
    adapter.assert_awaited_once_with(query, execution_meter=meter)
    assert result["status"] == "permission_denied"
    assert not result["sources"]
    assert not result["results"]


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["web_search", "search-alias"])
@pytest.mark.parametrize("governed", [False, True])
async def test_unbound_search_cannot_use_generic_tool_ingress_or_cache(monkeypatch, alias, governed):
    from unittest.mock import AsyncMock
    from ai_karen_engine.services.tooling.tool_service import ToolInput, ToolOutput, ToolRegistry, ToolService
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    monkeypatch.setattr(ToolService, "_bootstrap_builtin_tools", lambda self: None)
    tool = WebSearchTool()
    acquisition = AsyncMock()
    tool._service = SimpleNamespace(execute=acquisition)
    registry = ToolRegistry()
    assert registry.register_tool(tool, aliases=["search-alias"])
    service = ToolService(registry=registry)
    request = ToolInput(
        tool_name=alias, parameters={"query": "release notes"},
        user_context={"user_id": "user-1", "tenant_id": "tenant-1"},
        governed_execution=governed,
    )
    # Simulate a previously populated compatibility cache entry. Even its
    # presence cannot bypass admission of the resolved registered tool.
    stale_key = "legacy-search-entry"
    service._cache_result(stale_key, tool, ToolOutput(
        success=True, result={"sources": [{"url": "https://example.org"}]},
        execution_time=0.0, request_id=request.request_id,
    ))
    assert service._get_cached_result(stale_key, tool, request) is not None
    assert service._generate_cache_key(request, tool) is None
    denied = await service.execute_tool(request)
    assert denied.success is False
    assert denied.result is None
    acquisition.assert_not_awaited()


@pytest.mark.asyncio
async def test_raw_search_tool_without_original_authority_never_acquires():
    from unittest.mock import AsyncMock
    from ai_karen_engine.tools.web_search_tool import WebSearchTool

    tool = WebSearchTool()
    acquisition = AsyncMock()
    tool._service = SimpleNamespace(execute=acquisition)
    with pytest.raises(PermissionError, match="Original runtime search authority"):
        await tool._execute({"query": "release notes"}, {
            "user_id": "user-1", "tenant_id": "tenant-1",
            "allowed_capabilities": ["web.search"],
        })
    acquisition.assert_not_awaited()
