"""Regression tests for GET /memory/control/my-facts principal scoping and RBAC."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.memory import control as control_routes


class _FakeControlService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def inspect_memory_state(
        self,
        *,
        tenant_id: str,
        user_id: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        self.calls.append({"tenant_id": tenant_id, "user_id": user_id, "limit": limit})
        return {
            "status": "ok",
            "tenant_id": tenant_id,
            "user_id": user_id,
            "limit": limit,
            "counts": {"profile_facts": 1, "open_contradictions": 1},
            "recent_events": [],
            "recent_assertions": [],
            "recent_profile_facts": [
                {
                    "fact_id": "fact-1",
                    "attribute": "preferred_name",
                    "value": "Aria Vance",
                    "text": "Aria Vance",
                    "status": "active",
                }
            ],
            "recent_episodes": [],
            "open_contradictions": [
                {
                    "id": "conflict-1",
                    "attribute": "residence_location",
                    "summary": "Portland vs Detroit",
                }
            ],
            "consent_scopes": [],
            "retention_policies": [],
            "projection_status": [],
        }


def _build_client(monkeypatch, *, scopes: set[str], principal: dict[str, Any]):
    fake_service = _FakeControlService()

    async def _fake_check_scope(_request, scope: str) -> bool:
        return scope in scopes

    async def _fake_get_current_user(_request) -> dict[str, Any]:
        return dict(principal)

    monkeypatch.setattr(control_routes, "check_scope", _fake_check_scope)
    monkeypatch.setattr(control_routes, "get_current_user", _fake_get_current_user)
    monkeypatch.setattr(control_routes, "_memory_control", lambda: fake_service)

    app = FastAPI()
    app.include_router(control_routes.router)
    return TestClient(app), fake_service


def test_my_facts_requires_memory_read_scope(monkeypatch) -> None:
    client, fake_service = _build_client(
        monkeypatch,
        scopes=set(),
        principal={"tenant_id": "tenant-a", "user_id": "user-a"},
    )
    resp = client.get("/memory/control/my-facts")
    assert resp.status_code == 403
    assert fake_service.calls == []


def test_my_facts_requires_tenant_and_user_context(monkeypatch) -> None:
    client, fake_service = _build_client(
        monkeypatch,
        scopes={"memory:read"},
        principal={"tenant_id": "tenant-a", "user_id": ""},
    )
    resp = client.get("/memory/control/my-facts")
    assert resp.status_code == 403
    assert fake_service.calls == []


def test_my_facts_forces_authenticated_principal_scope_and_clamps_limit(monkeypatch) -> None:
    client, fake_service = _build_client(
        monkeypatch,
        scopes={"memory:read"},
        principal={"tenant_id": "tenant-a", "user_id": "user-a"},
    )
    # Attempted cross-tenant / cross-user query params must be ignored.
    resp = client.get(
        "/memory/control/my-facts",
        params={"tenant_id": "tenant-evil", "user_id": "user-evil", "limit": 500},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["tenant_id"] == "tenant-a"
    assert body["user_id"] == "user-a"
    assert body["limit"] == 100
    assert body["recent_profile_facts"][0]["value"] == "Aria Vance"
    assert body["open_contradictions"][0]["attribute"] == "residence_location"
    # Narrow consumer DTO must not leak inspector-only fields.
    for admin_field in (
        "recent_events",
        "recent_assertions",
        "recent_episodes",
        "consent_scopes",
        "retention_policies",
        "projection_status",
        "feature_flags",
        "metrics",
    ):
        assert admin_field not in body
    assert fake_service.calls == [
        {"tenant_id": "tenant-a", "user_id": "user-a", "limit": 100}
    ]


def test_memory_control_router_is_mounted_under_api() -> None:
    from pathlib import Path

    routers_source = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "ai_karen_engine"
        / "server"
        / "routers.py"
    ).read_text(encoding="utf-8")
    assert (
        "from ai_karen_engine.api_routes.memory.control import router as memory_control_router"
        in routers_source
    )
    assert 'RouterSpec(memory_control_router, "/api", ("memory-control",))' in routers_source


def test_standard_user_role_has_owner_scoped_memory_permissions() -> None:
    from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

    rbac = get_rbac_manager()
    user_principal = {"user_id": "u1", "tenant_id": "t1", "roles": ["user"]}
    readonly_principal = {"user_id": "u2", "tenant_id": "t1", "roles": ["readonly"]}

    assert rbac.has_permission(user_principal, Permission.MEMORY_READ) is True
    assert rbac.has_permission(user_principal, Permission.MEMORY_WRITE) is True
    assert rbac.has_permission(readonly_principal, Permission.MEMORY_READ) is False
    assert rbac.has_permission(readonly_principal, Permission.MEMORY_WRITE) is False


def test_tenant_local_admin_cannot_cross_tenant_or_inspect_globally(monkeypatch) -> None:
    client, _ = _build_client(
        monkeypatch,
        scopes={"admin:read", "admin:write"},
        principal={"tenant_id": "tenant-a", "user_id": "admin-a", "roles": ["admin"]},
    )
    assert client.get("/memory/control/inspector").status_code == 403
    assert client.get("/memory/control/inspector", params={"tenant_id": "tenant-b"}).status_code == 403
    assert client.get("/memory/control/consent", params={"tenant_id": "tenant-b"}).status_code == 403
    assert (
        client.post(
            "/memory/control/shadow-mode",
            json={"enabled": True, "tenant_id": None},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/memory/control/export/promoted",
            json={"tenant_id": "tenant-b", "limit": 10},
        ).status_code
        == 403
    )



