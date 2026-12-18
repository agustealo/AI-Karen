from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.models import expression_catalog as routes
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.expression.catalog import ScopedExpression
from ai_karen_engine.core.expression.contracts import ExpressionDefinition
from ai_karen_engine.persistence.repositories.expression_definition_repository import (
    ExpressionDefinitionConflict,
)


@pytest.mark.asyncio
async def test_definition_http_contract(monkeypatch):
    tenant, actor = uuid4(), uuid4()
    user = UserData(user_id=str(actor), tenant_id=str(tenant), roles=["user"])
    row = ScopedExpression(ExpressionDefinition("editorial", 1, "Editorial", "Write"),
                           "personal", tenant, actor, False)
    service = SimpleNamespace(put=AsyncMock(return_value=row),
                              list_visible=AsyncMock(return_value=(row,)))
    monkeypatch.setattr(routes, "ExpressionCatalogService", lambda: service)
    app = FastAPI()
    app.include_router(routes.router, prefix="/settings/model")
    app.dependency_overrides[routes.get_current_user_with_session_witness] = lambda: user
    url = "/settings/model/expression/definitions"
    payload = {"expected_version": 0, "name": "Editorial", "purpose": "Write"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        read = await client.get(url)
        assert read.status_code == 200
        assert read.headers["cache-control"] == "private, no-store"
        assert read.json()["definitions"][0]["runtime_authorized"] is False
        assert read.json()["definitions"][0]["capability_registration"] == {
            "state": "definition_disabled", "missing_required": [], "missing_optional": [],
        }
        for extra in ({"tenant_id": str(uuid4())}, {"user_id": str(uuid4())},
                      {"expected_version": True}, {"expected_version": -1},
                      {"enabled": "false"}, {"provider": "untrusted"},
                      {"purpose": "x" * 1001}):
            response = await client.put(url + "/personal/editorial", json=payload | extra)
            assert response.status_code == 422
        assert service.put.await_count == 0
        assert (await client.put(url + "/system/editorial", json=payload)).status_code == 422
        receipt = await client.put(url + "/personal/editorial", json=payload)
        assert receipt.status_code == 200
        assert receipt.json()["version"] == 1
        assert receipt.json()["runtime_authorized"] is False
        context = service.put.await_args.kwargs["context"]
        assert context.authenticated_user is user
        assert (context.tenant_id, context.user_id) == (str(tenant), str(actor))
        service.put.side_effect = ExpressionDefinitionConflict()
        conflict = await client.put(url + "/personal/editorial", json=payload)
        assert conflict.status_code == 409
        assert conflict.headers["cache-control"] == "private, no-store"
        service.put.side_effect = PermissionError()
        assert (await client.put(url + "/workspace/editorial", json=payload)).status_code == 403
        service.put.side_effect = RuntimeError("private database details")
        failed = await client.put(url + "/personal/editorial", json=payload)
        assert failed.status_code == 503
        assert "private database details" not in failed.text


@pytest.mark.asyncio
async def test_role_preference_http_contract(monkeypatch):
    from ai_karen_engine.core.expression.catalog import system_expressions
    from ai_karen_engine.core.expression.catalog_service import ExpressionNotFound
    from ai_karen_engine.core.expression.preference_bindings import (
        ExpressionPreferenceConflict, project_preferences,
    )

    tenant, actor = uuid4(), uuid4()
    user = UserData(user_id=str(actor), tenant_id=str(tenant), roles=["user"])
    row = next(record for record in system_expressions() if record.definition.expression_id == "coding")
    projection = project_preferences(row, personal_container={}, workspace_container={},
                                     tenant_id=tenant, actor_id=actor)
    service = SimpleNamespace(get_preferences=AsyncMock(return_value=projection),
                              put_preference=AsyncMock(return_value=projection))
    monkeypatch.setattr(routes, "ExpressionCatalogService", lambda: service)
    app = FastAPI()
    app.include_router(routes.router, prefix="/settings/model")
    app.dependency_overrides[routes.get_current_user_with_session_witness] = lambda: user
    url = "/settings/model/expression/definitions/system/coding/preferences"
    payload = {"expected_revision": 0, "expected_definition_version": 1, "mode": "automatic"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(url)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["desired"]["mode"] == "disabled"
        assert response.json()["can_manage_personal"] is False
        assert response.json()["can_manage_workspace"] is False
        assert response.json()["runtime_authorized"] is False
        for change in ({"expected_revision": True}, {"expected_definition_version": 0},
                       {"tenant_id": str(uuid4())}, {"user_id": str(uuid4())},
                       {"provider": "ollama"}, {"mode": "custom"}, {"mode": "other"},
                       {"mode": "custom", "provider": "ollama", "model": "auto"}):
            assert (await client.put(url + "/personal", json=payload | change)).status_code == 422
        assert service.put_preference.await_count == 0
        assert (await client.put(url + "/personal", json=payload)).status_code == 200
        args = service.put_preference.await_args.kwargs
        assert (args["definition_scope"], args["preference_scope"], args["expression_id"]) == (
            "system", "personal", "coding",
        )
        assert args["context"].authenticated_user is user
        assert args["expected_definition_version"] == 1 and args["expected_revision"] == 0
        service.put_preference.side_effect = ExpressionPreferenceConflict()
        assert (await client.put(url + "/personal", json=payload)).status_code == 409
        service.put_preference.side_effect = PermissionError()
        assert (await client.put(url + "/workspace", json=payload)).status_code == 403
        service.get_preferences.side_effect = ExpressionNotFound()
        assert (await client.get(url)).status_code == 404
        service.get_preferences.side_effect = RuntimeError("private database details")
        failed = await client.get(url)
        assert failed.status_code == 503
        assert "private database details" not in failed.text


@pytest.mark.asyncio
async def test_catalog_reports_required_registration_gap_without_authorization(monkeypatch):
    from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
    from ai_karen_engine.core.expression.catalog import system_expressions

    tenant, actor = uuid4(), uuid4()
    user = UserData(user_id=str(actor), tenant_id=str(tenant), roles=["user"])
    monkeypatch.setattr(routes, "get_capability_registry", CapabilityRegistry)
    service = SimpleNamespace(list_visible=AsyncMock(return_value=system_expressions()))
    monkeypatch.setattr(routes, "ExpressionCatalogService", lambda: service)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_current_user_with_session_witness] = lambda: user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/expression/definitions")
        assert response.status_code == 200
        rows = {row["expression_id"]: row for row in response.json()["definitions"]}
        assert rows["research"]["capability_registration"] == {
            "state": "required_missing", "missing_required": ["chat.generate"],
            "missing_optional": ["text.summarize", "evidence.rerank"],
        }
        assert all(row["runtime_authorized"] is False for row in rows.values())
