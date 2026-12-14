"""Mounted tool-router dispatch and real registry projection regression."""
from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.tools import tools as routes
from ai_karen_engine.auth import rbac_middleware as rbac
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.tooling import tool_service as tooling


class FixtureTool(tooling.BaseTool):
    def __init__(self, name, category=tooling.ToolCategory.CORE):
        super().__init__()
        self.name = name
        self.category = category

    def _create_metadata(self):
        return tooling.ToolMetadata(
            name=self.name,
            description="Registered fixture",
            category=self.category,
            parameters=[tooling.ToolParameter("value", str, "A value")],
        )

    async def _execute(self, parameters, context=None):
        raise AssertionError("Catalog reads must never execute a tool")


@pytest.fixture
def setup_router(monkeypatch):
    monkeypatch.setattr(tooling.ToolService, "_bootstrap_builtin_tools", lambda self: None)
    service = tooling.ToolService()
    for name in ("categories", "metrics", "health", "ordinary"):
        assert service.register_tool(FixtureTool(name))
    assert service.register_tool(FixtureTool("weather", tooling.ToolCategory.WEATHER))
    principal = {"role": "user"}
    calls = {"service": 0}

    async def user():
        role = principal["role"]
        if role is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return UserData(user_id="fixture-actor", tenant_id="fixture-tenant", roles=[role])

    async def get_service():
        calls["service"] += 1
        return service

    app = FastAPI()
    app.include_router(routes.router, prefix="/api/tools")
    app.dependency_overrides[routes.get_tool_service] = get_service
    app.dependency_overrides[rbac.resolve_current_user] = user
    return TestClient(app), principal, calls, service


def test_literal_categories_dispatch_and_real_registry_projection(setup_router):
    client, _, _, _ = setup_router
    response = client.get("/api/tools/categories")
    assert response.status_code == 200
    assert response.json() == {
        "categories": ["core", "weather"],
        "category_counts": {"core": 4, "weather": 1},
        "total_categories": 2,
    }
    catalog = client.get("/api/tools/")
    assert catalog.status_code == 200
    assert catalog.json()["total_count"] == 5
    detail = client.get("/api/tools/ordinary")
    assert detail.status_code == 200
    assert detail.json()["name"] == "ordinary"
    assert detail.json()["parameters"]["required"] == ["value"]
    assert client.get("/api/tools/missing").status_code == 404


@pytest.mark.parametrize("name", ["categories", "metrics", "health"])
def test_reserved_literal_names_retain_explicit_detail_lookup(setup_router, name):
    client, _, _, _ = setup_router
    response = client.get(f"/api/tools/{name}/info")
    assert response.status_code == 200
    assert response.json()["name"] == name


@pytest.mark.parametrize("role,status", [(None, 401), ("user", 403), ("admin", 403)])
def test_global_diagnostics_deny_before_service_resolution(setup_router, role, status):
    client, principal, calls, _ = setup_router
    principal["role"] = role
    for endpoint in ("metrics", "health"):
        assert client.get(f"/api/tools/{endpoint}").status_code == status
    assert calls["service"] == 0


def test_platform_diagnostics_are_truthful(setup_router):
    client, principal, calls, service = setup_router
    principal["role"] = "super_admin"
    metrics = client.get("/api/tools/metrics")
    assert metrics.status_code == 503
    assert metrics.json()["detail"] == "Complete tool metrics unavailable"
    assert calls["service"] == 0
    health = client.get("/api/tools/health")
    assert health.status_code == 200
    assert health.json()["components"]["registry"]["total_tools"] == 5
    assert health.json()["components"]["execution"]["total_executions"] == 0
    assert service.metrics["executions_total"] == 0


def test_health_failure_does_not_echo_internal_error(setup_router, monkeypatch):
    client, principal, _, service = setup_router
    principal["role"] = "super_admin"

    async def failed_health():
        return {"status": "unhealthy", "error": "private-diagnostic-sentinel"}

    monkeypatch.setattr(service, "health_check", failed_health)
    response = client.get("/api/tools/health")
    assert response.status_code == 503
    assert "private-diagnostic-sentinel" not in response.text


def test_direct_execution_does_not_forward_forged_context(setup_router, monkeypatch):
    from unittest.mock import AsyncMock

    client, _, _, service = setup_router

    async def principal():
        return UserData(user_id="real-actor", tenant_id="real-tenant", roles=["user"])

    client.app.dependency_overrides[routes.get_current_user] = principal
    execute = AsyncMock(return_value=tooling.ToolOutput(
        success=True, result={"ok": True}, execution_time=0, request_id="test",
    ))
    monkeypatch.setattr(service, "execute_tool", execute)
    response = client.post("/api/tools/ordinary/execute", json={
        "tool_name": "ordinary",
        "parameters": {},
        "user_context": {"user_id": "forged", "tenant_id": "forged",
                         "roles": ["super_admin"], "permissions": ["*"],
                         "session_id": "forged-session"},
    })
    assert response.status_code == 200
    request = execute.call_args.args[0]
    assert request.user_id == "real-actor"
    assert request.session_id is None
    assert request.user_context == {
        "user_id": "real-actor", "tenant_id": "real-tenant", "roles": ["user"],
    }
