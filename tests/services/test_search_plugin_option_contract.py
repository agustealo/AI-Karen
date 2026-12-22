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

@pytest.mark.asyncio
async def test_news_discovery_uses_eligible_searxng_category_and_original_meter():
    from unittest.mock import AsyncMock, MagicMock
    from ai_karen_engine.core.runtime.contracts import ExecutionBudget, ExecutionBudgetMeter
    from ai_karen_engine.services.search.web_search_client import WebSearchClient
    from ai_karen_engine.services.search.web_search_provider_registry import WebSearchProviderRegistry

    enabled = {"searxng", "duckduckgo"}
    registry = WebSearchProviderRegistry(settings={"search": {
        name: {"enabled": name in enabled, "priority": 1000 if name == "duckduckgo" else 1,
               **({"instances": ["http://searxng:8080"]} if name == "searxng" else {})}
        for name in WebSearchProviderRegistry().descriptors
    }})
    client = WebSearchClient(registry=registry)
    session = MagicMock()
    session.get.return_value.__aenter__.return_value = SimpleNamespace(
        status=200,
        json=AsyncMock(return_value={"results": [{
            "title": "Reporting", "url": "https://report.example/item", "content": "Public report",
            "publishedDate": "2025-01-01",
        }]}),
    )
    client.session = session
    meter = ExecutionBudgetMeter(ExecutionBudget(max_external_requests=1))
    result = await client.search("public news", category="news", time_range="7d", execution_meter=meter)
    assert result.provider == "searxng"
    assert result.results[0].published_date == "2025-01-01"
    assert session.get.call_args.kwargs["params"] == {
        "q": "public news", "format": "json", "safesearch": 1,
        "categories": "news", "time_range": "week",
    }
    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert meter.external_requests == 1
    session.get.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"category": "news"},
    {"time_range": "24h"},
    {"provider": "searxng"},
])
async def test_ineligible_or_explicitly_unavailable_provider_never_downgrades(options):
    from unittest.mock import AsyncMock
    from ai_karen_engine.services.search.web_search_client import WebSearchClient
    from ai_karen_engine.services.search.web_search_provider_registry import WebSearchProviderRegistry

    registry = WebSearchProviderRegistry(settings={"search": {
        name: {"enabled": name == "duckduckgo"}
        for name in WebSearchProviderRegistry().descriptors
    }})
    client = WebSearchClient(registry=registry)
    client._search_with_provider = AsyncMock()
    result = await client.search("topic", **options)
    assert not result.results
    assert result.provider == "none"
    assert result.error_code in {"search_provider_filter_unavailable", "search_provider_unavailable"}
    client._search_with_provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_filtered_provider_failure_never_falls_through_to_unfiltered_search():
    from unittest.mock import AsyncMock
    from ai_karen_engine.services.search.web_search_client import SearchResponse, WebSearchClient
    from ai_karen_engine.services.search.web_search_provider_registry import WebSearchProviderRegistry

    registry = WebSearchProviderRegistry(settings={"search": {
        name: {"enabled": name in {"searxng", "duckduckgo"}}
        for name in WebSearchProviderRegistry().descriptors
    }})
    client = WebSearchClient(registry=registry)
    client._search_with_provider = AsyncMock(return_value=SearchResponse(
        query="topic", results=[], provider="searxng", error="unavailable",
    ))
    result = await client.search("topic", category="news")
    assert not result.results
    client._search_with_provider.assert_awaited_once()
    assert client._search_with_provider.await_args.args[0] == "searxng"


def test_time_range_validation_and_reported_dates_do_not_invent_freshness():
    from datetime import datetime, timezone
    from ai_karen_engine.services.search.web_search_client import (
        normalize_search_time_range, reported_publication_date,
    )
    from ai_karen_engine.services.search.web_search_provider_registry import WebSearchProviderRegistry

    assert normalize_search_time_range("24h") == "d"
    assert normalize_search_time_range("7d") == "w"
    assert InternetSearchRequest.from_payload("topic", {"time_range": "week"}).time_range == "w"
    with pytest.raises(ValueError, match="Unsupported search time range"):
        InternetSearchRequest.from_payload("topic", {"time_range": "13 minutes"})
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    for value in ("yesterday", "2027-01-01", "2026-12-19T12:01:00", 123, None):
        assert reported_publication_date(value, now=now) == (None, None)
    assert reported_publication_date("2026-12-19", now=now) == (
        "2026-12-19", datetime(2026, 12, 19, tzinfo=timezone.utc),
    )
    assert reported_publication_date("2026-12-19T13:00:00+03:00", now=now)[1] == datetime(
        2026, 12, 19, 10, tzinfo=timezone.utc,
    )
    registry = WebSearchProviderRegistry()
    assert registry.select_provider(policy_permitted=[]) is None
    assert registry.sorted_enabled(policy_permitted=[]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("prefer_recent,expected", [
    (None, ["https://new.example/item", "https://old.example/item"]),
    (False, ["https://old.example/item", "https://unknown.example/item"]),
    (True, ["https://new.example/item", "https://old.example/item"]),
])
async def test_resolved_news_mode_ranks_reported_dates_and_bounds_discovery(prefer_recent, expected):
    from unittest.mock import AsyncMock

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    def row(url, published):
        return SimpleNamespace(url=url, title="Report", snippet="Evidence", published_date=published)
    client.search = AsyncMock(side_effect=[
        SimpleNamespace(provider="searxng", results=[
            row("https://old.example/item", "2020-01-01"),
            row("https://unknown.example/item", "not a date"),
        ]),
        SimpleNamespace(provider="searxng", results=[
            row("https://new.example/item", "2025-01-01"),
            row("https://future.example/item", "2099-01-01"),
        ]),
    ])
    service = object.__new__(InternetCapabilityService)
    service.max_expanded_queries = 2
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("topic", {"prefer_recent": prefer_recent})
    sink = []
    urls, providers = await service._get_relevant_urls(
        ["topic", "topic update"], request.strategy_overrides(), request, 2,
        mode="news", discovery_sink=sink,
    )
    assert urls == expected
    assert [row["url"] for row in sink] == expected
    assert all(row["evidence_level"] == "search_snippet" for row in sink)
    assert providers == ["searxng"]
    assert client.search.await_count == 2
    assert all(call.kwargs["category"] == "news" for call in client.search.await_args_list)


@pytest.mark.asyncio
async def test_docs_discovery_prefers_exact_product_version_before_domain_diversity():
    from unittest.mock import AsyncMock

    request = InternetSearchRequest.from_payload("authentication for FastAPI 1.20", {
        "mode": "docs",
        "docs_hints": {"product": "FastAPI", "version": "1.2", "target_doc_types": ["reference"]},
    })
    service = object.__new__(InternetCapabilityService)
    from ai_karen_engine.services.search.search_query_planner import SearchQueryPlanner
    service.planner = SearchQueryPlanner()
    service.max_expanded_queries = 2
    queries = service._plan_discovery_queries(request, "docs")
    assert queries[0] == "authentication for FastAPI 1.20 1.2 reference"
    assert request.query == "authentication for FastAPI 1.20"

    def row(url, title):
        return SimpleNamespace(url=url, title=title, snippet="Authentication reference", published_date=None)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    client.search = AsyncMock(side_effect=[
        SimpleNamespace(provider="searxng", results=[
            row("https://other.example/fastapi/1.20", "FastAPI 1.20 reference"),
            row("https://another.example/fastapi/1.2.3?version=1.2", "FastAPI 1.2.3 reference"),
        ]),
        SimpleNamespace(provider="searxng", results=[
            row("https://docs.example/fastapi/v1.2/auth", "FastAPI v1.2 reference"),
            row("https://docs.example/fastapi/v1.2/security", "FastAPI v1.2 reference"),
        ]),
    ])
    service._resolve_search_client = lambda: client
    sink, warnings = [], []
    urls, _ = await service._get_relevant_urls(
        [queries[0], "FastAPI 1.2 authentication reference"], request.strategy_overrides(),
        request, 2, mode="docs", discovery_sink=sink, warning_sink=warnings,
    )
    assert urls == ["https://docs.example/fastapi/v1.2/auth", "https://docs.example/fastapi/v1.2/security"]
    assert [source["url"] for source in sink] == urls
    assert all(source["evidence_level"] == "search_snippet" for source in sink)
    assert not warnings
    assert all("category" not in call.kwargs for call in client.search.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("prefer_recent,expected", [
    (None, ["https://recent.example/item", "https://older.example/item"]),
    (False, ["https://older.example/item", "https://recent.example/item"]),
])
async def test_market_selectors_reach_discovery_with_news_filter_and_rank_relevance(prefer_recent, expected):
    from unittest.mock import AsyncMock
    from ai_karen_engine.services.search.search_query_planner import SearchQueryPlanner

    request = InternetSearchRequest.from_payload("How did a company perform?", {
        "mode": "stock_market", "market_profile": {"ticker": "a", "company_name": "Agilent Technologies"},
        "time_range": "w", "prefer_recent": prefer_recent,
    })
    service = object.__new__(InternetCapabilityService)
    service.planner = SearchQueryPlanner()
    service.max_expanded_queries = 2
    queries = service._plan_discovery_queries(request, "stock_market")
    assert queries[0] == "How did a company perform? A Agilent Technologies"
    assert service._plan_discovery_queries(request, "general")[0] == request.query
    assert request.query == "How did a company perform?"

    def row(url, title, published):
        return SimpleNamespace(url=url, title=title, snippet="Earnings report", published_date=published)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    client.search = AsyncMock(side_effect=[
        SimpleNamespace(provider="searxng", results=[
            row("https://older.example/item", "Agilent Technologies (A) reports earnings", "2020-01-01"),
            row("https://unrelated.example/item", "a company reports earnings", "2025-01-01"),
        ]),
        SimpleNamespace(provider="searxng", results=[
            row("https://recent.example/item", "Agilent Technologies (A) reports earnings", "2025-01-01"),
            row("https://other.example/item", "Broad market earnings", "2025-01-01"),
        ]),
    ])
    service._resolve_search_client = lambda: client
    sink, warnings = [], []
    urls, _ = await service._get_relevant_urls(
        [queries[0], "Agilent Technologies A earnings"], request.strategy_overrides(), request,
        2, mode="stock_market", discovery_sink=sink, warning_sink=warnings,
    )
    assert urls == expected
    assert [source["url"] for source in sink] == expected
    assert not warnings
    assert all(call.kwargs["category"] == "news" and call.kwargs["time_range"] == "w"
               for call in client.search.await_args_list)


def test_retrieval_affinity_does_not_certify_authority_or_match_version_substrings():
    service = InternetCapabilityService
    for text in ("FastAPI 1.20", "FastAPI 1.2.3", "FastAPI 1.2-rc1", "FastAPI 11.2"):
        assert not service._matches_retrieval_hint(text, "1.2", version=True)
    for text in ("FastAPI v1.2", "FastAPI 1.2.", "/docs/1.2/reference"):
        assert service._matches_retrieval_hint(text, "1.2", version=True)
    assert service._hint_strength({
        "url": "https://evil.example/path?product=FastAPI&version=1.2",
        "title": "Another product", "snippet": "",
    }, "1.2", version=True) == 0
    assert not service._matches_retrieval_hint("a company, on the market", "A", ticker=True)
    assert service._matches_retrieval_hint("Agilent Technologies ($A)", "A", ticker=True)


@pytest.mark.asyncio
async def test_docs_discovery_discloses_missing_version_without_discarding_evidence():
    from unittest.mock import AsyncMock

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    client.search = AsyncMock(return_value=SimpleNamespace(provider="searxng", results=[
        SimpleNamespace(url="https://example.org/fastapi/1.20", title="FastAPI 1.20", snippet="Example", published_date=None),
    ]))
    service = object.__new__(InternetCapabilityService)
    service.max_expanded_queries = 1
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("FastAPI authentication", {
        "mode": "docs", "docs_hints": {"version": "1.2"},
    })
    warnings, sink = [], []
    urls, _ = await service._get_relevant_urls(
        [request.query], {}, request, 1, mode="docs", warning_sink=warnings, discovery_sink=sink,
    )
    assert urls == ["https://example.org/fastapi/1.20"]
    assert sink[0]["evidence_level"] == "search_snippet"
    assert len(warnings) == 1 and "version unverified" in warnings[0]


@pytest.mark.parametrize("payload", [
    {"market_profile": {"ticker": 123}},
    {"market_profile": {"company_name": "x" * 161}},
    {"docs_hints": {"version": {"bad": "shape"}}},
])
def test_invalid_product_market_hints_rejected_before_discovery(payload):
    with pytest.raises(ValueError, match="query hints must be bounded strings"):
        InternetSearchRequest.from_payload("topic", payload)


def test_deep_research_expansion_preserves_question_and_distinct_evidence_lenses():
    from ai_karen_engine.services.search.search_query_planner import SearchQueryPlanner
    planner = SearchQueryPlanner()
    question = "Compare storage engines for local workloads; What are their limitations? What are the benchmarks?"
    queries = planner.generate_queries(question, research=True, limit=5)
    assert queries[0] == question
    assert queries[1] == "Compare storage engines for local workloads"
    assert "What are their limitations" in queries[2]
    assert "What are the benchmarks" in queries[3]
    assert "primary sources original evidence" in queries[4]
    assert len({query.casefold() for query in queries}) == 5
    assert planner.generate_queries(question, research=True, limit=1) == [question]
    single = planner.generate_queries("What is PostgreSQL?", research=True, limit=5)
    assert len(single) == 5
    assert single[0] == "What is PostgreSQL?"
    assert "counterevidence" in single[3]
    assert planner.generate_queries("PostgreSQL") == ["PostgreSQL"]
    long = "research " * 200
    assert planner.generate_queries(long, research=True, limit=5) == [long.strip()]


@pytest.mark.asyncio
@pytest.mark.parametrize("external_limit,expected_searches,expected_crawl", [(5, 3, 2), (1, 1, 0), (7, 5, 2)])
async def test_deep_research_shares_discovery_budget_and_leaves_page_capacity(external_limit, expected_searches, expected_crawl):
    from ai_karen_engine.core.runtime.contracts import ExecutionBudget, ExecutionBudgetMeter
    from ai_karen_engine.services.search.search_query_planner import SearchQueryPlanner
    from ai_karen_engine.services.search.web_search_client import WebSearchClient

    meter = ExecutionBudgetMeter(ExecutionBudget(max_external_requests=external_limit))
    service = object.__new__(InternetCapabilityService)
    service.planner = SearchQueryPlanner()
    service.max_expanded_queries = 5

    class Client:
        calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def search(self, **kwargs):
            assert kwargs["execution_meter"] is meter
            await WebSearchClient._reserve_transport(kwargs)
            self.calls.append(kwargs)
            # A provider's aggregation request must not monopolize future
            # query/crawl capacity (and must not exhaust the hard meter).
            assert not WebSearchClient._discovery_capacity_available(kwargs)
            with pytest.raises(PermissionError, match="scheduling capacity"):
                await WebSearchClient._reserve_transport(kwargs)
            index = len(self.calls)
            return SimpleNamespace(provider="searxng", results=[
                SimpleNamespace(url=f"https://host{index}.example/evidence", title="Evidence",
                                snippet="Retrieved text", published_date=None),
                SimpleNamespace(url="https://shared.example/extra", title="Shared",
                                snippet="Retrieved text", published_date=None),
            ])

    client = Client()
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("PostgreSQL performance", {"mode": "deep_research", "max_subqueries": 5})
    planned = service._plan_discovery_queries(request, "deep_research")
    hits, sink = [], []
    urls, _ = await service._get_relevant_urls(
        planned, request.strategy_overrides(), request, 5, mode="deep_research",
        execution_meter=meter, research_hits=hits, discovery_sink=sink,
    )
    assert len(planned) == 5
    assert len(client.calls) == expected_searches
    assert meter.external_requests == expected_searches and not meter.exhausted
    assert meter.budget.max_external_requests - meter.external_requests == expected_crawl
    assert len(hits) == expected_searches
    assert urls[:expected_searches] == [f"https://host{i}.example/evidence" for i in range(1, expected_searches + 1)]
    assert len(urls) == len(set(urls))
    assert [row["url"] for row in sink] == urls
    for _ in range(expected_crawl):
        assert await meter.reserve_external_request()
    assert meter.external_requests == external_limit and not meter.exhausted


@pytest.mark.asyncio
async def test_unmetered_deep_research_does_not_widen_legacy_discovery():
    from unittest.mock import AsyncMock
    from ai_karen_engine.services.search.search_query_planner import SearchQueryPlanner

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    client.search = AsyncMock(return_value=SimpleNamespace(provider="none", results=[]))
    service = object.__new__(InternetCapabilityService)
    service.planner = SearchQueryPlanner()
    service.max_expanded_queries = 5
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("PostgreSQL performance", {"mode": "deep_research"})
    planned = service._plan_discovery_queries(request, "deep_research")
    hits = []
    await service._get_relevant_urls(planned, {}, request, 5, mode="deep_research", research_hits=hits)
    assert len(planned) == 5
    assert client.search.await_count == 2
    assert hits == [[], []]


@pytest.mark.asyncio
async def test_provider_aggregation_stops_at_research_scheduling_constraint():
    from unittest.mock import AsyncMock
    from ai_karen_engine.core.runtime.contracts import ExecutionBudget, ExecutionBudgetMeter
    from ai_karen_engine.services.search.web_search_client import WebSearchClient, SearchResponse, SearchResult

    meter = ExecutionBudgetMeter(ExecutionBudget(max_external_requests=5))
    registry = SimpleNamespace(
        select_provider=lambda **kwargs: "searxng",
        sorted_enabled=lambda **kwargs: ["searxng", "duckduckgo"],
        get_descriptor=lambda name: SimpleNamespace(health="healthy"),
    )
    client = WebSearchClient(registry=registry, settings={"aggregation": {"max_providers": 2, "min_distinct_hosts": 2}})

    async def transport(provider, query, max_results, time_range, **kwargs):
        await client._reserve_transport(kwargs)
        return SearchResponse(query=query, provider=provider, results=[
            SearchResult(url="https://example.org/item", title="Evidence", snippet="Retrieved passage")
        ])

    client._search_with_provider = AsyncMock(side_effect=transport)
    result = await client._execute_search(
        "research", execution_meter=meter, preserve_external_requests=4,
    )
    assert result.provider == "searxng"
    assert len(result.results) == 1
    assert client._search_with_provider.await_count == 1
    assert meter.external_requests == 1 and not meter.exhausted

    # A stage scheduling limit cannot create authority or relax the original quota.
    with pytest.raises(PermissionError, match="requires an execution meter"):
        await client._reserve_transport({"preserve_external_requests": 0})
    with pytest.raises(PermissionError, match="Invalid discovery scheduling"):
        await client._reserve_transport({"execution_meter": meter, "preserve_external_requests": -1})


def test_research_coverage_only_counts_observed_exact_source_links():
    fetched = "https://one.example/page"
    snippet = "https://two.example/page"
    insight, warning = InternetCapabilityService._research_coverage(
        ["first", "second", "third", "fourth", "fifth"],
        [[fetched], [fetched, snippet], []],
        [{"url": fetched, "evidence_level": "fetched_page"}, {"url": snippet, "evidence_level": "search_snippet"}],
    )
    assert "3/5 planned searches attempted" in insight
    assert "2 returned eligible links; 2 linked to at least one fetched source" in insight
    assert "does not establish complete research or verified claims" in insight
    assert "partial" in warning
    insight, warning = InternetCapabilityService._research_coverage(
        ["first"], [[snippet]], [{"url": snippet, "evidence_level": "search_snippet"}],
    )
    assert "0 linked to at least one fetched source" in insight
    assert "partial" in warning


@pytest.mark.asyncio
async def test_research_cancellation_retains_only_completed_query_links():
    import asyncio

    pending = asyncio.Event()

    class Client:
        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def search(self, **kwargs):
            self.calls += 1
            if self.calls == 2:
                pending.set()
                await asyncio.Event().wait()
            return SimpleNamespace(provider="searxng", results=[
                SimpleNamespace(url="https://one.example/article", title="Report", snippet="Evidence", published_date=None),
            ])

    client = Client()
    service = object.__new__(InternetCapabilityService)
    service.max_expanded_queries = 5
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("research", {"mode": "deep_research"})
    hits, sink = [], []
    task = asyncio.create_task(service._get_relevant_urls(
        ["initial", "second", "third"], {}, request, 3,
        research_hits=hits, discovery_sink=sink, mode="deep_research",
    ))
    await asyncio.wait_for(pending.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert hits == [["https://one.example/article"], []]
    assert [source["url"] for source in sink] == ["https://one.example/article"]


@pytest.mark.asyncio
async def test_discovery_timeout_preserves_only_selected_evidence():
    import asyncio
    from unittest.mock import AsyncMock

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    client = Client()
    client.search = AsyncMock(side_effect=[
        SimpleNamespace(provider="searxng", results=[
            SimpleNamespace(url="https://one.example/item", title="Observed", snippet="Evidence"),
            SimpleNamespace(url="https://two.example/item", title="Extra", snippet="Extra"),
        ]),
        asyncio.CancelledError(),
    ])
    service = object.__new__(InternetCapabilityService)
    service.max_expanded_queries = 2
    service._resolve_search_client = lambda: client
    request = InternetSearchRequest.from_payload("topic")
    sink = []
    with pytest.raises(asyncio.CancelledError):
        await service._get_relevant_urls(
            ["topic", "topic update"], {}, request, 1,
            mode="news", discovery_sink=sink,
        )
    assert [row["url"] for row in sink] == ["https://one.example/item"]
    assert sink[0]["evidence_level"] == "search_snippet"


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
@pytest.mark.parametrize("storage_available", [True, False])
async def test_web_search_tool_preserves_declared_retrieval_restrictions(monkeypatch, storage_available):
    from unittest.mock import AsyncMock, MagicMock

    from ai_karen_engine.services.database.repositories import repository_factory
    from ai_karen_engine.services.tooling.tool_service import ToolInput
    from ai_karen_engine.tools import web_search_tool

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
    article_service = object() if storage_available else None
    article_factory = MagicMock(return_value=article_service)
    service = SimpleNamespace(execute=AsyncMock(return_value={"results": []}))
    acquisition_factory = MagicMock(return_value=service)
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", article_factory)
    monkeypatch.setattr(web_search_tool, "InternetCapabilityService", acquisition_factory)
    tool = web_search_tool.WebSearchTool()
    article_factory.assert_not_called()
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
    article_factory.assert_called_once_with()
    acquisition_factory.assert_called_once_with(article_service=article_service)
    assert tool._get_service() is service
    article_factory.assert_called_once_with()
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
     {
         "docs_product": "FastAPI",
         "docs_version": "0.115",
         "docs_target_doc_types": ("reference",),
     }),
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


@pytest.mark.parametrize("pattern", ["(a+)+", "a.*b", "(a|aa)+", r"(a)\1", "", "a+a+"])
def test_extraction_rejects_unbounded_or_ambiguous_patterns(pattern):
    from ai_karen_engine.services.search.structured_extraction import extraction_spec

    with pytest.raises(ValueError):
        extraction_spec({"type": "schema", "schema": {"price": pattern}})


@pytest.mark.asyncio
async def test_extraction_keeps_conflicting_values_with_exact_source_and_missing_fields():
    import time

    service = InternetCapabilityService()
    request = InternetSearchRequest.from_payload(
        "extract price", {"mode": "structured_extract", "extraction": {
            "type": "schema", "schema": {"fields": {
                "price": r"USD ([0-9]+)", "stock": r"Stock ([0-9]+)",
            }},
        }},
    )
    pages = await service._apply_extraction([
        {"url": "https://first.example/item", "text": "Item price USD 100 and Stock 0. " * 8,
         "extracted_content": {"price": "forged"}},
        {"url": "https://second.example/item", "text": "Item price USD 250. " * 8,
         "extracted_content": {"stock": "forged"}},
    ], request)
    response = service._build_response(
        request=request, mode="structured_extract", strategy={}, expanded_queries=[request.query],
        urls=[page["url"] for page in pages], crawl_results=pages, processed_chunks=[],
        start_time=time.perf_counter(), degraded=False, warnings=[],
        execution_context=SimpleNamespace(correlation_id="test", request_id="test"),
        crawl_attempts=[page["url"] for page in pages],
    )
    data = response["extractedData"]
    assert data["status"] == "partial"
    assert response["diagnostics"]["degraded"]
    first, second = data["records"]
    assert first["source_url"] == pages[0]["url"]
    assert first["fields"]["price"] == {"value": "100", "evidence": "USD 100", "method": "schema"}
    assert first["fields"]["stock"]["value"] == "0"
    assert second["source_url"] == pages[1]["url"]
    assert second["fields"]["price"]["value"] == "250"
    assert second["missing_fields"] == ["stock"]
    assert "forged" not in str(data)


@pytest.mark.asyncio
async def test_instruction_only_extraction_is_not_a_successful_summary():
    service = object.__new__(InternetCapabilityService)
    request = InternetSearchRequest.from_payload("extract price", {
        "extraction": {"type": "instruction", "instruction": "summarize"},
    })
    assert await service._apply_extraction([
        {"text": "Price USD 100", "extracted_content": {"unverified": "old"}},
    ], request) == [{"text": "Price USD 100"}]


@pytest.mark.asyncio
async def test_invalid_extraction_stops_before_discovery():
    from unittest.mock import AsyncMock

    service = InternetCapabilityService()
    service._authorize = AsyncMock()
    service._get_relevant_urls = AsyncMock()
    service._crawl_many = AsyncMock()
    response = await service.execute("extract price", {
        "mode": "structured_extract",
        "extraction": {"type": "schema", "schema": {"price": "(a+)+"}},
    })
    assert response["status"] == "error"
    assert response["can_execute"] is False
    assert response["extractedData"] is None
    service._authorize.assert_awaited_once()
    service._get_relevant_urls.assert_not_awaited()
    service._crawl_many.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("extraction_type", ["llm", "instruction", "semantic"])
async def test_unqualified_semantic_extraction_stops_before_acquisition(extraction_type):
    from unittest.mock import AsyncMock

    service = InternetCapabilityService()
    service._authorize = AsyncMock()
    service._get_relevant_urls = AsyncMock()
    service._crawl_many = AsyncMock()
    result = await service.execute("extract price", {
        "mode": "structured_extract",
        "extraction": {"type": extraction_type, "instruction": "price"},
    })
    assert result["status"] == "error"
    assert result["error_code"] == "semantic_extraction_unqualified"
    assert result["extractedData"] is None
    service._authorize.assert_awaited_once()
    service._get_relevant_urls.assert_not_awaited()
    service._crawl_many.assert_not_awaited()


def test_xpath_extraction_uses_actual_element_text_and_attribute():
    from ai_karen_engine.services.search.structured_extraction import extraction_spec, extract_page

    spec = extraction_spec({"type": "xpath", "target_selectors": {
        "name": "//h1", "code": {"selector": "//span", "attr": "data-code"},
    }})
    receipt = extract_page({"html": '<h1>Actual name</h1><span data-code="0">Ignore</span>'}, spec)
    assert receipt.fields["name"]["value"] == "Actual name"
    assert receipt.fields["code"]["value"] == "0"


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
async def test_raw_search_tool_without_original_authority_never_acquires(monkeypatch):
    from unittest.mock import MagicMock
    from ai_karen_engine.services.database.repositories import repository_factory
    from ai_karen_engine.tools import web_search_tool

    article_factory = MagicMock()
    acquisition_factory = MagicMock()
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", article_factory)
    monkeypatch.setattr(web_search_tool, "InternetCapabilityService", acquisition_factory)
    tool = web_search_tool.WebSearchTool()
    with pytest.raises(PermissionError, match="Original runtime search authority"):
        await tool._execute({"query": "release notes"}, {
            "user_id": "user-1", "tenant_id": "tenant-1",
            "allowed_capabilities": ["web.search"],
        })
    article_factory.assert_not_called()
    acquisition_factory.assert_not_called()
