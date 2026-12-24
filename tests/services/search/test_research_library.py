"""Research library persistence contracts: sanitization, bounds, scope."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from ai_karen_engine.services.search.research_library import (
    ResearchLibraryService,
    ResearchLibraryValidation,
    sanitize_research_snapshot,
)


def _response(**overrides):
    base = {
        "query": "latest Jamaica news",
        "mode": "general",
        "status": "ok",
        "summary": "Recent reporting summarised.",
        "sources": [
            {
                "url": "https://jamaica-gleaner.com/article/1",
                "title": "Headline",
                "snippet": "Snippet text",
                "evidence_level": "fetched_page",
                "publishedDate": "2026-12-23",
            },
            {"url": "javascript:alert(1)", "title": "bad"},
        ],
        "results": [
            {"url": "https://jamaica-gleaner.com/article/1", "content": "passage", "ranking_basis": "passage_lexical"},
        ],
        "citations": [
            {"url": "https://jamaica-gleaner.com/article/1", "title": "Headline"},
            {"url": "ftp://example.org/bad", "title": "bad"},
        ],
        "runtimeAnswer": {
            "text": "A grounded answer.",
            "provider": "hermes_proxy",
            "model": "deepseek/deepseek-v4.1-flash",
        },
        "extractedData": {"temperature_f": 81, "location": "Kingston"},
        "diagnostics": {
            "mode": "general", "strategy": "standard", "latencyMs": 1234,
            "urlsFound": 1, "pagesCrawled": 1, "chunksProduced": 1,
            "degraded": False, "warnings": ["a warning"],
        },
        "metadata": {
            "actual_provider": "hermes_proxy",
            "actual_model": "deepseek/deepseek-v4.1-flash",
            "search_providers": ["searxng"],
            "degraded_mode": False,
            "correlation_id": "must-not-be-stored",
        },
    }
    base.update(overrides)
    return base


def test_snapshot_keeps_only_restorable_evidence_and_provenance():
    snapshot, sources, citations, degraded, provider, model, size = \
        sanitize_research_snapshot(_response())
    assert sources == 1 and citations == 1
    assert degraded is False
    assert provider == "hermes_proxy"
    assert model.endswith("deepseek-v4.1-flash")
    assert snapshot["sources"][0]["url"].startswith("https://")
    assert "citations" in snapshot and len(snapshot["citations"]) == 1
    assert "correlation_id" not in str(snapshot)
    assert "metadata" in snapshot and "search_providers" in snapshot["metadata"]
    assert 0 < size <= 262144


def test_snapshot_records_degradation_honestly():
    snapshot, _, _, degraded, _, _, _ = sanitize_research_snapshot(
        _response(status="degraded", metadata={"degraded_mode": True})
    )
    assert degraded is True
    assert snapshot["metadata"]["degraded"] is True


def test_snapshot_rejects_non_http_only_evidence():
    with pytest.raises(ResearchLibraryValidation):
        sanitize_research_snapshot(_response(
            summary="", sources=[{"url": "javascript:1"}], citations=[], results=[],
            runtimeAnswer=None, extractedData=None, diagnostics=None,
        ))


def test_snapshot_rejects_unbounded_or_oversized_payloads():
    many = [{"url": f"https://example.org/{i}"} for i in range(201)]
    with pytest.raises(ValueError):
        sanitize_research_snapshot(_response(sources=many, citations=[], results=[]))
    huge = {"text": "x" * 20001}
    with pytest.raises(ResearchLibraryValidation):
        sanitize_research_snapshot(_response(runtimeAnswer=huge, sources=[], citations=[], results=[]))


class _Repo:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return {"id": uuid4(), "revision": 1, **{k: kwargs[k] for k in ("title", "query", "mode")}}

    async def list_owned(self, **kwargs):
        self.calls.append(("list", kwargs))
        return []

    async def get_owned(self, **kwargs):
        self.calls.append(("get", kwargs))
        return None

    async def rename_owned(self, **kwargs):
        self.calls.append(("rename", kwargs))
        return {"id": kwargs["investigation_id"], "title": kwargs["title"]}

    async def delete_owned(self, **kwargs):
        return True

    async def add_revision(self, **kwargs):
        self.calls.append(("revision", kwargs))
        return {"id": kwargs["investigation_id"], "current_revision": kwargs["expected_revision"] + 1}


@pytest.mark.asyncio
async def test_service_rejects_non_authenticated_scope_before_persistence():
    service = ResearchLibraryService(_Repo())
    for tenant, owner in (("", "u"), ("default", "u"), ("dev-tenant", "u"), ("t", "")):
        with pytest.raises(PermissionError):
            await service.create(
                tenant_id=tenant, owner_id=owner, title="Title",
                query="q", mode="general", response=_response(),
            )


@pytest.mark.asyncio
async def test_service_bounds_title_and_query():
    service = ResearchLibraryService(_Repo())
    tenant, owner = str(uuid4()), str(uuid4())
    for title, query in (("", "q"), ("x" * 201, "q"), ("t", ""), ("t", "x" * 4001)):
        with pytest.raises(ResearchLibraryValidation):
            await service.create(
                tenant_id=tenant, owner_id=owner, title=title,
                query=query, mode="general", response=_response(),
            )


@pytest.mark.asyncio
async def test_service_create_passes_sanitized_snapshot_and_counts():
    repo = _Repo()
    service = ResearchLibraryService(repo)
    result = await service.create(
        tenant_id=str(uuid4()), owner_id=str(uuid4()), title="Jamaica",
        query="latest Jamaica news", mode="general", response=_response(),
    )
    assert result["revision"] == 1
    kind, kwargs = repo.calls[-1]
    assert kind == "create"
    assert kwargs["source_count"] == 1 and kwargs["citation_count"] == 1
    assert kwargs["provider"] == "hermes_proxy"
    assert kwargs["snapshot"]["runtimeAnswer"]["text"] == "A grounded answer."


@pytest.mark.asyncio
async def test_service_refresh_uses_expected_revision_and_keeps_title():
    repo = _Repo()
    service = ResearchLibraryService(repo)
    investigation_id = uuid4()

    async def existing(**kwargs):
        return {
            "id": investigation_id, "query": "old query", "mode": "general",
            "current_revision": 2,
        }

    repo.get_owned = existing
    result = await service.refresh(
        tenant_id=str(uuid4()), owner_id=str(uuid4()),
        investigation_id=str(investigation_id), expected_revision=2,
        response=_response(),
    )
    assert result["current_revision"] == 3
    kind, kwargs = repo.calls[-1]
    assert kind == "revision" and kwargs["expected_revision"] == 2
    assert kwargs["query"] == "old query"
