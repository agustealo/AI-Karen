"""Provider results are admitted on usable URLs, then capped.

SearXNG (and the HTML providers) slice their result list *before* validating
rows, so a malformed or duplicate row consumes an admission slot that a usable
URL behind it would have filled. With two malformed rows ahead of three usable
ones and a limit of three, the client returned one source and the caller saw an
under-supplied search rather than a provider problem.

These tests pin the corrected order (validate -> deduplicate -> cap) and the
diagnostics that make any residual loss visible.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.services.search.web_search_client import (
    SearchResponse,
    SearchResult,
    WebSearchClient,
    canonical_result_url,
)
from ai_karen_engine.services.search.web_search_provider_registry import (
    WebSearchProviderRegistry,
)

MALFORMED = [
    {"title": "wrapped", "url": "http:///go/v1/opaque-token"},
    {"title": "relative", "url": "/local/redirect"},
]
USABLE = [
    {"title": "one", "url": "https://example.org/one"},
    {"title": "two", "url": "https://example.net/two"},
    {"title": "three", "url": "https://example.com/three"},
]


class _FakeJsonResponse:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _FakeHtmlResponse:
    def __init__(self, html):
        self.status = 200
        self._html = html

    async def text(self):
        return self._html

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.response


def _client(payload):
    searxng = {"enabled": True, "instances": ["http://searxng.internal"]}
    registry = WebSearchProviderRegistry(settings={"search": {"searxng": searxng}})
    client = WebSearchClient(registry=registry)
    client.session = _FakeSession(_FakeJsonResponse({"results": payload}))
    return client


@pytest.mark.asyncio
async def test_malformed_rows_do_not_consume_the_result_limit() -> None:
    """The reported reproduction: 2 malformed + 3 usable, limit 3 -> 3 usable."""

    client = _client(MALFORMED + USABLE)

    response = await client._search_searxng("tech headlines", max_results=3)

    assert response.provider == "searxng"
    assert [result.url for result in response.results] == [
        "https://example.org/one",
        "https://example.net/two",
        "https://example.com/three",
    ]
    assert response.total_results == 3


@pytest.mark.asyncio
async def test_duplicate_rows_do_not_consume_the_result_limit() -> None:
    client = _client(
        [
            {"title": "one", "url": "https://example.org/one"},
            {"title": "one again", "url": "https://example.org/one/#section"},
            {"title": "two", "url": "https://example.net/two"},
        ]
    )

    response = await client._search_searxng("tech headlines", max_results=2)

    assert [result.url for result in response.results] == [
        "https://example.org/one",
        "https://example.net/two",
    ]


@pytest.mark.asyncio
async def test_partial_results_report_the_rows_that_were_dropped() -> None:
    client = _client(MALFORMED + USABLE)

    response = await client._search_searxng("tech headlines", max_results=5)

    assert len(response.results) == 3
    assert any("2 result URL(s)" in note for note in response.diagnostics)
    assert any("not absolute http(s) links" in note for note in response.diagnostics)


@pytest.mark.asyncio
async def test_all_malformed_rows_still_name_the_rejection_reason() -> None:
    client = _client(MALFORMED)

    response = await client._search_searxng("tech headlines", max_results=4)

    assert response.results == []
    assert "2 result URL(s)" in response.error
    assert "not absolute http(s) links" in response.error


@pytest.mark.asyncio
async def test_duckduckgo_caps_after_parsing_not_before() -> None:
    html = (
        '<div class="result"><div>no link here</div></div>'
        '<div class="result"><div>still no link</div></div>'
        '<div class="result"><a class="result__a" href="https://example.org/a">A</a></div>'
    )
    client = WebSearchClient(registry=WebSearchProviderRegistry(settings={"search": {}}))
    client.session = _FakeSession(_FakeHtmlResponse(html))

    response = await client._search_duckduckgo("tech headlines", max_results=1)

    assert [result.url for result in response.results] == ["https://example.org/a"]


@pytest.mark.asyncio
async def test_mojeek_caps_after_parsing_not_before() -> None:
    html = (
        '<ul><li class="r2"><span>no anchor</span></li>'
        '<li class="r3"><span>no anchor</span></li>'
        '<li class="r1"><a class="title" href="https://example.org/m">M</a></li></ul>'
    )
    client = WebSearchClient(registry=WebSearchProviderRegistry(settings={"search": {}}))
    client.session = _FakeSession(_FakeHtmlResponse(html))

    response = await client._search_mojeek("tech headlines", max_results=1)

    assert [result.url for result in response.results] == ["https://example.org/m"]


@pytest.mark.asyncio
async def test_aggregation_carries_provider_diagnostics_and_one_url_owner() -> None:
    client = WebSearchClient(
        registry=WebSearchProviderRegistry(settings={"search": {"searxng": {"enabled": True}}})
    )

    async def _provider(candidate, query, max_results, time_range=None, **kwargs):
        return SearchResponse(
            query=query,
            results=[
                SearchResult(title="one", url="https://example.org/one", snippet=""),
                SearchResult(title="dup", url="https://example.org/one#talk", snippet=""),
            ],
            total_results=2,
            provider="searxng",
            diagnostics=["searxng: 2 result URL(s) were not absolute http(s) links"],
        )

    client._search_with_provider = _provider  # type: ignore[assignment]

    response = await client._execute_search("tech headlines", max_results=5, provider="searxng")

    assert [result.url for result in response.results] == ["https://example.org/one"]
    assert response.diagnostics == ["searxng: 2 result URL(s) were not absolute http(s) links"]


def test_canonical_result_url_collapses_fragment_and_trailing_slash() -> None:
    assert canonical_result_url("https://example.org/a/#x") == "https://example.org/a"
    assert canonical_result_url("/local/redirect") is None
    assert canonical_result_url("http:///go/v1/token") is None
