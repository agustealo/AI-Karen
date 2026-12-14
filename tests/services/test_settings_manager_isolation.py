"""Regression tests for SettingsManager atomicity, tenant isolation, and ownership."""

from __future__ import annotations

import json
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
from ai_karen_engine.services import user_prefs
from ai_karen_engine.services.formatting import settings_manager as sm_mod
from ai_karen_engine.services.formatting.settings_manager import SettingsManager


def test_atomic_and_concurrent_settings_writes_remain_valid_json(tmp_path: Path) -> None:
    target = tmp_path / "runtime_settings.json"
    mgr = SettingsManager(settings_path=target)

    def worker(idx: int) -> None:
        mgr.set_tenant_setting(f"tenant-{idx}", "chat_response_mode", f"mode-{idx}", save=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(24)))

    raw = json.loads(target.read_text(encoding="utf-8"))
    for idx in range(24):
        assert raw["tenant_overrides"][f"tenant-{idx}"]["chat_response_mode"] == f"mode-{idx}"
        assert mgr.get_tenant_setting(f"tenant-{idx}", "chat_response_mode") == f"mode-{idx}"


def test_runtime_settings_path_seeds_without_mutating_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    template = tmp_path / "tracked_settings.json"
    template_payload = {"provider": "ollama", "model": "qwen2.5-coder:1.5b", "chat_response_mode": "streaming_first"}
    template.write_text(json.dumps(template_payload), encoding="utf-8")

    runtime_file = tmp_path / "var" / "runtime_settings.json"
    monkeypatch.setattr(sm_mod, "_DEFAULT_REPO_SETTINGS_PATH", template)
    monkeypatch.setenv("KAREN_RUNTIME_SETTINGS_PATH", str(runtime_file))

    mgr = SettingsManager()
    assert mgr.settings_path == runtime_file
    assert mgr.get_setting("model") == "qwen2.5-coder:1.5b"

    mgr.set_tenant_setting("tenant-a", "chat_response_mode", "non_streaming", save=True)
    # Template file must remain byte-for-byte untouched
    assert json.loads(template.read_text(encoding="utf-8")) == template_payload
    assert json.loads(runtime_file.read_text(encoding="utf-8"))["tenant_overrides"]["tenant-a"]["chat_response_mode"] == "non_streaming"


@pytest.mark.parametrize("bad_tenant", ["", "   ", "default", "DEFAULT", "tenant.a", "../etc", "a/b"])
def test_tenant_scoped_settings_reject_invalid_tenant_ids(tmp_path: Path, bad_tenant: str) -> None:
    mgr = SettingsManager(settings_path=tmp_path / "settings.json")
    with pytest.raises(ValueError):
        mgr.set_tenant_setting(bad_tenant, "model", "qwen2.5-coder:1.5b")


def test_tenant_override_does_not_leak_between_tenants_or_chat_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = SettingsManager(settings_path=tmp_path / "settings.json")
    mgr.set_setting("provider", "ollama", save=False)
    mgr.set_setting("model", "global-model", save=False)
    mgr.set_setting("model_providers.ollama.last_model", "global-model", save=False)
    mgr.set_tenant_setting("tenant-a", "provider", "ollama", save=False)
    mgr.set_tenant_setting("tenant-a", "model", "tenant-a-model", save=False)
    mgr.set_tenant_setting("tenant-a", "model_providers.ollama.last_model", "tenant-a-model", save=True)

    assert mgr.get_tenant_setting("tenant-a", "model") == "tenant-a-model"
    assert mgr.get_tenant_setting("tenant-b", "model") == "global-model"

    monkeypatch.setattr(sm_mod, "get_settings_manager", lambda: mgr)
    registry = SimpleNamespace(
        canonicalize_provider_id=lambda v: "ollama-local" if v == "ollama" else v,
        get_provider_endpoint=lambda v: SimpleNamespace(enabled=True),
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)

    req_a = ChatExecutionRequest(
        messages=[{"role": "user", "content": "hi"}],
        context=ChatExecutionContext(user_id="u1", tenant_id="tenant-a", session_id="s1"),
    )
    req_b = ChatExecutionRequest(
        messages=[{"role": "user", "content": "hi"}],
        context=ChatExecutionContext(user_id="u2", tenant_id="tenant-b", session_id="s2"),
    )
    ChatRuntime._apply_selected_model_settings(req_a)
    ChatRuntime._apply_selected_model_settings(req_b)
    assert req_a.preferred_model == "tenant-a-model"
    assert req_b.preferred_model == "global-model"


@pytest.mark.asyncio
async def test_production_global_infra_mutation_requires_super_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama",
                base_url="http://evil.invalid:11434/v1",
            ),
            current_user={"roles": ["admin"], "tenant_id": "tenant-a"},
        )
    assert exc.value.status_code == 403


def test_user_prefs_uses_live_canonical_settings_manager() -> None:
    canonical = sm_mod.get_settings_manager()
    assert user_prefs._get_settings_manager() is canonical
