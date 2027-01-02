from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService,
    InternetSearchRequest,
)


class _HostlessFirstSearchClient:
    """Provider that returns malformed rows ahead of usable ones.

    Mirrors SearXNG news aggregates where Google News exposes hostless
    redirect URLs (`http:///url?...`) that can never be crawled.
    """

    def __init__(self, results: list[SimpleNamespace]) -> None:
        self._results = results

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def search(self, **kwargs):
        del kwargs
        return SimpleNamespace(provider="searxng", results=self._results)


@pytest.mark.asyncio
async def test_malformed_rows_do_not_consume_discovery_budget() -> None:
    """Hostless provider rows are skipped without consuming the URL budget."""
    results = [
        SimpleNamespace(url="http:///url?opi=89978449&q=CAESoAEB"),
        SimpleNamespace(url="http:///url?opi=89978449&q=CAESewHEIkXX"),
        SimpleNamespace(url="https://en.wikinews.org/wiki/First_Usable"),
        SimpleNamespace(url="https://www.reuters.com/technology/"),
        SimpleNamespace(url="https://en.wikinews.org/wiki/Third_Usable"),
    ]
    service = InternetCapabilityService(
        search_client=_HostlessFirstSearchClient(results)
    )
    request = InternetSearchRequest.from_payload("technology news", {})

    urls, providers = await service._get_relevant_urls(
        ["technology news"], {}, request, 3,
    )

    assert urls == [
        "https://en.wikinews.org/wiki/First_Usable",
        "https://www.reuters.com/technology/",
        "https://en.wikinews.org/wiki/Third_Usable",
    ]
    assert providers == ["searxng"]


@pytest.mark.asyncio
async def test_discovery_budget_still_caps_accepted_urls() -> None:
    """Acceptance never exceeds max_urls even when only usable rows follow."""
    results = [
        SimpleNamespace(url=f"https://example.org/page/{index}")
        for index in range(8)
    ]
    service = InternetCapabilityService(
        search_client=_HostlessFirstSearchClient(results)
    )
    request = InternetSearchRequest.from_payload("docs", {})

    urls, _providers = await service._get_relevant_urls(
        ["docs"], {}, request, 2,
    )

    assert len(urls) == 2
    assert urls[0] == "https://example.org/page/0"
