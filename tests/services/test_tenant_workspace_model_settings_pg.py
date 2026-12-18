"""Adversarial regression tests for PostgreSQL-backed tenant workspace model settings."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.core.security.auth_config import AuthConfig

from ai_karen_engine.api_routes.models import settings as settings_routes
from ai_karen_engine.core.model_runtime import provider_registry_service
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.database import tenant_manager as tm_mod
from ai_karen_engine.services import user_prefs
from ai_karen_engine.services.workspace_model_preferences import sanitize_workspace_model_updates
from ai_karen_engine.services.formatting import settings_manager as sm_mod
from ai_karen_engine.services.formatting.settings_manager import SettingsManager


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"api_key": "sk-secret"},
        {"secret_token": "abc"},
        {"password": "pw"},
        {"provider_models": {"api_key": "sk-123"}},
        {"arbitrary_unapproved": "value"},
    ],
)
def test_workspace_model_settings_rejects_secrets_and_unknown_fields(bad_payload: dict) -> None:
    with pytest.raises(ValueError):
        sanitize_workspace_model_updates(bad_payload)


@pytest.mark.parametrize("bad_id", ["", "   ", "default", "not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_workspace_model_settings_rejects_invalid_tenant_uuids(bad_id: str) -> None:
    with pytest.raises(ValueError):
        tm_mod._parse_canonical_tenant_uuid(bad_id)


@pytest.mark.asyncio
async def test_multi_tenant_blocks_local_admin_global_infra_mutation_even_in_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AuthConfig, "_environment", "development")

    async def multi_tenants() -> int:
        return 2

    monkeypatch.setattr(tm_mod, "count_active_tenants", multi_tenants)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama",
                base_url="http://attacker.invalid:11434/v1",
            ),
            current_user={"roles": ["admin"], "tenant_id": str(uuid.uuid4())},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_production_blocks_tenantless_admin_shared_infrastructure_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AuthConfig, "_environment", "production")
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama",
                base_url="http://attacker.invalid:11434/v1",
            ),
            current_user={"roles": ["admin"]},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_multi_tenant_check_fails_closed_on_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AuthConfig, "_environment", "development")

    async def broken_count() -> int:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(tm_mod, "count_active_tenants", broken_count)
    assert await settings_routes._is_multi_tenant_deployment() is True


@pytest.mark.asyncio
async def test_db_write_failure_returns_503_never_false_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_save(tenant_id, updates, *, expected_revision, context):
        assert expected_revision == 0
        raise RuntimeError("postgres down")

    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", broken_save)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(chat_response_mode="non_streaming", expected_workspace_revision=0),
            current_user={"roles": ["admin"], "tenant_id": str(uuid.uuid4())},
        )
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_inactive_or_missing_tenant_returns_404_never_creates_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def missing_save(tenant_id, updates, *, expected_revision, context):
        assert expected_revision == 0
        raise LookupError("Active tenant not found")

    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", missing_save)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(chat_response_mode="non_streaming", expected_workspace_revision=0),
            current_user={"roles": ["admin"], "tenant_id": str(uuid.uuid4())},
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_chat_runtime_isolates_tenant_pg_model_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    pg_store = {
        tenant_a: {
            "provider": "ollama",
            "model": "tenant-a-model",
            "provider_models": {"ollama": "tenant-a-model"},
        },
        tenant_b: {},
    }

    async def fake_load(tid):
        return pg_store.get(str(tid), {})

    monkeypatch.setattr(tm_mod, "load_tenant_workspace_model_settings", fake_load)
    monkeypatch.setattr(
        sm_mod,
        "get_settings_manager",
        lambda: SimpleNamespace(
            get_setting=lambda k, default=None: {
                "provider": "ollama",
                "model": "global-model",
                "model_providers.ollama.last_model": "global-model",
            }.get(k, default)
        ),
    )
    registry = SimpleNamespace(
        canonicalize_provider_id=lambda v: "ollama-local" if v == "ollama" else v,
        get_provider_endpoint=lambda v: SimpleNamespace(enabled=True),
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)

    runtime = ChatRuntime.__new__(ChatRuntime)
    req_a = ChatExecutionRequest(
        messages=[{"role": "user", "content": "hi"}],
        context=ChatExecutionContext(user_id="u1", tenant_id=tenant_a, session_id="s1"),
    )
    req_b = ChatExecutionRequest(
        messages=[{"role": "user", "content": "hi"}],
        context=ChatExecutionContext(user_id="u2", tenant_id=tenant_b, session_id="s2"),
    )
    await runtime._apply_tenant_and_application_model_settings(req_a)
    await runtime._apply_tenant_and_application_model_settings(req_b)
    assert req_a.preferred_model == "tenant-a-model"
    assert req_a.metadata["model_selection_source"] == "tenant_settings"
    assert req_b.preferred_model == "global-model"
    assert req_b.metadata["model_selection_source"] == "application_settings"


def test_atomic_settings_manager_and_live_user_prefs_singleton(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    template = tmp_path / "tracked.json"
    template.write_text(json.dumps({"provider": "ollama", "model": "qwen2.5-coder:1.5b"}), encoding="utf-8")
    runtime_path = tmp_path / "runtime" / "settings.json"
    monkeypatch.setattr(sm_mod, "_DEFAULT_REPO_SETTINGS_PATH", template)
    monkeypatch.setenv("KAREN_RUNTIME_SETTINGS_PATH", str(runtime_path))

    mgr = SettingsManager()
    assert mgr.settings_path == runtime_path

    def worker(i: int) -> None:
        mgr.set_setting(f"flags.k{i}", i, save=True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(18)))

    parsed = json.loads(runtime_path.read_text(encoding="utf-8"))
    for i in range(18):
        assert parsed["flags"][f"k{i}"] == i
    assert json.loads(template.read_text(encoding="utf-8")) == {
        "provider": "ollama",
        "model": "qwen2.5-coder:1.5b",
    }
    assert user_prefs._get_settings_manager() is sm_mod.get_settings_manager()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "super_admin"])
@pytest.mark.parametrize("tenant_id", [None, "", "default", "legacy-tenant", "00000000-0000-0000-0000-000000000000"])
async def test_invalid_model_settings_scope_cannot_read_or_mutate_any_store(
    monkeypatch: pytest.MonkeyPatch, role, tenant_id,
):
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid scope reached a settings or provider store")

    monkeypatch.setattr(settings_routes, "get_settings_manager", forbidden)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", forbidden)
    monkeypatch.setattr(tm_mod, "load_tenant_workspace_model_settings", forbidden)
    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", forbidden)
    actor = {"roles": [role]}
    if tenant_id is not None:
        actor["tenant_id"] = tenant_id
    with pytest.raises(HTTPException) as read:
        await settings_routes.get_model_settings(current_user=actor)
    assert read.value.status_code == 403
    for payload in (
        settings_routes.ModelSettingsUpdateRequest(provider="ollama", model="example:latest"),
        settings_routes.ModelSettingsUpdateRequest(chat_response_mode="auto"),
        settings_routes.ModelSettingsUpdateRequest(provider="ollama", base_url="http://ollama:11434"),
    ):
        with pytest.raises(HTTPException) as write:
            await settings_routes.update_model_settings(payload, current_user=actor)
        assert write.value.status_code == 403


@pytest.mark.asyncio
async def test_session_resolved_non_uuid_tenant_cannot_write_global_default(monkeypatch):
    from ai_karen_engine.auth import session
    from starlette.requests import Request

    async def authenticated(_request):
        return {"user_id": "fixture-admin", "tenant_id": "legacy-tenant", "roles": ["admin"]}

    monkeypatch.setattr(session, "_authenticate_request", authenticated)
    actor = await session.get_current_user(Request({"type": "http", "headers": []}), None)
    assert actor.tenant_id == "legacy-tenant"
    monkeypatch.setattr(
        settings_routes, "get_settings_manager",
        lambda: pytest.fail("Session with malformed tenant scope reached global settings"),
    )
    with pytest.raises(HTTPException) as denied:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(provider="ollama", model="example:latest"),
            current_user=actor,
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_zero_active_tenants_never_authorizes_shared_infrastructure(monkeypatch):
    monkeypatch.setattr(AuthConfig, "_environment", "development")

    async def no_tenants():
        return 0

    monkeypatch.setattr(tm_mod, "count_active_tenants", no_tenants)
    assert await settings_routes._is_multi_tenant_deployment() is True
    with pytest.raises(HTTPException) as denied:
        await settings_routes._require_shared_provider_mutation(
            {"roles": ["admin"], "tenant_id": str(uuid.uuid4())},
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["production", "prod", "", "staging"])
async def test_non_development_shared_provider_gate_never_consults_tenant_count(monkeypatch, environment):
    from ai_karen_engine.auth.rbac_middleware import require_shared_provider_mutation

    monkeypatch.setattr(AuthConfig, "_environment", environment)

    async def forbidden():
        pytest.fail("Non-development mode must not consult single-tenant exception")

    monkeypatch.setattr(tm_mod, "count_active_tenants", forbidden)
    tenant_id = str(uuid.uuid4())
    with pytest.raises(HTTPException) as denied:
        await require_shared_provider_mutation({"roles": ["admin"], "tenant_id": tenant_id})
    assert denied.value.status_code == 403
    assert await require_shared_provider_mutation({"roles": ["super_admin"], "tenant_id": tenant_id}) == tenant_id


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["development", "dev", "local"])
async def test_explicit_development_single_tenant_exception(monkeypatch, environment):
    from ai_karen_engine.auth.rbac_middleware import require_shared_provider_mutation

    monkeypatch.setattr(AuthConfig, "_environment", environment)

    async def single():
        return 1

    monkeypatch.setattr(tm_mod, "count_active_tenants", single)
    tenant_id = str(uuid.uuid4())
    assert await require_shared_provider_mutation({"roles": ["admin"], "tenant_id": tenant_id}) == tenant_id


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [None, ({},)])
async def test_tenant_settings_read_distinguishes_missing_from_active_empty(monkeypatch, row):
    from contextlib import asynccontextmanager
    from ai_karen_engine.persistence.postgres import transactions

    tenant_id = uuid.uuid4()

    async def execute(statement, params):
        assert "is_active = true" in str(statement)
        assert params == {"tenant_id": tenant_id}
        return SimpleNamespace(first=lambda: row)

    @asynccontextmanager
    async def transaction_scope(*, tenant_id):
        assert tenant_id == str(expected_tenant_id)
        yield SimpleNamespace(execute=execute)

    expected_tenant_id = tenant_id
    monkeypatch.setattr(transactions, "async_transaction_scope", transaction_scope)
    if row is None:
        with pytest.raises(tm_mod.ActiveTenantNotFound):
            await tm_mod.load_tenant_workspace_model_settings(tenant_id)
    else:
        assert await tm_mod.load_tenant_workspace_model_settings(tenant_id) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [(tm_mod.ActiveTenantNotFound, 404), (RuntimeError, 503)])
async def test_missing_or_unavailable_tenant_blocks_settings_read_and_shared_write(
    monkeypatch, failure, expected,
):
    monkeypatch.setattr(AuthConfig, "_environment", "production")
    actor = {"roles": ["super_admin"], "tenant_id": str(uuid.uuid4())}

    async def reject(tenant_id):
        assert tenant_id == actor["tenant_id"]
        raise failure("private fixture details")

    def forbidden(*args, **kwargs):
        pytest.fail("Missing or unavailable tenant reached shared persistence or projection")

    monkeypatch.setattr(tm_mod, "load_tenant_workspace_model_settings", reject)
    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", forbidden)
    monkeypatch.setattr(settings_routes, "get_settings_manager", forbidden)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", forbidden)
    from ai_karen_engine.core.security.secrets import secrets as secret_module

    monkeypatch.setattr(secret_module, "get_secret_manager", forbidden)
    monkeypatch.setattr(settings_routes, "build_model_settings_payload", forbidden)

    with pytest.raises(HTTPException) as read:
        await settings_routes.get_model_settings(current_user=actor)
    assert read.value.status_code == expected
    assert "private fixture details" not in read.value.detail

    for payload in (
        settings_routes.ModelSettingsUpdateRequest(
            provider="ollama", base_url="http://ollama:11434",
        ),
        settings_routes.ModelSettingsUpdateRequest(provider="openai", api_key="fixture-key"),
        settings_routes.ModelSettingsUpdateRequest(provider="openai", clear_api_key=True),
    ):
        with pytest.raises(HTTPException) as write:
            await settings_routes.update_model_settings(payload, current_user=actor)
        assert write.value.status_code == expected
        assert "private fixture details" not in write.value.detail


def test_isolated_runtime_settings_commit_preserves_template_and_rejects_failed_write(tmp_path, monkeypatch):
    template = tmp_path / "tracked.json"
    template.write_text('{"model":"old","flags":{"existing":true}}', encoding="utf-8")
    runtime = tmp_path / "runtime" / "settings.json"
    monkeypatch.setattr(sm_mod, "_DEFAULT_REPO_SETTINGS_PATH", template)
    monkeypatch.setenv("KAREN_RUNTIME_SETTINGS_PATH", str(runtime))
    manager = SettingsManager()
    assert manager.apply_settings({"flags.new": True})
    committed = runtime.read_bytes()

    def fail(*args):
        raise OSError("fixture failure")

    monkeypatch.setattr(sm_mod.os, "replace", fail)
    assert not manager.apply_settings({"model":"rejected"})
    assert manager.get_setting("model") == "old"
    assert runtime.read_bytes() == committed
    assert json.loads(template.read_text()) == {"model":"old","flags":{"existing":True}}
