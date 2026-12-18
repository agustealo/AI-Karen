"""Focused HTTP regressions for the existing model settings owner."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.models import settings as routes
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.database import tenant_manager
from ai_karen_engine.services.workspace_model_preferences import (
    extract_workspace_model_settings,
    patch_workspace_model_settings,
    workspace_model_preference,
)


@pytest.mark.asyncio
async def test_workspace_revision_inherit_and_split_operations(monkeypatch):
    tenant_id, user_id = str(uuid4()), str(uuid4())
    admin = UserData(user_id=user_id, tenant_id=tenant_id, roles=["admin"])
    state = {"unrelated": {"value": 1}}
    writes = []

    async def load(tid):
        assert tid == tenant_id
        return extract_workspace_model_settings(state)

    async def save(tid, updates, *, expected_revision, context):
        assert tid == tenant_id and context.require_authenticated_user() is admin
        updated = patch_workspace_model_settings(state, updates, expected_revision=expected_revision)
        writes.append(expected_revision)
        state.clear()
        state.update(updated)
        return extract_workspace_model_settings(state)

    async def project(tenant_model_settings=None):
        return {
            "providers": [], "selected_provider": "local", "selected_model": "app-model",
            "active_provider": "local", "active_model": "app-model", "fallback_hierarchy": [],
            "workspace_preference": workspace_model_preference(tenant_model_settings or {}),
        }

    async def authorize_shared(user):
        assert user is admin
        return tenant_id

    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", load)
    monkeypatch.setattr(tenant_manager, "save_tenant_workspace_model_settings", save)
    monkeypatch.setattr(routes, "get_settings_manager", lambda: SimpleNamespace())
    monkeypatch.setattr(routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(enabled=True) if name == "local" else None,
    ))
    monkeypatch.setattr(routes, "build_model_settings_payload", project)
    monkeypatch.setattr(routes, "_require_shared_provider_mutation", authorize_shared)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[routes.get_current_user] = lambda: admin
    app.dependency_overrides[routes.get_current_user_with_session_witness] = lambda: admin
    endpoint = "/api/settings/model"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get(endpoint)
        assert before.status_code == 200
        assert before.json()["workspace_preference"]["mode"] == "inherit"
        assert before.headers["cache-control"] == "private, no-store"
        invalid = [
            {"provider": "local", "model": "m"},
            {"model": "m", "expected_workspace_revision": 0},
            {"provider": "local", "model": "auto", "expected_workspace_revision": 0},
            {"workspace_mode": "inherit", "provider": "local", "expected_workspace_revision": 0},
            {"provider": "unknown", "model": "m", "expected_workspace_revision": 0},
            {"provider": "local", "model": "m", "base_url": "http://local", "expected_workspace_revision": 0},
            {"provider": "local", "model": "m", "expected_workspace_revision": True},
            {"workspace_mode": "inherit", "expected_workspace_revision": 0, "tenant_id": "forged"},
        ]
        for body in invalid:
            assert (await client.put(endpoint, json=body)).status_code == 422
        assert writes == []
        custom = {"provider": "local", "model": "m", "expected_workspace_revision": 0}
        saved = await client.put(endpoint, json=custom)
        assert saved.status_code == 200
        assert saved.json()["workspace_preference"] == {
            "role": "conversation", "revision": 1, "mode": "custom",
            "model_selection": {"provider": "local", "model": "m"}, "runtime_authorized": False,
        }
        assert (await client.put(endpoint, json=custom)).status_code == 409
        cleared = await client.put(endpoint, json={"workspace_mode": "inherit", "expected_workspace_revision": 1})
        assert cleared.status_code == 200
        assert cleared.json()["workspace_preference"] == {
            "role": "conversation", "revision": 2, "mode": "inherit",
            "model_selection": {"provider": None, "model": None}, "runtime_authorized": False,
        }
        assert (await client.get(endpoint)).json()["workspace_preference"] == cleared.json()["workspace_preference"]
        assert (await client.put(endpoint, json=custom)).status_code == 409
    assert writes == [0, 1]
    assert state["unrelated"] == {"value": 1}
