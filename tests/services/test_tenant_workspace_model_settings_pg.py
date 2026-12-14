"""Adversarial regression tests for PostgreSQL-backed tenant workspace model settings."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.models import settings as settings_routes
from ai_karen_engine.core.model_runtime import provider_registry_service
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.database import tenant_manager as tm_mod
from ai_karen_engine.services import user_prefs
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
        tm_mod._sanitize_workspace_model_updates(bad_payload)


@pytest.mark.parametrize("bad_id", ["", "   ", "default", "not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_workspace_model_settings_rejects_invalid_tenant_uuids(bad_id: str) -> None:
    with pytest.raises(ValueError):
        tm_mod._parse_canonical_tenant_uuid(bad_id)


@pytest.mark.asyncio
async def test_multi_tenant_blocks_local_admin_global_infra_mutation_even_in_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")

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
    monkeypatch.setenv("ENVIRONMENT", "production")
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
    monkeypatch.setenv("ENVIRONMENT", "development")

    async def broken_count() -> int:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(tm_mod, "count_active_tenants", broken_count)
    assert await settings_routes._is_multi_tenant_deployment() is True


@pytest.mark.asyncio
async def test_db_write_failure_returns_503_never_false_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_save(tenant_id, updates):
        raise RuntimeError("postgres down")

    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", broken_save)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(chat_response_mode="non_streaming"),
            current_user={"roles": ["admin"], "tenant_id": str(uuid.uuid4())},
        )
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_inactive_or_missing_tenant_returns_404_never_creates_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def missing_save(tenant_id, updates):
        raise LookupError("Active tenant not found")

    monkeypatch.setattr(tm_mod, "save_tenant_workspace_model_settings", missing_save)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(chat_response_mode="non_streaming"),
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
