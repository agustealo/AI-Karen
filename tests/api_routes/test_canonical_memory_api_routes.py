"""Regression tests for D2: canonical MemoryRuntimeManager HTTP ingress recovery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.memory import memory as memory_routes


@dataclass
class _StubRuntime:
    available: bool
    service: Any
    reason: str = "ok"


class _FakeCanonicalMemoryManager:
    """Implements ONLY the canonical MemoryRuntimeManager surface (no .query/.commit)."""

    def __init__(self) -> None:
        self.records: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.counter = 0
        self.degraded = False

    async def operational_readiness(self) -> dict[str, Any]:
        return {
            "ready": not self.degraded,
            "scope": "memory_infrastructure_only",
            "checks": {
                "components": True,
                "ledger_schema": True,
                "stm_connection": not self.degraded,
            },
            "reason": "memory_stm_connection_unavailable" if self.degraded else None,
        }

    async def commit_explicit_memory(
        self,
        *,
        tenant_id: str,
        user_id: str,
        text: str,
        tags=None,
        importance: int = 5,
        decay: str = "short",
        **kwargs: Any,
    ) -> dict[str, Any]:
        # Deduplicate identical active text in same tenant/user scope
        for (tid, uid, mid), rec in self.records.items():
            if tid == tenant_id and uid == user_id and rec["active"] and rec["text"] == text:
                return {
                    "id": mid,
                    "success": True,
                    "persisted": True,
                    "deduplicated": True,
                    "message": "Memory already persisted (deduplicated)",
                }
        self.counter += 1
        mid = f"00000000-0000-0000-0000-{self.counter:012d}"
        self.records[(tenant_id, user_id, mid)] = {
            "id": mid,
            "text": text,
            "tags": list(tags or []),
            "importance": importance,
            "decay": decay,
            "active": True,
        }
        return {
            "id": mid,
            "success": True,
            "persisted": True,
            "deduplicated": False,
            "message": "Memory committed successfully",
        }

    async def recall_context(
        self,
        *,
        user_id: str,
        tenant_id: str,
        query: str,
        top_k: int = 10,
        **kwargs: Any,
    ) -> dict[str, Any]:
        terms = [t.lower() for t in query.split() if t.strip()]
        hits = []
        for (tid, uid, mid), rec in self.records.items():
            if tid != tenant_id or uid != user_id or not rec["active"]:
                continue
            if any(term in rec["text"].lower() for term in terms):
                hits.append(
                    {
                        "id": mid,
                        "content": rec["text"],
                        "similarity_score": 0.9,
                        "memory_type": "semantic",
                        "timestamp": 1700000000.0,
                        "metadata": {
                            "tags": rec["tags"],
                            "importance": rec["importance"],
                            "custom": {"decay_tier": rec["decay"]},
                        },
                    }
                )
        return {
            "results": hits[:top_k],
            "status": "degraded" if self.degraded else "success",
            "count": len(hits[:top_k]),
            "source": "neuro_recall",
            "degraded": self.degraded,
            "degradation_reason": "retriever_timeout" if self.degraded else None,
        }

    async def update_memory(
        self,
        memory_id: str,
        *,
        tenant_id: str,
        user_id: str,
        text: str | None = None,
        tags=None,
        importance: int | None = None,
        decay: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        key = (tenant_id, user_id, memory_id)
        rec = self.records.get(key)
        if not rec or not rec["active"]:
            return {"success": False, "found": False, "memory_id": memory_id}
        rec["active"] = False
        created = await self.commit_explicit_memory(
            tenant_id=tenant_id,
            user_id=user_id,
            text=text if text is not None else rec["text"],
            tags=tags if tags is not None else rec["tags"],
            importance=importance if importance is not None else rec["importance"],
            decay=decay if decay is not None else rec["decay"],
        )
        return {
            "success": True,
            "found": True,
            "memory_id": created["id"],
            "superseded_memory_id": memory_id,
            "message": f"Memory {memory_id} updated successfully",
        }

    async def delete_memory(
        self,
        memory_id: str,
        *,
        tenant_id: str,
        user_id: str,
        hard_delete: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        key = (tenant_id, user_id, memory_id)
        rec = self.records.get(key)
        if not rec or not rec["active"]:
            return {"success": False, "found": False, "memory_id": memory_id}
        if hard_delete:
            del self.records[key]
        else:
            rec["active"] = False
        return {"success": True, "found": True, "tombstoned": not hard_delete, "memory_id": memory_id}


def _make_client(monkeypatch, manager: _FakeCanonicalMemoryManager, principal: dict[str, str]):
    app = FastAPI()

    @app.middleware("http")
    async def inject_user(request: Request, call_next):
        request.state.user = principal
        return await call_next(request)

    app.include_router(memory_routes.router)

    async def _allow(*_args, **_kwargs):
        return True

    async def _resolve():
        return _StubRuntime(available=True, service=manager)

    monkeypatch.setattr(memory_routes, "check_rbac_scope", _allow)
    monkeypatch.setattr(memory_routes, "resolve_memory_runtime", _resolve)
    monkeypatch.setattr(memory_routes, "_memory_write_is_shadowed", lambda *_a, **_kw: False)
    return TestClient(app)


def test_canonical_memory_crud_lifecycle_and_tenant_isolation(monkeypatch):
    manager = _FakeCanonicalMemoryManager()
    tenant_a = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    user_a = "189b2e9f-0eaf-463c-8acc-913cac38fe0a"
    tenant_b = "b7e5147c-5c86-4990-ad89-423ddaa98470"
    user_b = "a0da417f-5eae-4c73-b3e8-546df7665c12"

    client_a = _make_client(monkeypatch, manager, {"user_id": user_a, "tenant_id": tenant_a})
    client_b = _make_client(monkeypatch, manager, {"user_id": user_b, "tenant_id": tenant_b})

    # 1. Commit + duplicate handling
    c1 = client_a.post(
        "/memory/commit",
        json={
            "user_id": user_a,
            "org_id": tenant_a,
            "text": "Staging cluster region is us-central-test-99.",
            "tags": ["staging"],
            "importance": 8,
            "decay": "long",
        },
    )
    assert c1.status_code == 200
    mid = c1.json()["id"]
    assert mid

    c_dup = client_a.post(
        "/memory/commit",
        json={
            "user_id": user_a,
            "org_id": tenant_a,
            "text": "Staging cluster region is us-central-test-99.",
            "tags": ["staging"],
            "importance": 8,
            "decay": "long",
        },
    )
    assert c_dup.status_code == 200
    assert c_dup.json()["id"] == mid

    # 2. Authorized search succeeds with provenance
    s_a = client_a.post(
        "/memory/search",
        json={"user_id": user_a, "org_id": tenant_a, "query": "staging cluster", "top_k": 5},
    )
    assert s_a.status_code == 200
    body_a = s_a.json()
    assert body_a["total_found"] == 1
    assert body_a["hits"][0]["id"] == mid
    assert body_a["hits"][0]["meta"]["source"] == "neuro_recall"

    # 3. Cross-tenant search returns 0 hits and spoofing tenant/user returns 403
    s_b = client_b.post(
        "/memory/search",
        json={"user_id": user_b, "org_id": tenant_b, "query": "staging cluster", "top_k": 5},
    )
    assert s_b.status_code == 200
    assert s_b.json()["total_found"] == 0

    spoof_org = client_b.post(
        "/memory/search",
        json={"user_id": user_b, "org_id": tenant_a, "query": "staging cluster", "top_k": 5},
    )
    assert spoof_org.status_code == 403

    # 4. Cross-tenant PUT / DELETE returns 404 (not found in Tenant B scope)
    assert client_b.put(f"/memory/{mid}", json={"text": "tampered"}).status_code == 404
    assert client_b.delete(f"/memory/{mid}").status_code == 404

    # 5. Owner update supersedes old value (old value must not reappear)
    upd = client_a.put(
        f"/memory/{mid}",
        json={"text": "Staging cluster region is us-east-test-42.", "importance": 9, "decay": "long"},
    )
    assert upd.status_code == 200
    assert upd.json()["success"] is True

    s_after_upd = client_a.post(
        "/memory/search",
        json={"user_id": user_a, "org_id": tenant_a, "query": "staging cluster", "top_k": 5},
    )
    assert s_after_upd.status_code == 200
    texts = [h["text"] for h in s_after_upd.json()["hits"]]
    assert any("us-east-test-42" in t for t in texts)
    assert not any("us-central-test-99" in t for t in texts)
    new_mid = s_after_upd.json()["hits"][0]["id"]

    # 6. Owner hard delete removes memory permanently
    dele = client_a.delete(f"/memory/{new_mid}?hard_delete=true")
    assert dele.status_code == 200
    assert dele.json()["success"] is True

    s_after_del = client_a.post(
        "/memory/search",
        json={"user_id": user_a, "org_id": tenant_a, "query": "staging cluster", "top_k": 5},
    )
    assert s_after_del.status_code == 200
    assert s_after_del.json()["total_found"] == 0


def test_memory_health_reflects_live_operational_readiness(monkeypatch):
    manager = _FakeCanonicalMemoryManager()
    client = _make_client(
        monkeypatch,
        manager,
        {"user_id": "189b2e9f-0eaf-463c-8acc-913cac38fe0a", "tenant_id": "57cb36a9-28c0-4531-bc86-c4b5540cfe56"},
    )
    ok = client.get("/memory/health")
    assert ok.status_code == 200
    assert ok.json()["status"] == "healthy"
    assert ok.json()["dependencies"]["memory_service"] is True

    manager.degraded = True
    deg = client.get("/memory/health")
    assert deg.status_code == 200
    assert deg.json()["status"] == "degraded"
    assert deg.json()["dependencies"]["memory_service"] is False


def test_unauthenticated_and_same_tenant_other_user_isolation(monkeypatch):
    manager = _FakeCanonicalMemoryManager()
    tenant_a = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    user_a1 = "189b2e9f-0eaf-463c-8acc-913cac38fe0a"
    user_a2 = "22222222-2222-4222-8222-222222222222"

    # Unauthenticated app (no request.state.user) must fail closed with 401
    unauth_app = FastAPI()
    unauth_app.include_router(memory_routes.router)
    monkeypatch.setattr(memory_routes, "resolve_memory_runtime", lambda: _StubRuntime(True, manager))
    unauth_client = TestClient(unauth_app)
    assert unauth_client.post(
        "/memory/search",
        json={"user_id": user_a1, "org_id": tenant_a, "query": "secret", "top_k": 3},
    ).status_code == 401
    assert unauth_client.post(
        "/memory/commit",
        json={"user_id": user_a1, "org_id": tenant_a, "text": "hello", "tags": [], "importance": 5, "decay": "short"},
    ).status_code == 401
    assert unauth_client.get("/memory/observability/summary").status_code == 401

    # Same-tenant, different-user isolation
    client_a1 = _make_client(monkeypatch, manager, {"user_id": user_a1, "tenant_id": tenant_a, "roles": ["user"]})
    client_a2 = _make_client(monkeypatch, manager, {"user_id": user_a2, "tenant_id": tenant_a, "roles": ["user"]})

    c = client_a1.post(
        "/memory/commit",
        json={"user_id": user_a1, "org_id": tenant_a, "text": "Private deployment token note for A1", "tags": [], "importance": 6, "decay": "long"},
    )
    assert c.status_code == 200
    mid = c.json()["id"]

    # User A2 in same Tenant A sees 0 hits and cannot update/delete A1's memory
    s_a2 = client_a2.post(
        "/memory/search",
        json={"user_id": user_a2, "org_id": tenant_a, "query": "deployment", "top_k": 5},
    )
    assert s_a2.status_code == 200
    assert s_a2.json()["total_found"] == 0
    assert client_a2.put(f"/memory/{mid}", json={"text": "hijacked"}).status_code == 404
    assert client_a2.delete(f"/memory/{mid}").status_code == 404
    # User A2 spoofing user_a1 in body gets 403
    assert client_a2.post(
        "/memory/search",
        json={"user_id": user_a1, "org_id": tenant_a, "query": "deployment", "top_k": 5},
    ).status_code == 403


def test_shadow_mode_reports_non_success_and_rbac_fails_closed(monkeypatch):
    manager = _FakeCanonicalMemoryManager()
    tenant_a = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    user_a = "189b2e9f-0eaf-463c-8acc-913cac38fe0a"

    # Shadow mode must report success=False on commit and update
    client = _make_client(monkeypatch, manager, {"user_id": user_a, "tenant_id": tenant_a, "roles": ["user"]})
    monkeypatch.setattr(memory_routes, "_memory_write_is_shadowed", lambda *_a, **_kw: True)
    c_shadow = client.post(
        "/memory/commit",
        json={"user_id": user_a, "org_id": tenant_a, "text": "Shadow test note", "tags": [], "importance": 5, "decay": "short"},
    )
    assert c_shadow.status_code == 200
    assert c_shadow.json()["success"] is False
    assert c_shadow.json()["id"] == ""

    u_shadow = client.put("/memory/00000000-0000-0000-0000-000000000001", json={"text": "Shadow update"})
    assert u_shadow.status_code == 200
    assert u_shadow.json()["success"] is False
    assert client.get("/memory/observability/summary").status_code == 200


def test_rbac_middleware_failure_and_non_admin_observability_fail_closed():
    tenant_a = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    user_a = "189b2e9f-0eaf-463c-8acc-913cac38fe0a"

    # RBAC middleware raising an exception must fail closed with 403 (never fall through to allow)
    class _BrokenRbac:
        async def validate_scopes(self, _req, _scopes):
            raise RuntimeError("rbac backend offline")

    app = FastAPI()
    app.state.rbac = _BrokenRbac()

    @app.middleware("http")
    async def inject_user(request: Request, call_next):
        request.state.user = {"user_id": user_a, "tenant_id": tenant_a, "roles": ["user"]}
        return await call_next(request)

    app.include_router(memory_routes.router)
    rbac_client = TestClient(app)
    res = rbac_client.post(
        "/memory/search",
        json={"user_id": user_a, "org_id": tenant_a, "query": "test", "top_k": 3},
    )
    assert res.status_code == 403

    # Non-admin user without app.state.rbac must be rejected from admin observability
    non_admin_app = FastAPI()

    @non_admin_app.middleware("http")
    async def inject_non_admin(request: Request, call_next):
        request.state.user = {"user_id": user_a, "tenant_id": tenant_a, "roles": ["user"]}
        return await call_next(request)

    non_admin_app.include_router(memory_routes.router)
    non_admin_client = TestClient(non_admin_app)
    assert non_admin_client.get("/memory/admin/observability").status_code == 403
    assert non_admin_client.get("/memory/observability/summary").status_code == 200


@pytest.mark.asyncio
async def test_memory_runtime_manager_requires_explicit_authz_and_blocks_secrets():
    from ai_karen_engine.core.memory.memory_runtime_manager import MemoryRuntimeManager
    from ai_karen_engine.platform.memory.postgres.vault import (
        NeuroVaultAuthorizationError,
        PostgresNeuroVault,
    )

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeFormation:
        def _vault_factory(self, _tenant_id: str):
            return PostgresNeuroVault(session_factory=lambda: _DummySession())

    mgr = MemoryRuntimeManager(
        recall_service=object(),
        formation_service=_FakeFormation(),  # type: ignore[arg-type]
        control_service=object(),  # type: ignore[arg-type]
        stm=object(),
    )
    mgr.flags = type(
        "_Flags",
        (),
        {"is_enabled": lambda self, name, *_a: name == "memory_learning_enabled"},
    )()

    tenant = "57cb36a9-28c0-4531-bc86-c4b5540cfe56"
    user = "189b2e9f-0eaf-463c-8acc-913cac38fe0a"

    # Missing explicit policy_context must fail closed (never self-authorized)
    with pytest.raises(NeuroVaultAuthorizationError):
        await mgr.commit_explicit_memory(
            tenant_id=tenant,
            user_id=user,
            text="Benign architectural preference note.",
        )

    # Secrets and high-risk PII must be rejected even with write capability
    for secret_text in (
        "My database password is super-secret-value-123",
        "Use api key sk-1234567890abcdefghijklmnop for billing",
        "My SSN is 123-45-6789",
    ):
        with pytest.raises(PermissionError, match="explicit_memory_privacy_prohibited"):
            await mgr.commit_explicit_memory(
                tenant_id=tenant,
                user_id=user,
                text=secret_text,
                policy_context={"memory_write_authorized": True},
            )


@pytest.mark.asyncio
async def test_postgres_neuro_vault_replace_rolls_back_atomically_on_persist_failure():
    import uuid
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from ai_karen_engine.core.memory.protocols import VaultContext
    from ai_karen_engine.core.memory.types import MemoryEntry, MemoryMetadata, MemoryNamespace, MemoryType
    from ai_karen_engine.platform.memory.postgres.vault import (
        NeuroVaultAuthorizationError,
        PostgresNeuroVault,
    )

    tenant = str(uuid.uuid4())
    user = str(uuid.uuid4())
    old_id = str(uuid.uuid4())
    assertion_row = SimpleNamespace(
        assertion_id=uuid.UUID(old_id),
        event_id=None,
        content="Original active fact",
        valid_to=None,
    )
    committed = False
    rolled_back = False

    class _FakeSession:
        def add(self, _obj):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(
                scalar_one_or_none=lambda: assertion_row,
                scalars=lambda: SimpleNamespace(all=lambda: []),
            )

        async def commit(self):
            nonlocal committed
            committed = True

        async def rollback(self):
            nonlocal rolled_back
            rolled_back = True

    @asynccontextmanager
    async def _factory():
        yield _FakeSession()

    vault = PostgresNeuroVault(session_factory=_factory)

    async def _failing_persist(*_args, **_kwargs):
        raise NeuroVaultAuthorizationError("memory consent scope is revoked: memory.write")

    vault._persist_with_session = _failing_persist  # type: ignore[method-assign]

    replacement = MemoryEntry(
        id=str(uuid.uuid4()),
        parent_id=old_id,
        content="Updated fact",
        memory_type=MemoryType.SEMANTIC,
        namespace=MemoryNamespace.LONG_TERM,
        metadata=MemoryMetadata(tenant_id=tenant, user_id=user, source="chat_user"),
    )
    ctx = VaultContext(
        tenant_id=tenant,
        user_id=user,
        request_id="req-atomic-1",
        correlation_id="corr-atomic-1",
        actor_id=user,
        policy_context={"memory_write_authorized": True, "memory_delete_authorized": True},
    )

    with pytest.raises(NeuroVaultAuthorizationError, match="consent scope is revoked"):
        await vault.replace(old_id, replacement, reason="superseded_by_user_update", context=ctx)

    assert committed is False
    assert rolled_back is True
