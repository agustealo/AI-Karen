"""KIS-AUDIT-02: prove bounded crawl traversal and observed diagnostics."""

import time

import pytest

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService,
    InternetExecutionContext,
    InternetSearchRequest,
)


class CrawlStub:
    """Test-only deterministic crawler. Production always uses Crawl4AI guards."""

    available = True

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    async def fetch_many(self, urls, *, bypass_cache=False, depth=0):
        self.calls.append((list(urls), bypass_cache, depth))
        return [
            dict(self.pages.get(url, {"url": url, "success": False, "error": "unavailable"}))
            for url in urls
        ]


def page(url, *links):
    return {
        "url": url,
        "markdown": "Verified public content",
        "success": True,
        "links": [{"url": item, "text": "Source"} for item in links],
    }


def request(crawl=None):
    return InternetSearchRequest.from_payload("public information", {"crawl": crawl} if crawl else {})


def test_limits_and_cache_are_normalized_once():
    normalized = request({
        "enabled": True,
        "max_pages": 1000,
        "max_depth": 100,
        "use_cache": False,
        "include_domains": ["docs.example"],
        "exclude_domains": ["blocked.docs.example"],
    })
    assert normalized.crawl_max_pages == 25
    assert normalized.crawl_max_depth == 5
    assert normalized.bypass_cache is True
    assert normalized.crawl_allowed_domains == ["docs.example"]
    assert normalized.crawl_blocked_domains == ["blocked.docs.example"]
    assert request({"enabled": True}).crawl_max_depth == 1


@pytest.mark.asyncio
async def test_default_crawl_keeps_original_seed_coverage_without_link_following():
    root = "https://docs.example/start"
    other = "https://docs.example/other"
    crawler = CrawlStub({
        root: page(root, "/discovered"),
        other: page(other),
    })
    service = InternetCapabilityService(crawler=crawler)
    attempted = []
    found = await service._crawl_many([root, other], request(), page_budget=2, attempt_sink=attempted)
    assert attempted == [root, other]
    assert len(found) == 2
    assert [x[2] for x in crawler.calls] == [0]
    assert "/discovered" not in str(attempted)


@pytest.mark.asyncio
async def test_deep_crawl_observes_page_depth_domains_and_runtime_budget():
    start = "https://docs.example/start"
    first = "https://docs.example/first"
    second = "https://docs.example/second"
    third = "https://docs.example/third"
    crawler = CrawlStub({
        start: page(start, "/first", "/second", "https://external.example/escape",
                    "https://blocked.docs.example/page", "http://127.0.0.1/private"),
        first: page(first, "/third"),
        second: page(second),
        third: page(third),
    })
    service = InternetCapabilityService(crawler=crawler)
    normalized = request({
        "enabled": True, "max_pages": 10, "max_depth": 3,
        "include_domains": ["docs.example"],
        "exclude_domains": ["blocked.docs.example"],
        "use_cache": False,
    })
    attempted = []
    found = await service._crawl_many(
        [start], normalized, page_budget=4, attempt_sink=attempted
    )
    assert attempted == [start, first, second, third]
    assert [page["depth"] for page in found] == [0, 1, 1, 2]
    assert [depth for _, _, depth in crawler.calls] == [0, 1, 2]
    assert all(bypass for _, bypass, _ in crawler.calls)
    assert len(attempted) == 4


@pytest.mark.asyncio
async def test_page_failures_and_missing_results_do_not_become_sources():
    root = "https://docs.example/good"
    missing = "https://docs.example/missing"
    crawler = CrawlStub({
        root: page(root),
        missing: {"url": missing, "success": False, "error": "robots_blocked"},
    })
    service = InternetCapabilityService(crawler=crawler)
    attempted = []
    found = await service._crawl_many(
        [root, missing], request(), page_budget=2, attempt_sink=attempted
    )
    assert len(attempted) == 2
    assert len(found) == 1
    assert service._normalize_crawl_results([None]) == []

    response = service._build_response(
        request=request(),
        mode="general",
        strategy={"query_strategy": "broad"},
        expanded_queries=["public information"],
        urls=[root, missing],
        crawl_results=found,
        processed_chunks=[],
        start_time=time.perf_counter(),
        degraded=True,
        warnings=["1 crawl attempt did not return a usable page."],
        execution_context=InternetExecutionContext(),
        crawl_attempts=attempted,
        crawl_elapsed_ms=19,
    )
    assert response["crawl"]["pages_requested"] == 2
    assert response["crawl"]["pages_succeeded"] == 1
    assert response["crawl"]["pages_failed"] == 1
    assert response["crawl"]["latency_ms"] == 19
    assert response["crawl"]["degraded"] is True
    assert response["crawl"]["capabilities"]["deep_traversal"] is False
    assert response["metadata"]["degraded"] is True


@pytest.mark.asyncio
async def test_redirected_pages_outside_seed_domain_are_not_evidence_or_new_seeds():
    origin = "https://docs.example/start"
    crawler = CrawlStub({
        origin: {
            "url": origin,
            "final_url": "https://external.example/private",
            "success": True,
            "markdown": "Not authorized as source content",
            "links": [{"url": "https://docs.example/should-not-follow"}],
        },
    })
    service = InternetCapabilityService(crawler=crawler)
    attempts = []
    found = await service._crawl_many(
        [origin],
        request({"enabled": True, "max_pages": 4, "max_depth": 2}),
        page_budget=4,
        attempt_sink=attempts,
    )
    assert attempts == [origin]
    assert found == []
    assert len(crawler.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration_ms", "prior_seconds", "discovery_seconds", "expected_crawl_timeout"),
    [(None, 0.0, 3.1, None), (30000, 0.0, 3.1, None),
     (2000, 1.5, 0.6, None), (2000, 1.0, 0.25, 0.75),
     (30000, 0.0, 1.0, 2.0), (0, 0.0, 0.0, None)],
)
async def test_discovery_and_crawl_share_original_deadline(
    monkeypatch, duration_ms, prior_seconds, discovery_seconds, expected_crawl_timeout,
):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from ai_karen_engine.core.runtime import contracts
    from ai_karen_engine.core.runtime.contracts import (
        AuthorizedExecutionPlan, ExecutionBudget, ExecutionBudgetMeter, ExecutionContext,
    )
    from ai_karen_engine.services.tooling import internet_capability_service as module

    now = [100.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    monkeypatch.setattr(contracts, "time", SimpleNamespace(monotonic=lambda: now[0]))
    service = InternetCapabilityService()
    url = "https://docs.example/start"
    timeouts = []

    async def wait_for(awaitable, *, timeout):
        timeouts.append(timeout)
        return await asyncio.wait_for(awaitable, timeout=timeout)

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(
        wait_for=wait_for, TimeoutError=asyncio.TimeoutError,
    ))
    async def discover(*args, **kwargs):
        now[0] += discovery_seconds
        kwargs["discovery_sink"].append({
            "url": url, "title": "Observed source", "snippet": "Observed source excerpt.",
            "evidence_level": "search_snippet", "search_provider": "test-provider",
        })
        return [url], ["test-provider"]

    service._get_relevant_urls = AsyncMock(side_effect=discover)
    service._crawl_many = AsyncMock(return_value=[])
    service._persist_article_documents = AsyncMock()
    context = ExecutionContext(request_id="req", correlation_id="corr", user_id="user",
                               tenant_id="tenant", session_id="session",
                               allowed_capabilities=["web.search"])
    authority = {}
    if duration_ms is not None:
        budget = ExecutionBudget(max_duration_ms=duration_ms, max_external_requests=5)
        plan = AuthorizedExecutionPlan(
            execution_id="exec", policy_decision_id="policy", authorized_user_id="user",
            authorized_tenant_id="tenant", authorized_session_id="session",
            allowed_capabilities=["web.search"], budget=budget,
        )
        meter = ExecutionBudgetMeter(budget)
        meter.start()
        now[0] += prior_seconds
        context.policy_decision_id = plan.policy_decision_id
        context.budget = budget
        authority = {"authorized_plan": plan, "execution_meter": meter}

    result = await service.execute(
        "public information", config_override={"mode": "general", "timeout_seconds": 3},
        context=context, **authority,
    )
    if expected_crawl_timeout is None:
        service._crawl_many.assert_not_awaited()
        service._persist_article_documents.assert_not_awaited()
        assert result["metadata"]["degraded"] is True
        if duration_ms == 0:
            service._get_relevant_urls.assert_not_awaited()
            assert not result["sources"]
            assert not timeouts
        else:
            assert len(timeouts) == 1
            assert result["sources"][0]["evidence_level"] == "search_snippet"
            assert result["sources"][0]["url"] == url
    else:
        service._crawl_many.assert_awaited_once()
        assert len(timeouts) == 2
        assert timeouts[1] == pytest.approx(expected_crawl_timeout)
        assert timeouts[1] < timeouts[0]
