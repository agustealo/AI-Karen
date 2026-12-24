"""Thin HTTP ingress for the durable research library."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.plugins import plugins as plugins_module


def _user(tenant: str | None = None):
    return {
        "user_id": str(uuid4()),
        "tenant_id": tenant or str(uuid4()),
    }


def _response():
    return {
        "status": "ok",
        "summary": "evidence",
        "sources": [{"url": "https://example.org/a", "title": "A", "snippet": "s"}],
        "citations": [{"url": "https://example.org/a", "title": "A"}],
    }


class _FakeService:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return {"id": uuid4(), **{k: kwargs[k] for k in ("title", "query", "mode")}, "revision": 1}

    async def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        return []

    async def get(self, **kwargs):
        self.calls.append(("get", kwargs))
        return {"id": kwargs["investigation_id"], "evidence": {"revision": 1}}

    async def rename(self, **kwargs):
        self.calls.append(("rename", kwargs))
        return {"id": kwargs["investigation_id"], "title": kwargs["title"]}

    async def delete(self, **kwargs):
        return True

    async def refresh(self, **kwargs):
        self.calls.append(("refresh", kwargs))
        return {"id": kwargs["investigation_id"], "current_revision": 2}


@pytest.fixture()
def fake_service(monkeypatch):
    import ai_karen_engine.services.search.research_library as library

    service = _FakeService()
    monkeypatch.setattr(library, "ResearchLibraryService", lambda *a, **k: service)
    return service


@pytest.mark.asyncio
async def test_create_investigation_uses_authenticated_scope_only(fake_service):
    user = _user()
    payload = plugins_module.ResearchInvestigationCreateRequest(
        title="Jamaica briefing", query="latest Jamaica news", mode="general", response=_response(),
    )
    result = await plugins_module.create_research_investigation(payload, current_user=user)
    assert result["investigation"]["title"] == "Jamaica briefing"
    kind, kwargs = fake_service.calls[-1]
    assert kind == "create"
    assert kwargs["tenant_id"] == user["tenant_id"] and kwargs["owner_id"] == user["user_id"]


@pytest.mark.asyncio
async def test_create_rejects_default_or_unauthenticated_scope(fake_service):
    payload = plugins_module.ResearchInvestigationCreateRequest(
        title="T", query="q", mode="general", response=_response(),
    )
    for user in (_user(tenant="default"), _user(tenant="dev-tenant"), {"user_id": "", "tenant_id": "t"}):
        with pytest.raises(HTTPException) as error:
            await plugins_module.create_research_investigation(payload, current_user=user)
        assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_list_returns_only_bounded_owner_records(fake_service):
    user = _user()
    result = await plugins_module.list_research_investigations(search="jamaica", limit=10, current_user=user)
    assert result == {"investigations": [], "total": 0}
    kind, kwargs = fake_service.calls[-1]
    assert kind == "list" and kwargs["tenant_id"] == user["tenant_id"]


@pytest.mark.asyncio
async def test_get_missing_investigation_is_404(fake_service):
    from ai_karen_engine.persistence.repositories.research_investigation_repository import (
        ResearchInvestigationNotFound,
    )

    async def missing(**kwargs):
        raise ResearchInvestigationNotFound("missing")

    fake_service.get = missing
    with pytest.raises(HTTPException) as error:
        await plugins_module.get_research_investigation(str(uuid4()), revision=None, current_user=_user())
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_rename_conflict_is_409(fake_service):
    from ai_karen_engine.persistence.repositories.research_investigation_repository import (
        ResearchInvestigationConflict,
    )

    async def conflict(**kwargs):
        raise ResearchInvestigationConflict("stale")

    fake_service.rename = conflict
    payload = plugins_module.ResearchInvestigationRenameRequest(
        title="New title", expected_updated_at=datetime.now(timezone.utc),
    )
    with pytest.raises(HTTPException) as error:
        await plugins_module.rename_research_investigation(str(uuid4()), payload, current_user=_user())
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_delete_reports_missing_without_faking_success(monkeypatch):
    import ai_karen_engine.services.search.research_library as library

    service = _FakeService()

    async def absent(**kwargs):
        return False

    service.delete = absent
    monkeypatch.setattr(library, "ResearchLibraryService", lambda *a, **k: service)
    with pytest.raises(HTTPException) as error:
        await plugins_module.delete_research_investigation(str(uuid4()), current_user=_user())
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_refresh_creates_a_new_revision_with_expected_revision(fake_service):
    payload = plugins_module.ResearchInvestigationRevisionRequest(
        expected_revision=1, response=_response(),
    )
    result = await plugins_module.add_research_investigation_revision(
        str(uuid4()), payload, current_user=_user(),
    )
    assert result["investigation"]["current_revision"] == 2
    kind, kwargs = fake_service.calls[-1]
    assert kind == "refresh" and kwargs["expected_revision"] == 1
