"""Durable research library: identity, revisions and bounded evidence snapshots.

This service stores only what the consumer can legitimately render again. It
never executes retrieval, calls a provider, or invents evidence. Provenance and
degradation are recorded per revision so restore is honest.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from ai_karen_engine.persistence.repositories.research_investigation_repository import (
    ResearchInvestigationConflict,
    ResearchInvestigationNotFound,
    ResearchInvestigationRepository,
)

MAX_TITLE = 200
MAX_QUERY = 4000
MAX_MODE = 32
MAX_SOURCES = 200
MAX_RESULTS = 200
MAX_CITATIONS = 200
MAX_SNAPSHOT_BYTES = 262144
MAX_SUMMARY = 8000
MAX_ANSWER = 20000

_SOURCE_URL = 2000
_SOURCE_TEXT = 4000


class ResearchLibraryValidation(ValueError):
    """Consumer payload cannot be stored faithfully."""


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    return text[:limit]


def _http_url(value: Any) -> str:
    text = _text(value, _SOURCE_URL).strip()
    if not (text.startswith("https://") or text.startswith("http://")):
        return ""
    return text


def _source(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    url = _http_url(item.get("url"))
    if not url:
        return None
    source = {
        "url": url,
        "title": _text(item.get("title"), 300),
        "snippet": _text(item.get("snippet"), _SOURCE_TEXT),
        "content": _text(item.get("content"), _SOURCE_TEXT),
        "domain": _text(item.get("domain"), 255),
        "evidence_level": _text(item.get("evidence_level"), 32),
        "publishedDate": _text(item.get("publishedDate"), 64),
        "article_id": _text(item.get("article_id"), 128),
    }
    return {key: value for key, value in source.items() if value}


def _result(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    url = _http_url(item.get("url"))
    content = value = _text(item.get("content") or item.get("snippet"), _SOURCE_TEXT)
    if not url and not value:
        return None
    result = {
        "url": url,
        "title": _text(item.get("title"), 300),
        "content": content,
        "ranking_basis": _text(item.get("ranking_basis"), 64),
    }
    return {key: value for key, value in result.items() if value}


def _citation(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    url = _http_url(item.get("url"))
    if not url:
        return None
    return {"url": url, "title": _text(item.get("title"), 300)}


def sanitize_research_snapshot(response: Any) -> tuple[dict[str, Any], int, int, bool, str, str, int]:
    """Return (snapshot, source_count, citation_count, degraded, provider, model, bytes)."""
    if not isinstance(response, dict):
        raise ResearchLibraryValidation("response must be an object")

    sources = [source for source in (_source(item) for item in (response.get("sources") or [])) if source]
    results = [result for result in (_result(item) for item in (response.get("results") or [])) if result]
    citations = [citation for citation in (_citation(item) for item in (response.get("citations") or [])) if citation]
    if len(sources) > MAX_SOURCES or len(results) > MAX_RESULTS or len(citations) > 200:
        raise ResearchLibraryValidation("research_snapshot_too_many_items")

    snapshot: dict[str, Any] = {}
    summary = _text(response.get("summary"), MAX_SUMMARY)
    if summary:
        snapshot["summary"] = summary
    if sources:
        snapshot["sources"] = sources
    if results:
        snapshot["results"] = results
    if citations:
        snapshot["citations"] = citations

    answer = response.get("runtimeAnswer")
    if isinstance(answer, dict):
        raw_answer = str(answer.get("text") or "")
        if len(raw_answer) > MAX_ANSWER:
            raise ResearchLibraryValidation("research_answer_too_large")
        answer_text = _text(raw_answer, MAX_ANSWER)
        if answer_text:
            snapshot["runtimeAnswer"] = {
                "text": answer_text,
                "provider": _text(answer.get("provider"), 128),
                "model": _text(answer.get("model"), 256),
            }

    extracted = response.get("extractedData")
    if isinstance(extracted, dict) and extracted:
        extracted_json = json.dumps(extracted, ensure_ascii=False, sort_keys=True, allow_nan=False)
        if len(extracted_json.encode("utf-8")) > 32000:
            raise ResearchLibraryValidation("research_extracted_data_too_large")
        snapshot["extractedData"] = extracted

    diagnostics = response.get("diagnostics")
    if isinstance(diagnostics, dict):
        kept = {
            "mode": _text(diagnostics.get("mode"), MAX_MODE),
            "strategy": _text(diagnostics.get("strategy"), 64),
            "latencyMs": diagnostics.get("latencyMs")
            if type(diagnostics.get("latencyMs")) in (int, float) else None,
            "urlsFound": diagnostics.get("urlsFound")
            if type(diagnostics.get("urlsFound")) is int else None,
            "pagesCrawled": diagnostics.get("pagesCrawled")
            if type(diagnostics.get("pagesCrawled")) is int else None,
            "chunksProduced": diagnostics.get("chunksProduced")
            if type(diagnostics.get("chunksProduced")) is int else None,
            "degraded": bool(diagnostics.get("degraded")),
            "warnings": [
                _text(w, 500) for w in (diagnostics.get("warnings") or [])[:20]
                if isinstance(w, str)
            ],
        }
        snapshot["diagnostics"] = {
            key: value for key, value in kept.items() if value not in (None, "", [])
        }

    metadata = response.get("metadata") if isinstance(response.get("metadata"), dict) else {}
    degraded = bool(
        response.get("status") == "degraded"
        or metadata.get("degraded") is True
        or metadata.get("degraded_mode") is True
    )
    provider = _text(answer.get("provider") if isinstance(answer, dict) else "", 128) \
        or _text(response.get("provider"), 128) \
        or _text(metadata.get("actual_provider"), 128) \
        or _text(metadata.get("provider"), 128)
    model = _text(answer.get("model") if isinstance(answer, dict) else "", 256) \
        or _text(metadata.get("actual_model"), 256)
    metadata_view = {
        key: _text(metadata.get(key), 128)
        for key in ("response_source", "search_providers_joined")
        if metadata.get(key)
    }
    search_providers = [
        _text(item, 64) for item in (metadata.get("search_providers") or [])[:10]
        if isinstance(item, str)
    ]
    if search_providers:
        metadata_view["search_providers"] = search_providers
    if degraded:
        metadata_view["degraded"] = True
    if metadata_view:
        snapshot["metadata"] = metadata_view

    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False)
    size = len(encoded.encode("utf-8"))
    if size > MAX_SNAPSHOT_BYTES:
        raise ResearchLibraryValidation("research_snapshot_too_large")
    if not snapshot or not (sources or results or citations or snapshot.get("runtimeAnswer")):
        raise ResearchLibraryValidation("response has no storable evidence")
    return snapshot, len(sources), len(citations), degraded, provider, model, size


class ResearchLibraryService:
    def __init__(self, repository: ResearchInvestigationRepository | None = None) -> None:
        self.repository = repository or ResearchInvestigationRepository()

    @staticmethod
    def _scope(tenant_id: str, owner_id: str) -> tuple[UUID, UUID]:
        tenant = str(tenant_id or "").strip()
        owner = str(owner_id or "").strip()
        if not tenant or tenant in {"default", "dev-tenant"} or not owner:
            raise PermissionError("Authenticated tenant and user required")
        return UUID(tenant), UUID(owner)

    @staticmethod
    def _title(title: str) -> str:
        clean = str(title or "").replace("\x00", "").strip()
        if not clean or len(clean) > MAX_TITLE:
            raise ResearchLibraryValidation("title must be 1-200 characters")
        return clean

    @staticmethod
    def _query(query: str) -> str:
        clean = str(query or "").replace("\x00", "").strip()
        if not clean or len(clean) > MAX_QUERY:
            raise ResearchLibraryValidation("query must be 1-4000 characters")
        return clean

    @staticmethod
    def _mode(mode: str) -> str:
        clean = str(mode or "").strip()
        if not clean or len(clean) > MAX_MODE:
            raise ResearchLibraryValidation("mode must be 1-32 characters")
        return clean

    async def create(
        self, *, tenant_id: str, owner_id: str, title: str, query: str,
        mode: str, response: Any,
    ) -> dict[str, Any]:
        tenant, owner = self._scope(tenant_id, owner_id)
        snapshot, sources, citations, degraded, provider, model, size = \
            sanitize_research_snapshot(response)
        return await self.repository.create(
            tenant_id=tenant, owner_id=owner, title=self._title(title),
            query=self._query(query), mode=self._mode(mode), snapshot=snapshot,
            snapshot_bytes=size, source_count=sources,
            citation_count=citations, degraded=degraded, provider=provider,
            model=model,
        )

    async def list(
        self, *, tenant_id: str, owner_id: str, search: str | None, limit: int,
    ) -> list[dict[str, Any]]:
        tenant, owner = self._scope(tenant_id, owner_id)
        return await self.repository.list_owned(
            tenant_id=tenant, owner_id=owner, search=search, limit=limit,
        )

    async def get(
        self, *, tenant_id: str, owner_id: str, investigation_id: str,
        revision: int | None = None,
    ) -> dict[str, Any]:
        tenant, owner = self._scope(tenant_id, owner_id)
        try:
            identifier = UUID(str(investigation_id))
        except (TypeError, ValueError) as exc:
            raise ResearchInvestigationNotFound("Investigation not found") from exc
        found = await self.repository.get_owned(
            tenant_id=tenant, owner_id=owner, investigation_id=identifier,
            revision=revision,
        )
        if found is None:
            raise ResearchInvestigationNotFound("Investigation not found")
        return found

    async def rename(
        self, *, tenant_id: str, owner_id: str, investigation_id: str,
        title: str, expected_updated_at: datetime,
    ) -> dict[str, Any]:
        tenant, owner = self._scope(tenant_id, owner_id)
        return await self.repository.rename_owned(
            tenant_id=tenant, owner_id=owner,
            investigation_id=UUID(str(investigation_id)),
            title=self._title(title), expected_updated_at=expected_updated_at,
        )

    async def delete(
        self, *, tenant_id: str, owner_id: str, investigation_id: str,
    ) -> bool:
        tenant, owner = self._scope(tenant_id, owner_id)
        return await self.repository.delete_owned(
            tenant_id=tenant, owner_id=owner,
            investigation_id=UUID(str(investigation_id)),
        )

    async def refresh(
        self, *, tenant_id: str, owner_id: str, investigation_id: str,
        expected_revision: int, response: Any, query: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        tenant, owner = self._scope(tenant_id, owner_id)
        current = await self.get(
            tenant_id=tenant_id, owner_id=owner_id,
            investigation_id=investigation_id,
        )
        snapshot, sources, citations, degraded, provider, model, size = \
            sanitize_research_snapshot(response)
        return await self.repository.add_revision(
            tenant_id=tenant, owner_id=owner,
            investigation_id=UUID(str(investigation_id)),
            expected_revision=int(expected_revision),
            query=self._query(query if query is not None else current["query"]),
            mode=self._mode(mode if mode is not None else current["mode"]),
            snapshot=snapshot, snapshot_bytes=size, source_count=sources,
            citation_count=citations, degraded=degraded, provider=provider,
            model=model,
        )


__all__ = [
    "ResearchLibraryService",
    "ResearchLibraryValidation",
    "ResearchInvestigationConflict",
    "ResearchInvestigationNotFound",
    "sanitize_research_snapshot",
]
