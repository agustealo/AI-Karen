from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.system import settings as settings_routes
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.account_model_preferences import (
    AccountPreferenceScopeError,
    patch_account_preferences,
)


class FakeAuthService:
    def __init__(
        self,
        *,
        user_id: str = "11111111-1111-1111-1111-111111111111",
        tenant_id: str = "tenant-a",
        preferences: Dict[str, Any] | None = None,
    ) -> None:
        self.account = SimpleNamespace(
            id=user_id,
            tenant_id=tenant_id,
            preferences=dict(preferences or {}),
        )
        self.preference_updates: list[Dict[str, Any]] = []

    async def get_user_by_id(self, user_id: str):
        if user_id != self.account.id:
            return None
        return self.account

    async def update_user_preferences(
        self,
        user_id: str,
        preferences: Dict[str, Any],
        *,
        merge: bool = True,
        expected_tenant_id: str | None = None,
        expected_model_selection_revision: int | None = None,
        account_preference_context=None,
    ):
        if expected_model_selection_revision is not None:
            assert account_preference_context.require_authenticated_user().user_id == user_id
            assert account_preference_context.require_authenticated_user().tenant_id == expected_tenant_id
        if expected_tenant_id is not None and expected_tenant_id != self.account.tenant_id:
            raise AccountPreferenceScopeError("Account scope changed")
        current = patch_account_preferences(
            self.account.preferences, preferences,
            expected_model_selection_revision=expected_model_selection_revision,
        )
        self.preference_updates.append(
            {
                "user_id": user_id,
                "preferences": preferences,
                "merge": merge,
            }
        )
        if expected_model_selection_revision is not None:
            self.preference_updates[-1].update(
                expected_tenant_id=expected_tenant_id,
                expected_model_selection_revision=expected_model_selection_revision,
            )
        self.account.preferences = current
        return self.account


def _principal(
    *,
    user_id: str = "11111111-1111-1111-1111-111111111111",
    tenant_id: str = "tenant-a",
) -> UserData:
    return UserData(
        user_id=user_id,
        tenant_id=tenant_id,
        email="consumer@example.com",
        roles=["user"],
    )


@pytest.mark.asyncio
async def test_behavior_preferences_are_loaded_from_durable_user_record(monkeypatch) -> None:
    service = FakeAuthService(
        preferences={
            "behavior": {
                "memoryDepth": "long",
                "personalityTone": "formal",
                "personalityVerbosity": "detailed",
                "activeListenMode": True,
            },
            "keep_me": {"value": 1},
        }
    )

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)

    result = await settings_routes.get_behavior_settings(_principal())

    assert result.memoryDepth == "long"
    assert result.personalityTone == "formal"
    assert result.personalityVerbosity == "detailed"
    assert result.activeListenMode is True


@pytest.mark.asyncio
async def test_behavior_update_targets_authenticated_user_and_preserves_other_sections(
    monkeypatch,
) -> None:
    service = FakeAuthService(
        preferences={
            "notifications": {
                "enabled": False,
                "alertOnNewInsights": False,
                "alertOnSummaryReady": True,
            }
        }
    )

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)

    payload = settings_routes.BehaviorSettings(
        memoryDepth="short",
        personalityTone="humorous",
        personalityVerbosity="concise",
        activeListenMode=True,
    )
    response = await settings_routes.update_behavior_settings(payload, _principal())

    assert response["status"] == "success"
    assert service.preference_updates == [
        {
            "user_id": "11111111-1111-1111-1111-111111111111",
            "preferences": {
                "behavior": {
                    "memoryDepth": "short",
                    "personalityTone": "humorous",
                    "personalityVerbosity": "concise",
                    "activeListenMode": True,
                }
            },
            "merge": True,
        }
    ]
    assert "notifications" in service.account.preferences
    assert service.account.preferences["behavior"]["memoryDepth"] == "short"


@pytest.mark.asyncio
async def test_notification_update_uses_same_user_preference_authority(monkeypatch) -> None:
    service = FakeAuthService()

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)

    payload = settings_routes.NotificationSettings(
        enabled=False,
        alertOnNewInsights=True,
        alertOnSummaryReady=False,
    )
    response = await settings_routes.update_notification_settings(payload, _principal())

    assert response["notifications"] == {
        "enabled": False,
        "alertOnNewInsights": True,
        "alertOnSummaryReady": False,
    }
    assert service.preference_updates[0]["user_id"] == _principal().user_id
    assert service.preference_updates[0]["merge"] is True


@pytest.mark.asyncio
async def test_tenant_mismatch_fails_closed_before_preference_write(monkeypatch) -> None:
    service = FakeAuthService(tenant_id="tenant-b")

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)

    payload = settings_routes.NotificationSettings(
        enabled=True,
        alertOnNewInsights=True,
        alertOnSummaryReady=True,
    )

    with pytest.raises(HTTPException) as exc_info:
        await settings_routes.update_notification_settings(payload, _principal())

    assert exc_info.value.status_code == 403
    assert service.preference_updates == []


def test_user_preference_routes_do_not_depend_on_global_settings_manager() -> None:
    source = settings_routes.__file__
    assert source
    with open(source, "r", encoding="utf-8") as handle:
        text = handle.read()

    assert "SettingsManager" not in text
    assert "settings.json" not in text
    assert "update_user_preferences" in text
    assert "Depends(get_current_user)" in text


@pytest.mark.asyncio
async def test_general_settings_prefer_durable_user_model_selection(monkeypatch) -> None:
    service = FakeAuthService(preferences={
        "model_selection": {"provider": "ollama", "model": "local-selected"},
        "behavior": {"memoryDepth": "long"},
    })

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    global_defaults = SimpleNamespace(
        preferred_provider="external-default",
        preferred_model="shared-model",
        show_degraded_banner=False,
        degraded_status={},
        ui={},
        active_profile=None,
        available_profiles=[],
        profile_assignments={},
    )
    result = await settings_routes.get_settings(global_defaults, _principal())

    assert result["preferred_provider"] == "ollama"
    assert result["preferred_model"] == "local-selected"
    assert result["preferences"]["behavior"]["memoryDepth"] == "long"


@pytest.mark.asyncio
async def test_general_settings_falls_back_to_runtime_defaults_without_user_selection(
    monkeypatch,
) -> None:
    service = FakeAuthService(preferences={"model_selection": {"provider": None}})
    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    global_defaults = SimpleNamespace(
        preferred_provider="ollama", preferred_model="default-model",
        show_degraded_banner=False, degraded_status={}, ui={},
        active_profile=None, available_profiles=[], profile_assignments={},
    )
    result = await settings_routes.get_settings(global_defaults, _principal())
    assert result["preferred_provider"] == "ollama"
    assert result["preferred_model"] == "default-model"


@pytest.mark.asyncio
async def test_user_model_selection_save_is_scoped_and_preserves_other_preferences(monkeypatch):
    service = FakeAuthService(preferences={"notifications": {"enabled": False}})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config
    monkeypatch.setattr(
        llm_provider_config, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: SimpleNamespace(enabled=True) if name == "ollama" else None),
    )
    response = await settings_routes.update_user_model_selection(
        settings_routes.ModelSelectionSettings(expected_revision=0, provider="ollama", model="local-model"),
        _principal(),
    )
    assert response["status"] == "success"
    assert service.preference_updates[0] == {
        "user_id": "11111111-1111-1111-1111-111111111111",
        "preferences": {"model_selection": {"provider": "ollama", "model": "local-model"}},
        "merge": True,
        "expected_tenant_id": "tenant-a",
        "expected_model_selection_revision": 0,
    }
    assert service.account.preferences["notifications"]["enabled"] is False


@pytest.mark.asyncio
async def test_user_model_selection_rejects_unregistered_provider(monkeypatch):
    service = FakeAuthService()

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config
    monkeypatch.setattr(
        llm_provider_config, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: None),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(expected_revision=0, provider="unknown", model="model"),
            _principal(),
        )
    assert exc.value.status_code == 422
    assert not service.preference_updates


@pytest.mark.asyncio
async def test_user_model_selection_rejects_disabled_provider(monkeypatch):
    service = FakeAuthService()

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config
    monkeypatch.setattr(
        llm_provider_config, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: SimpleNamespace(enabled=False)
        ),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(expected_revision=0, provider="disabled", model="model"),
            _principal(),
        )
    assert exc.value.status_code == 422
    assert not service.preference_updates


@pytest.mark.asyncio
async def test_model_selection_rejects_unknown_model_from_explicit_provider_catalog(
    monkeypatch,
) -> None:
    service = FakeAuthService(preferences={"notifications": {"enabled": False}})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config

    monkeypatch.setattr(
        llm_provider_config,
        "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: SimpleNamespace(
                enabled=True,
                models=[SimpleNamespace(id="authorized-model")],
            ),
        ),
    )

    with pytest.raises(HTTPException) as error:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(expected_revision=0, provider="cloud-provider", model="invented-model"
            ),
            _principal(),
        )

    assert error.value.status_code == 422
    assert service.preference_updates == []
    assert service.account.preferences["notifications"]["enabled"] is False


@pytest.mark.asyncio
async def test_model_selection_accepts_registered_model_without_writing_shared_settings(
    monkeypatch,
) -> None:
    service = FakeAuthService(preferences={"behavior": {"memoryDepth": "long"}})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config

    monkeypatch.setattr(
        llm_provider_config,
        "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: SimpleNamespace(
                enabled=True, models=[SimpleNamespace(id="authorized-model")]
            ),
        ),
    )
    response = await settings_routes.update_user_model_selection(
        settings_routes.ModelSelectionSettings(expected_revision=0, provider="cloud-provider", model="authorized-model"
        ),
        _principal(),
    )

    assert response["status"] == "success"
    assert service.preference_updates == [{
        "user_id": _principal().user_id,
        "preferences": {
            "model_selection": {
                "provider": "cloud-provider", "model": "authorized-model"
            }
        },
        "merge": True,
        "expected_tenant_id": "tenant-a",
        "expected_model_selection_revision": 0,
    }]
    assert service.account.preferences["behavior"]["memoryDepth"] == "long"


@pytest.mark.asyncio
async def test_personal_model_preferences_remain_isolated_across_users_and_reload(
    monkeypatch,
) -> None:
    first_id = "11111111-1111-1111-1111-111111111111"
    second_id = "22222222-2222-2222-2222-222222222222"
    records = {
        first_id: SimpleNamespace(
            id=first_id, tenant_id="tenant-a", preferences={"notifications": {"enabled": False}},
        ),
        second_id: SimpleNamespace(
            id=second_id, tenant_id="tenant-b",
            preferences={"model_selection": {"provider": "ollama", "model": "model-b"}},
        ),
    }
    writes = []

    class TwoUserAuth:
        async def get_user_by_id(self, user_id):
            return records.get(user_id)

        async def update_user_preferences(
            self, user_id, preferences, *, merge=True,
            expected_tenant_id=None, expected_model_selection_revision=None,
            account_preference_context=None,
        ):
            assert account_preference_context.require_authenticated_user().user_id == user_id
            current = records[user_id]
            assert expected_tenant_id == current.tenant_id
            current.preferences = patch_account_preferences(
                current.preferences, preferences,
                expected_model_selection_revision=expected_model_selection_revision,
            )
            writes.append((user_id, preferences, merge))
            return current

    async def fake_get_auth_service():
        # New auth-service facade per call models a fresh request/reload.
        return TwoUserAuth()

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config
    monkeypatch.setattr(
        llm_provider_config, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: SimpleNamespace(enabled=True, models=[])
            if name == "ollama" else None,
        ),
    )
    first = _principal(user_id=first_id, tenant_id="tenant-a")
    second = _principal(user_id=second_id, tenant_id="tenant-b")
    defaults = SimpleNamespace(
        preferred_provider="shared-default", preferred_model="shared-model",
        show_degraded_banner=False, degraded_status={}, ui={},
        active_profile=None, available_profiles=[], profile_assignments={},
    )

    await settings_routes.update_user_model_selection(
        settings_routes.ModelSelectionSettings(expected_revision=0, provider="ollama", model="model-a"),
        first,
    )
    first_reload = await settings_routes.get_settings(defaults, first)
    second_reload = await settings_routes.get_settings(defaults, second)

    assert (first_reload["preferred_provider"], first_reload["preferred_model"]) == (
        "ollama", "model-a",
    )
    assert (second_reload["preferred_provider"], second_reload["preferred_model"]) == (
        "ollama", "model-b",
    )
    assert records[first_id].preferences["notifications"]["enabled"] is False
    assert records[second_id].preferences["model_selection"]["model"] == "model-b"
    assert writes == [(first_id, {
        "model_selection": {"provider": "ollama", "model": "model-a"},
    }, True)]

    with pytest.raises(HTTPException) as denied:
        await settings_routes.get_settings(
            defaults, _principal(user_id=first_id, tenant_id="tenant-b"),
        )
    assert denied.value.status_code == 403

@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [
    {"provider": "saved-provider"},
    {"model": "saved-model"},
    {"provider": "saved-provider", "model": "AUTO"},
    {"provider": "saved-provider", "model": "bad\nmodel"},
    {"provider": None, "model": "saved-model"},
])
async def test_invalid_saved_model_pair_never_mixes_with_defaults(monkeypatch, selection):
    service = FakeAuthService(preferences={"model_selection": selection})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    defaults = SimpleNamespace(
        preferred_provider="default-provider", preferred_model="default-model",
        show_degraded_banner=False, degraded_status={}, ui={}, active_profile=None,
        available_profiles=[], profile_assignments={},
    )
    result = await settings_routes.get_settings(defaults, _principal())
    assert (result["preferred_provider"], result["preferred_model"]) == (
        "default-provider", "default-model",
    )
    assert await settings_routes.get_user_model_selection(_principal()) == {
        "role": "conversation", "revision": 0, "runtime_authorized": False,
        "state": "invalid", "mode": "invalid", "model_selection": {"provider": None, "model": None},
    }


@pytest.mark.asyncio
async def test_account_model_selection_http_read_and_reset(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from ai_karen_engine.config import llm_provider_config

    service = FakeAuthService(preferences={"notifications": {"enabled": False}})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(enabled=True, models=[])
        if name == "ollama" else None,
    ))
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = _principal
    app.dependency_overrides[settings_routes.get_current_user_with_session_witness] = _principal
    endpoint = "/api/settings/model-selection"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get(endpoint)
        assert before.status_code == 200
        assert before.json() == {
            "role": "conversation", "revision": 0, "runtime_authorized": False,
            "state": "automatic", "mode": "inherit", "model_selection": {"provider": None, "model": None},
        }
        for invalid in (
            {}, {"provider": None}, {"model": None},
            {"provider": "ollama", "model": None},
            {"provider": None, "model": "model"},
            {"provider": "ollama", "model": "AUTO"},
            {"provider": "ollama", "model": "bad\u007fmodel"},
            {"provider": "ollama", "model": "model", "credential_id": "untrusted"},
            {"provider": "ollama", "model": "model", "user_id": "other-owner"},
        ):
            denied = await client.put(endpoint, json={**invalid, "expected_revision": 0})
            assert denied.status_code == 422
        assert service.preference_updates == []
        for revision in (None, True, -1, "0", 2**53 - 1):
            denied = await client.put(endpoint, json={
                "provider": "ollama", "model": "model", "expected_revision": revision,
            })
            assert denied.status_code == 422
        missing = await client.put(endpoint, json={"provider": "ollama", "model": "model"})
        assert missing.status_code == 422
        saved = await client.put(endpoint, json={
            "provider": "ollama", "model": "model", "expected_revision": 0,
        })
        stale = await client.put(endpoint, json={
            "provider": "ollama", "model": "other", "expected_revision": 0,
        })
        assert stale.status_code == 409
        assert stale.headers["cache-control"] == "private, no-store"
        read = await client.get(endpoint)
        cleared = await client.put(endpoint, json={
            "provider": None, "model": None, "expected_revision": 1,
        })
        replay = await client.put(endpoint, json={
            "provider": "ollama", "model": "model", "expected_revision": 0,
        })
        assert replay.status_code == 409
        after = await client.get(endpoint)
    for receipt in (before, saved, read, cleared, after):
        assert receipt.status_code == 200
        assert receipt.headers["cache-control"] == "private, no-store"
    assert read.json() == {
        "role": "conversation", "revision": 1, "runtime_authorized": False,
        "state": "saved", "mode": "custom", "model_selection": {"provider": "ollama", "model": "model"},
    }
    assert saved.json() == {
        "role": "conversation", "revision": 1, "runtime_authorized": False,
        "status": "success", "mode": "custom", "model_selection": {"provider": "ollama", "model": "model"},
    }
    assert cleared.json() == {
        "role": "conversation", "revision": 2, "runtime_authorized": False,
        "status": "success", "mode": "inherit", "model_selection": {"provider": None, "model": None},
    }
    assert after.json() == {**before.json(), "revision": 2}
    assert service.account.preferences == {
        "notifications": {"enabled": False},
        "model_selection": {"provider": None, "model": None},
        "model_selection_revision": 2,
    }
    assert len(service.preference_updates) == 2
    assert all(row["user_id"] == _principal().user_id and row["merge"] is True
               for row in service.preference_updates)


@pytest.mark.asyncio
async def test_account_model_reset_does_not_confirm_unpersisted_receipt(monkeypatch):
    service = FakeAuthService(preferences={
        "model_selection": {"provider": "ollama", "model": "old-model"},
    })

    async def fake_get_auth_service():
        return service

    async def not_persisted(*args, **kwargs):
        return service.account

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    monkeypatch.setattr(service, "update_user_preferences", not_persisted)
    with pytest.raises(HTTPException) as error:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(expected_revision=0, provider=None, model=None), _principal(),
        )
    assert error.value.status_code == 503
    assert service.account.preferences["model_selection"]["model"] == "old-model"



@pytest.mark.asyncio
async def test_model_preference_scope_is_revalidated_by_writer(monkeypatch):
    service = FakeAuthService()
    original = service.update_user_preferences

    async def changed_scope(*args, **kwargs):
        service.account.tenant_id = "tenant-b"
        return await original(*args, **kwargs)

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    monkeypatch.setattr(service, "update_user_preferences", changed_scope)
    with pytest.raises(HTTPException) as denied:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(
                provider=None, model=None, expected_revision=0,
            ), _principal(),
        )
    assert denied.value.status_code == 403
    assert service.preference_updates == []
    assert service.account.preferences == {}


@pytest.mark.asyncio
async def test_corrupt_model_preference_revision_cannot_be_reset(monkeypatch):
    service = FakeAuthService(preferences={"model_selection_revision": True})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    with pytest.raises(HTTPException) as unavailable:
        await settings_routes.get_user_model_selection(_principal())
    assert unavailable.value.status_code == 503
    with pytest.raises(HTTPException) as rejected:
        await settings_routes.update_user_model_selection(
            settings_routes.ModelSelectionSettings(
                provider=None, model=None, expected_revision=0,
            ), _principal(),
        )
    assert rejected.value.status_code == 503
    assert service.preference_updates == []
    assert service.account.preferences == {"model_selection_revision": True}



@pytest.mark.asyncio
async def test_model_preference_write_requires_original_session_dependency(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    service = FakeAuthService()

    async def fake_get_auth_service():
        return service

    async def no_verified_session():
        raise HTTPException(status_code=401, detail="Verified authentication required")

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = _principal
    app.dependency_overrides[settings_routes.get_current_user_with_session_witness] = no_verified_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put("/api/settings/model-selection", json={
            "provider": None, "model": None, "expected_revision": 0,
        })
    assert response.status_code == 401
    assert service.preference_updates == []


@pytest.mark.asyncio
async def test_account_model_selection_accepts_provider_default_model(monkeypatch):
    service = FakeAuthService(preferences={})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config

    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(
            enabled=True,
            default_model="deepseek/deepseek-v4-flash",
            models=[SimpleNamespace(id="deepseek-chat"), SimpleNamespace(id="deepseek-coder")],
        ) if name == "deepseek" else None,
    ))
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = _principal
    app.dependency_overrides[settings_routes.get_current_user_with_session_witness] = _principal
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put("/api/settings/model-selection", json={
            "provider": "deepseek",
            "model": "deepseek/deepseek-v4-flash",
            "expected_revision": 0,
        })
    assert saved.status_code == 200
    assert saved.json()["model_selection"] == {
        "provider": "deepseek",
        "model": "deepseek/deepseek-v4-flash",
    }


@pytest.mark.asyncio
async def test_account_model_selection_accepts_live_discovered_nous_model(monkeypatch):
    service = FakeAuthService(preferences={})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config
    from ai_karen_engine.core.model_runtime import provider_execution

    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(
            enabled=True,
            default_model="Hermes-4.3-36B",
            models=[SimpleNamespace(id="Hermes-4.3-36B")],
            endpoint=SimpleNamespace(
                base_url="https://inference-api.nousresearch.com/v1",
                models_endpoint="/models",
            ),
        ) if name == "nous" else None,
        get_api_key=lambda name: "test-key",
    ))
    monkeypatch.setattr(
        provider_execution,
        "discover_openai_compatible_model_ids",
        lambda base_url, api_key=None: ["Hermes-4.3-36B", "deepseek/deepseek-v4-flash"],
    )
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = _principal
    app.dependency_overrides[settings_routes.get_current_user_with_session_witness] = _principal
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put("/api/settings/model-selection", json={
            "provider": "nous",
            "model": "deepseek/deepseek-v4-flash",
            "expected_revision": 0,
        })
        rejected = await client.put("/api/settings/model-selection", json={
            "provider": "nous",
            "model": "invented/nonexistent-model",
            "expected_revision": 1,
        })
    assert saved.status_code == 200
    assert saved.json()["model_selection"] == {
        "provider": "nous",
        "model": "deepseek/deepseek-v4-flash",
    }
    assert rejected.status_code == 422


@pytest.mark.asyncio
async def test_account_model_selection_preserves_empty_catalog_dynamic_provider(monkeypatch):
    """Providers with models=[] and a concrete default_model (e.g. Ollama) must still allow
    selecting any other installed model without 422."""
    service = FakeAuthService(preferences={})

    async def fake_get_auth_service():
        return service

    monkeypatch.setattr(settings_routes, "get_auth_service", fake_get_auth_service)
    from ai_karen_engine.config import llm_provider_config

    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(
            enabled=True,
            default_model="deepseek-r1:1.5b",
            models=[],
        ) if name == "ollama" else None,
    ))
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = _principal
    app.dependency_overrides[settings_routes.get_current_user_with_session_witness] = _principal
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put("/api/settings/model-selection", json={
            "provider": "ollama",
            "model": "qwen3:4b-instruct",
            "expected_revision": 0,
        })
    assert saved.status_code == 200
    assert saved.json()["model_selection"] == {
        "provider": "ollama",
        "model": "qwen3:4b-instruct",
    }
