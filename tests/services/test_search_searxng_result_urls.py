"""SearXNG result URLs must be fetchable absolute links before aggregation."""

import pytest

from ai_karen_engine.services.search.web_search_client import WebSearchClient
from ai_karen_engine.services.search.web_search_provider_registry import (
    WebSearchProviderRegistry,
)


class _FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return _FakeResponse(self.payload)


def _client(results, *, engines=None):
    searxng = {"enabled": True, "instances": ["http://searxng.internal"]}
    if engines is not None:
        searxng["engines"] = engines
    registry = WebSearchProviderRegistry(settings={"search": {"searxng": searxng}})
    client = WebSearchClient(registry=registry)
    client.session = _FakeSession({"results": results})
    return client


@pytest.mark.asyncio
async def test_searxng_rejects_unresolvable_engine_redirect_urls():
    client = _client(
        [
            {"title": "wrapped", "url": "http:///go/v1/opaque-token"},
            {"title": "relative", "url": "/local/redirect"},
        ]
    )

    response = await client._search_searxng("pgvector", max_results=5)

    assert response.results == []
    assert "2 result URL(s)" in response.error
    assert "not absolute http(s) links" in response.error


@pytest.mark.asyncio
async def test_searxng_keeps_only_absolute_results_and_normalizes_scheme_relative():
    client = _client(
        [
            {"title": "wrapped", "url": "http:///go/v1/opaque-token"},
            {"title": "scheme relative", "url": "//example.org/article"},
            {"title": "absolute", "url": "https://example.net/docs"},
        ]
    )

    response = await client._search_searxng("pgvector", max_results=5)

    assert response.provider == "searxng"
    assert [result.url for result in response.results] == [
        "https://example.org/article",
        "https://example.net/docs",
    ]


@pytest.mark.asyncio
async def test_searxng_forwards_configured_engines_to_instance():
    client = _client(
        [{"title": "absolute", "url": "https://example.net/docs"}],
        engines=["yahoo"],
    )

    await client._search_searxng("pgvector", max_results=5)

    assert client.session.calls[0]["params"]["engines"] == "yahoo"
