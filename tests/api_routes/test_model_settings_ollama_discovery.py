"""Authorized provider model inventory and settings response contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.core.security.auth_config import AuthConfig

from ai_karen_engine.api_routes.models import settings as settings_routes
from ai_karen_engine.config.llm_provider_config import ProviderType
from ai_karen_engine.integrations.providers.ollama_provider import OllamaProvider


TEST_TENANT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
def tenant_model_settings_store(monkeypatch: pytest.MonkeyPatch) -> dict:
    from ai_karen_engine.database import tenant_manager

    state: dict = {}

    async def load(tenant_id):
        assert tenant_id == TEST_TENANT_ID
        return dict(state)

    async def save(tenant_id, updates, *, expected_revision, context):
        from ai_karen_engine.services.workspace_model_preferences import (
            WORKSPACE_MODEL_SETTINGS_KEY, patch_workspace_model_settings,
        )
        assert tenant_id == TEST_TENANT_ID
        assert context.tenant_id == TEST_TENANT_ID
        next_settings = patch_workspace_model_settings(
            {WORKSPACE_MODEL_SETTINGS_KEY: state}, updates, expected_revision=expected_revision,
        )
        state.clear()
        state.update(next_settings[WORKSPACE_MODEL_SETTINGS_KEY])
        return dict(state)

    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", load)
    monkeypatch.setattr(tenant_manager, "save_tenant_workspace_model_settings", save)
    return state


@pytest.fixture(params=["admin", "super_admin"])
def authorized_infrastructure_actor(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
    tenant_model_settings_store: dict,
) -> dict:
    """Exercise both verified single-tenant admin and production super-admin."""
    if request.param == "admin":
        from ai_karen_engine.database import tenant_manager

        async def single_active_tenant() -> int:
            return 1

        monkeypatch.setattr(AuthConfig, "_environment", "development")
        monkeypatch.setattr(tenant_manager, "count_active_tenants", single_active_tenant)
    else:
        monkeypatch.setattr(AuthConfig, "_environment", "production")
    return {"roles": [request.param], "tenant_id": TEST_TENANT_ID}


@pytest.fixture
def ollama_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = SimpleNamespace(
        name="ollama",
        enabled=True,
        endpoint=SimpleNamespace(base_url="http://host.docker.internal:11434"),
        provider_type=ProviderType.LOCAL,
        models=[SimpleNamespace(
            id="not-installed:latest",
            name="Not installed",
            family="ollama",
            capabilities=[],
        )],
    )
    def update_provider(name, updates):
        assert name == "ollama"
        for key, value in updates.items():
            setattr(provider, key, value)
        return provider

    manager = SimpleNamespace(
        get_provider=lambda name: provider if name == "ollama" else None,
        update_provider=update_provider,
    )
    from ai_karen_engine.services.admin import admin_provider_service

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(admin_provider_service, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})
    async def runtime_options():
        return []
    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", runtime_options)


@pytest.mark.parametrize("base_url", [
    "http://host.docker.internal:11434",
    "http://host.docker.internal:11434/v1",
    "http://host.docker.internal:11434/api",
])
@pytest.mark.asyncio
async def test_ollama_inventory_uses_selected_authorized_endpoint(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
    base_url: str,
) -> None:
    monkeypatch.setattr(
        OllamaProvider,
        "get_models",
        lambda self: ["deepseek-r1:1.5b", "qwen2.5:7b"],
    )
    result = await settings_routes.get_provider_models(
        "ollama", base_url=base_url, current_user={"roles": ["admin"]},
    )
    assert [item.id for item in result["models"]] == ["deepseek-r1:1.5b", "qwen2.5:7b"]
    assert all(item.is_installed for item in result["models"])
    assert "not-installed:latest" not in [item.id for item in result["models"]]


@pytest.mark.asyncio
async def test_discovery_rejects_unapproved_targets(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        OllamaProvider, "get_models",
        lambda self: pytest.fail("Untrusted endpoint must never be contacted"),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_provider_models(
            "ollama",
            base_url="http://127.0.0.1:5432",
            current_user={"roles": ["admin"]},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_ollama_outage_is_not_rendered_as_fake_installed_models(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreachable(self) -> list[str]:
        raise RuntimeError("Cannot reach Ollama")

    monkeypatch.setattr(OllamaProvider, "get_models", unreachable)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_provider_models(
            "ollama",
            base_url="http://host.docker.internal:11434",
            current_user={"roles": ["admin"]},
        )
    assert exc.value.status_code == 503


def test_settings_contract_accepts_runtime_and_response_modes() -> None:
    request = settings_routes.ModelSettingsUpdateRequest(
        provider="ollama",
        model="deepseek-r1:1.5b",
        runtime_source="host",
        chat_response_mode="streaming_first",
    )
    assert request.runtime_source == "host"
    assert request.chat_response_mode == "streaming_first"


@pytest.mark.asyncio
async def test_ollama_runtime_source_and_response_mode_are_durably_saved(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
    authorized_infrastructure_actor,
    tenant_model_settings_store,
) -> None:
    stored: dict[str, object] = {}
    saved: list[bool] = []
    settings = SimpleNamespace(
        apply_settings=lambda updates: (stored.update(updates), saved.append(True), True)[-1],
    )
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: settings)
    monkeypatch.setattr(
        settings_routes, "get_registry",
        lambda: SimpleNamespace(invalidate_provider_cache=lambda name: None),
    )

    async def live_host():
        return [settings_routes.RuntimeOptionPayload(
            source="host",
            label="Local host",
            available=True,
            base_url="http://host.docker.internal:11434",
            status="Online",
            message="Available",
        )]

    async def settings_response():
        return {"saved": True}

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", live_host)
    monkeypatch.setattr(settings_routes, "build_model_settings_payload", settings_response)

    result = await settings_routes.update_model_settings(
        settings_routes.ModelSettingsUpdateRequest(
            provider="ollama",
            runtime_source="host",
        ),
        current_user=authorized_infrastructure_actor,
    )
    assert result == {"saved": True}
    result = await settings_routes.update_model_settings(
        settings_routes.ModelSettingsUpdateRequest(
            provider="ollama", model="qwen2.5:7b",
            chat_response_mode="non_streaming", expected_workspace_revision=0,
        ),
        current_user=authorized_infrastructure_actor,
    )

    assert result == {"saved": True}
    assert tenant_model_settings_store["provider"] == "ollama"
    assert tenant_model_settings_store["model"] == "qwen2.5:7b"
    assert tenant_model_settings_store["provider_models"] == {"ollama": "qwen2.5:7b"}
    assert "provider" not in stored and "model" not in stored
    assert stored["model_providers.ollama.runtime_source"] == "host"
    assert stored["model_providers.ollama.base_url"] == "http://host.docker.internal:11434"
    assert tenant_model_settings_store["chat_response_mode"] == "non_streaming"
    assert "chat_response_mode" not in stored
    assert saved == [True]


@pytest.mark.asyncio
async def test_source_only_switch_keeps_endpoint_and_source_bound(monkeypatch, authorized_infrastructure_actor):
    host = "http://host.docker.internal:11434/v1"
    container = "http://ollama:11434/v1"
    stored = {
        "provider": "ollama",
        "model": "qwen2.5:7b",
        "model_providers.ollama.runtime_source": "host",
        "model_providers.ollama.base_url": host,
    }
    saves = []
    updates = []
    endpoint = SimpleNamespace(base_url=host)
    provider = SimpleNamespace(endpoint=endpoint)

    def update_provider(name, fields):
        updates.append((name, fields["endpoint"].base_url))
        provider.endpoint = fields["endpoint"]
        return provider

    monkeypatch.setattr(
        settings_routes, "get_settings_manager",
        lambda: SimpleNamespace(
            apply_settings=lambda updates: (stored.update(updates), saves.append(dict(stored)), True)[-1],
        ),
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: provider if name == "ollama" else None,
            update_provider=update_provider,
        ),
    )

    async def options():
        return [
            settings_routes.RuntimeOptionPayload(
                source=source, label=source, available=True, base_url=url,
                status="Online", message="Available",
            )
            for source, url in (("host", host), ("container", container))
        ]

    async def response():
        return dict(stored)

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", options)
    monkeypatch.setattr(settings_routes, "build_model_settings_payload", response)

    for source, url, supplied in (
        ("container", container, None),
        ("host", host, None),
        ("container", container.removesuffix("/v1"), container.removesuffix("/v1")),
    ):
        result = await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama", runtime_source=source, base_url=supplied,
            ),
            current_user=authorized_infrastructure_actor,
        )
        assert result["model_providers.ollama.runtime_source"] == source
        assert result["model_providers.ollama.base_url"] == url
        assert provider.endpoint.base_url == url
        assert endpoint.base_url == host  # no pre-commit mutation of retained object
        assert result["provider"] == "ollama"
        assert result["model"] == "qwen2.5:7b"
        assert saves[-1] == result
    assert updates == [
        ("ollama", container), ("ollama", host),
        ("ollama", container.removesuffix("/v1")),
    ]
    assert len(saves) == 3


@pytest.mark.parametrize("invalid_endpoint", [
    "", " ", "http://host.docker.internal:11434/v1",
    "http://ollama:11435/v1", "http://user:secret@ollama:11434/v1",
    "http://ollama:11434/v1?redirect=other",
])
@pytest.mark.asyncio
async def test_runtime_switch_rejects_invalid_endpoint_before_any_write(
    monkeypatch, invalid_endpoint,
    authorized_infrastructure_actor,
):
    monkeypatch.setattr(
        settings_routes, "get_settings_manager",
        lambda: SimpleNamespace(
            set_setting=lambda *args, **kwargs: pytest.fail("Unexpected settings write"),
            _save_settings=lambda: pytest.fail("Unexpected settings save"),
        ),
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda *args: pytest.fail("Unexpected provider mutation"),
        ),
    )

    async def options():
        return [settings_routes.RuntimeOptionPayload(
            source="container", label="Container", available=True,
            base_url="http://ollama:11434/v1", status="Online", message="Available",
        )]

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", options)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama", runtime_source="container", base_url=invalid_endpoint,
            ),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_connection_settings_save_never_switches_workspace_model(
    monkeypatch: pytest.MonkeyPatch,
    tenant_model_settings_store,
) -> None:
    """Configuring an individual provider is not a request to change routing."""
    writes: dict[str, object] = {}
    commits: list[bool] = []
    monkeypatch.setattr(
        settings_routes,
        "get_settings_manager",
        lambda: SimpleNamespace(
            apply_settings=lambda updates: (writes.update(updates), commits.append(True), True)[-1],
        ),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(),
    )

    async def saved():
        return {"selected_provider": "ollama", "selected_model": "qwen3:4b"}

    monkeypatch.setattr(settings_routes, "build_model_settings_payload", saved)
    result = await settings_routes.update_model_settings(
        settings_routes.ModelSettingsUpdateRequest(
            chat_response_mode="auto", expected_workspace_revision=0
        ),
        current_user={"roles": ["admin"], "tenant_id": TEST_TENANT_ID},
    )
    assert result == {"selected_provider": "ollama", "selected_model": "qwen3:4b"}
    assert tenant_model_settings_store == {"chat_response_mode": "auto", "revision": 1}
    assert writes == {}
    assert commits == []


@pytest.mark.asyncio
async def test_unavailable_runtime_is_rejected_before_persistence(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
    authorized_infrastructure_actor,
) -> None:
    changed: list[str] = []
    monkeypatch.setattr(
        settings_routes,
        "get_settings_manager",
        lambda: SimpleNamespace(set_setting=lambda key, value, save=False: changed.append(key)),
    )
    async def unavailable_host():
        return [settings_routes.RuntimeOptionPayload(
            source="host",
            label="Local host",
            available=False,
            base_url="http://host.docker.internal:11434",
            status="Offline",
            message="Not detected",
        )]

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", unavailable_host)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="ollama",
                runtime_source="host",
            ),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 409
    assert changed == []



@pytest.mark.parametrize(
    "provided,expected",
    [
        ("ollama", "ollama"),
        ("amazon-nova", "amazon-nova"),
        ("gmi-cloud", "gmi-cloud"),
        ("builtin_transformers", "builtin_transformers"),
        ("My Custom", "my_custom"),
    ],
)
def test_provider_ids_preserve_registered_names(provided: str, expected: str) -> None:
    assert settings_routes._normalize_provider_id(provided) == expected


@pytest.mark.asyncio
async def test_hyphenated_provider_selection_persists_under_canonical_id(
    monkeypatch: pytest.MonkeyPatch,
    tenant_model_settings_store,
) -> None:
    stored: dict[str, object] = {}
    saved: list[bool] = []
    monkeypatch.setattr(
        settings_routes,
        "get_settings_manager",
        lambda: SimpleNamespace(
            apply_settings=lambda updates: (stored.update(updates), saved.append(True), True)[-1],
        ),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: SimpleNamespace(enabled=True)),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_registry",
        lambda: SimpleNamespace(invalidate_provider_cache=lambda provider: None),
    )

    async def settings_response() -> dict[str, bool]:
        return {"saved": True}

    monkeypatch.setattr(settings_routes, "build_model_settings_payload", settings_response)
    result = await settings_routes.update_model_settings(
        settings_routes.ModelSettingsUpdateRequest(
            provider="gmi-cloud", model="meta-llama/Llama-3.1-70B-Instruct", expected_workspace_revision=0,
        ),
        current_user={"roles": ["admin"], "tenant_id": TEST_TENANT_ID},
    )

    assert result == {"saved": True}
    assert tenant_model_settings_store["provider"] == "gmi-cloud"
    assert tenant_model_settings_store["model"] == "meta-llama/Llama-3.1-70B-Instruct"
    assert tenant_model_settings_store["provider_models"] == {"gmi-cloud": "meta-llama/Llama-3.1-70B-Instruct"}
    assert stored == {}
    assert saved == []


@pytest.mark.asyncio
async def test_remote_provider_discovery_tracks_live_and_configured_model_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.core.model_runtime import provider_execution

    provider = SimpleNamespace(
        name="gmi-cloud",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.gmi-serving.com/v1"),
        provider_type=ProviderType.REMOTE,
        models=[
            SimpleNamespace(id="catalog-only", name="Catalog only", family="cloud", capabilities=[]),
            SimpleNamespace(id="live-model", name="Catalog name", family="cloud", capabilities=[]),
        ],
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: provider if name == "gmi-cloud" else None,
            get_api_key=lambda name: None,
        ),
    )
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})

    async def no_local_models(*, runtime: str) -> list[object]:
        return []

    monkeypatch.setattr(
        settings_routes, "get_model_discovery_service",
        lambda: SimpleNamespace(get_models_async=no_local_models),
    )

    def remote_catalog(base_url, *, api_key):
        assert base_url == "https://api.gmi-serving.com/v1"
        assert api_key is None
        return ["live-model", "new-live-model"]

    monkeypatch.setattr(provider_execution, "discover_openai_compatible_model_ids", remote_catalog)
    response = await settings_routes.get_provider_models(
        "gmi-cloud", current_user={"roles": ["admin"]},
    )

    assert response["discovery_status"] == "ready"
    assert response["inventory_source"] == "mixed"
    assert response["live_discovery_failed"] is False
    by_id = {model.id: model for model in response["models"]}
    assert by_id["catalog-only"].source == "configured_catalog"
    assert by_id["live-model"].source == "provider_live"
    assert by_id["new-live-model"].source == "provider_live"
    assert all(model.is_installed is False for model in by_id.values())
    serialized = settings_routes.ProviderModelsResponse(**response).model_dump()
    assert serialized["inventory_source"] == "mixed"
    assert serialized["workspace_inventory_verified"] is False
    assert serialized["models"][1]["source"] == "provider_live"


@pytest.mark.asyncio
async def test_nous_endpoint_override_is_denied_before_settings_change(
    monkeypatch: pytest.MonkeyPatch,
    authorized_infrastructure_actor,
) -> None:
    writes: list[str] = []
    monkeypatch.setattr(
        settings_routes, "get_settings_manager",
        lambda: SimpleNamespace(
            set_setting=lambda key, value, save=False: writes.append(key)
        ),
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(),
    )
    for url in (
        "https://untrusted.example/v1",
        "http://inference-api.nousresearch.com/v1",
        "https://inference-api.nousresearch.com/v1?token=leak",
    ):
        with pytest.raises(HTTPException) as exc:
            await settings_routes.update_model_settings(
                settings_routes.ModelSettingsUpdateRequest(
                    provider="nous",
                    base_url=url,
                ),
                current_user=authorized_infrastructure_actor,
            )
        assert exc.value.status_code in (400, 403)
    assert writes == []


@pytest.mark.asyncio
async def test_nous_discovery_rejects_previously_saved_untrusted_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = SimpleNamespace(
        name="nous",
        enabled=True,
        endpoint=SimpleNamespace(
            base_url="https://inference-api.nousresearch.com/v1"
        ),
        provider_type=ProviderType.EXTERNAL,
        models=[],
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: provider),
    )
    monkeypatch.setattr(
        settings_routes, "_get_provider_override",
        lambda name: {"base_url": "https://untrusted.example/v1"},
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_provider_models(
            "nous", current_user={"roles": ["admin"]}
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["success", "outage", "credential_changed", "registration_aba"])
async def test_nous_model_discovery_uses_authorized_portal_endpoint_and_key(
    monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    from ai_karen_engine.core.model_runtime import provider_execution

    key = "credential-from-secret-manager"
    active_key = [key]
    provider = SimpleNamespace(
        name="nous",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://inference-api.nousresearch.com/v1"),
        provider_type=ProviderType.EXTERNAL,
        models=[
            SimpleNamespace(
                id="Hermes-4.3-36B", name="Hermes 4.3",
                family="hermes", capabilities={"text", "reasoning"},
            ),
            SimpleNamespace(
                id="Hermes-4-70B", name="Hermes 4",
                family="hermes", capabilities={"text"},
            ),
        ],
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: provider if name == "nous" else None,
            get_api_key=lambda name: active_key[0] if name == "nous" else None,
        ),
    )
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})

    async def no_local_models(*, runtime: str) -> list[object]:
        assert runtime == "nous"
        return []

    monkeypatch.setattr(
        settings_routes,
        "get_model_discovery_service",
        lambda: SimpleNamespace(get_models_async=no_local_models),
    )

    from dataclasses import replace
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.core.model_runtime.provider_endpoint import (
        ProviderEndpoint, ProviderEndpointType,
    )
    from ai_karen_engine.core.model_runtime.runtime_engine import EndpointKind
    from ai_karen_engine.core.model_runtime.provider_health_monitor import HealthStatus

    registry = provider_registry_service.ProviderRegistryService()
    endpoint = ProviderEndpoint(
        provider_id="nous", display_name="Nous",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url=provider.endpoint.base_url,
        kind=EndpointKind.CLOUD_PROVIDER, tenant_scoped=True,
    )
    registry.register_provider_endpoint(endpoint)
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service", lambda: registry,
    )

    def nous_inventory(base_url, *, api_key):
        assert base_url == provider.endpoint.base_url
        assert api_key == key
        if scenario == "outage":
            raise ConnectionError("unavailable")
        if scenario == "credential_changed":
            active_key[0] = "replacement-key"
        if scenario == "registration_aba":
            registry.register_provider_endpoint(replace(endpoint, default_model="other"))
            registry.register_provider_endpoint(endpoint)
        return ["Hermes-4.3-36B", "Hermes-4-405B"]

    monkeypatch.setattr(
        provider_execution, "discover_openai_compatible_model_ids", nous_inventory,
    )
    response = await settings_routes.get_provider_models(
        "nous", current_user={"roles": ["admin"]}
    )
    assert response["provider"] == "nous"
    assert response["workspace_inventory_verified"] is (scenario == "success")
    assert response["live_discovery_failed"] is (scenario != "success")
    by_id = {model.id: model for model in response["models"]}
    assert by_id["Hermes-4-70B"].source == "configured_catalog"
    if scenario == "success":
        assert response["discovery_status"] == "ready"
        assert response["inventory_source"] == "mixed"
        assert by_id["Hermes-4.3-36B"].source == "provider_live"
        assert by_id["Hermes-4-405B"].source == "provider_live"
    else:
        assert response["discovery_status"] == "catalog_only"
        assert all(model.source == "configured_catalog" for model in by_id.values())
    assert registry.health_monitor.get_provider_health("nous").health_status == HealthStatus.UNKNOWN

    assert key not in repr(response)

    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_provider_models(
            "nous",
            base_url="http://127.0.0.1:11434/v1",
            current_user={"roles": ["admin"]},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["success", "outage", "credential_changed"])
async def test_hermes_proxy_inventory_uses_only_shared_authenticated_gateway(
    monkeypatch, tmp_path, scenario,
):
    from ai_karen_engine.config import llm_provider_config as config
    from ai_karen_engine.core.model_runtime import provider_execution, provider_registry_service

    url = "http://127.0.0.1:8645/v1"
    token = "synthetic-fixture-token"
    monkeypatch.setenv("KARI_HERMES_PROXY_BASE_URL", url)
    monkeypatch.setenv("HERMES_PROXY_TOKEN", token)
    manager = config.LLMProviderConfigManager(config_dir=tmp_path)
    manager.set_chat_controls("hermes_proxy", provider_enabled=True, chat_enabled=True)
    monkeypatch.setattr(config, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})
    registry = provider_registry_service.ProviderRegistryService()
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)

    async def forbidden_local_inventory(**kwargs):
        pytest.fail("Hermes may not obtain models from a local discovery cache")

    monkeypatch.setattr(
        settings_routes, "get_model_discovery_service",
        lambda: SimpleNamespace(get_models_async=forbidden_local_inventory),
    )
    calls = []

    def inventory(base_url, *, api_key):
        calls.append((base_url, api_key))
        if scenario == "outage":
            raise ConnectionError("unavailable")
        if scenario == "credential_changed":
            monkeypatch.setenv("HERMES_PROXY_TOKEN", "replacement-fixture-token")
        return ["fixture/Hermes"]

    monkeypatch.setattr(provider_execution, "discover_hermes_proxy_model_ids", inventory)
    user = {"roles": ["admin"]}
    response = await settings_routes.get_provider_models("hermes_proxy", current_user=user)
    assert calls == [(url, token)]
    assert response["workspace_inventory_verified"] is (scenario == "success")
    assert response["live_discovery_failed"] is (scenario != "success")
    if scenario == "success":
        assert [(model.id, model.source) for model in response["models"]] == [
            ("fixture/Hermes", "provider_live"),
        ]
    else:
        assert response["models"] == []
    assert token not in repr(response)

    with pytest.raises(HTTPException) as denied:
        await settings_routes.get_provider_models(
            "hermes_proxy", base_url="https://example.com/v1", current_user=user,
        )
    assert denied.value.status_code == 403
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_remote_outage_returns_honest_catalog_status_not_live_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.core.model_runtime import provider_execution

    provider = SimpleNamespace(
        name="gmi-cloud",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.gmi-serving.com/v1"),
        provider_type=ProviderType.REMOTE,
        models=[SimpleNamespace(id="saved-catalog", name="Saved catalog", family="cloud", capabilities=[])],
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: provider if name == "gmi-cloud" else None,
            get_api_key=lambda name: None,
        ),
    )
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})

    async def no_local_models(*, runtime: str) -> list[object]:
        return []

    monkeypatch.setattr(
        settings_routes, "get_model_discovery_service",
        lambda: SimpleNamespace(get_models_async=no_local_models),
    )

    def unreachable_provider(base_url, *, api_key):
        raise ConnectionError("provider unavailable")

    monkeypatch.setattr(provider_execution, "discover_openai_compatible_model_ids", unreachable_provider)
    response = await settings_routes.get_provider_models(
        "gmi-cloud", current_user={"roles": ["admin"]},
    )

    assert response["discovery_status"] == "catalog_only"
    assert response["inventory_source"] == "configured_catalog"
    assert response["live_discovery_failed"] is True
    assert [(item.id, item.source, item.is_installed) for item in response["models"]] == [
        ("saved-catalog", "configured_catalog", False),
    ]


@pytest.mark.asyncio
async def test_empty_ollama_inventory_serializes_with_timestamp(
    ollama_endpoint: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OllamaProvider, "get_models", lambda self: [])
    response = await settings_routes.get_provider_models(
        "ollama", current_user={"roles": ["admin"]},
    )
    serialized = settings_routes.ProviderModelsResponse(**response).model_dump()
    assert serialized["models"] == []
    assert serialized["discovery_status"] == "empty"
    assert serialized["inventory_source"] == "ollama_native"
    assert serialized["discovered_at"]


def test_discovery_response_contract_rejects_missing_timestamp() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings_routes.ProviderModelsResponse(
            provider="ollama", models=[], discovery_status="empty",
        )


@pytest.mark.asyncio
async def test_provider_validation_requires_real_candidate_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catalog discovery cannot substitute for an authenticated key probe."""
    from ai_karen_engine.config.provider_authentication import AuthenticationStatus
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
    )

    provider = SimpleNamespace(
        name="openai",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.openai.com/v1"),
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: provider if name == "openai" else None),
    )
    calls: list[tuple[str, str]] = []

    async def verify(provider_name: str, candidate: str):
        calls.append((provider_name, candidate))
        return SimpleNamespace(status=AuthenticationStatus.INVALID)

    monkeypatch.setattr(
        settings_routes,
        "get_provider_auth_manager",
        lambda: SimpleNamespace(validate_candidate_api_key=verify),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_model_discovery_service",
        lambda: pytest.fail("A model catalog is not credential verification"),
    )

    result = await settings_routes.validate_provider_settings(
        settings_routes.ProviderSettingsValidationRequest(
            provider="openai",
            api_key="invalid-secret-value",
            base_url="https://api.openai.com/v1",
        ),
        current_user={"roles": ["admin"]},
    )
    assert result["valid"] is False
    assert result["status"] == "invalid"
    assert result["models_discovered"] == 0
    assert calls == [("openai", "invalid-secret-value")]
    assert "invalid-secret-value" not in str(result)


@pytest.mark.asyncio
async def test_provider_validation_fails_closed_for_unapproved_endpoint_and_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
    )
    provider = SimpleNamespace(
        name="openai",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.openai.com/v1"),
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: provider),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_auth_manager",
        lambda: pytest.fail("Unapproved endpoint or missing key cannot trigger validation"),
    )
    for url in (
        "http://127.0.0.1:5432",
        "https://api.openai.com/v1?api_key=leak",
        "https://attacker.example/v1",
    ):
        result = await settings_routes.validate_provider_settings(
            settings_routes.ProviderSettingsValidationRequest(
                provider="openai", api_key="candidate", base_url=url
            ),
            current_user={"roles": ["admin"]},
        )
        assert result["valid"] is False
        assert result["status"] == "unverified"

    missing = await settings_routes.validate_provider_settings(
        settings_routes.ProviderSettingsValidationRequest(provider="openai"),
        current_user={"roles": ["admin"]},
    )
    assert missing["valid"] is False
    assert missing["status"] == "unverified"


@pytest.mark.asyncio
async def test_nous_candidate_key_never_probes_an_untrusted_saved_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
    )
    from ai_karen_engine.config.provider_authentication import (
        AuthenticationStatus,
        ProviderAuthenticationManager,
    )

    provider = SimpleNamespace(
        name="nous",
        enabled=True,
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY),
        endpoint=SimpleNamespace(base_url="https://untrusted.example/v1"),
    )
    manager = object.__new__(ProviderAuthenticationManager)
    manager.config_manager = SimpleNamespace(
        get_provider=lambda name: provider if name == "nous" else None,
    )

    async def forbidden_probe(*args, **kwargs):
        pytest.fail("Submitted token must not be sent to an untrusted host")

    monkeypatch.setattr(manager, "_validate_api_key_auth", forbidden_probe)
    result = await manager.validate_candidate_api_key(
        "nous", "sensitive-submitted-key"
    )
    assert result.status == AuthenticationStatus.UNKNOWN
    assert "sensitive-submitted-key" not in result.message


@pytest.mark.asyncio
async def test_provider_validation_rejects_consumer_before_any_provider_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: pytest.fail("Consumer cannot inspect workspace credentials"),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.validate_provider_settings(
            settings_routes.ProviderSettingsValidationRequest(
                provider="openai", api_key="candidate"
            ),
            current_user={"roles": ["user"]},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_provider_validation_success_requires_authenticated_probe_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.provider_authentication import AuthenticationStatus
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
    )

    provider = SimpleNamespace(
        name="openai",
        enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.openai.com/v1"),
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY),
    )
    monkeypatch.setattr(
        settings_routes,
        "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: provider),
    )

    async def verified(provider_name: str, candidate: str):
        assert provider_name == "openai"
        assert candidate == "private-candidate"
        return SimpleNamespace(status=AuthenticationStatus.VALID)

    monkeypatch.setattr(
        settings_routes,
        "get_provider_auth_manager",
        lambda: SimpleNamespace(validate_candidate_api_key=verified),
    )
    result = await settings_routes.validate_provider_settings(
        settings_routes.ProviderSettingsValidationRequest(
            provider="openai", api_key="private-candidate"
        ),
        current_user={"roles": ["admin"]},
    )
    assert result["status"] == "verified"
    assert result["valid"] is True
    assert "private-candidate" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("header,prefix", [("Authorization", "Bearer"), ("X-API-Key", "")])
async def test_provider_auth_manager_probes_candidate_without_persistence_or_redirect(
    monkeypatch: pytest.MonkeyPatch, header, prefix,
) -> None:
    """The existing auth adapter must use the submitted key, not a stored key."""
    import sys

    from ai_karen_engine.config.provider_authentication import (
        AuthenticationStatus,
        ProviderAuthenticationManager,
    )
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
        ProviderConfig,
        ProviderEndpoint,
    )

    config = ProviderConfig(
        name="openai",
        display_name="OpenAI",
        provider_type=ProviderType.EXTERNAL,
        endpoint=ProviderEndpoint(base_url="https://api.openai.com/v1"),
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY, api_key_header=header, api_key_prefix=prefix),
    )
    manager = object.__new__(ProviderAuthenticationManager)
    manager.config_manager = SimpleNamespace(get_provider=lambda name: config)
    manager.validation_timeout = 2
    manager.get_api_key = lambda name: pytest.fail("Stored key must not be fetched")

    captured: list[tuple[str, dict[str, str], bool]] = []
    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self):
            return {"data": [
                {"id": "gpt-4o"}, {"id": "gpt-4o"},
                {"id": "candidate-only"}, {"id": "auto"},
                {"id": "not a model"}, {"id": "bad\nvalue"}, None,
            ]}

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def get(self, url, *, headers, allow_redirects):
            captured.append((url, headers, allow_redirects))
            return FakeResponse()

    monkeypatch.setitem(
        sys.modules,
        "aiohttp",
        SimpleNamespace(
            ClientTimeout=lambda **kwargs: kwargs,
            ClientSession=lambda **kwargs: FakeSession(),
        ),
    )
    result = await manager.validate_candidate_api_key("openai", "candidate-only")
    assert result.status == AuthenticationStatus.VALID
    assert result.candidate_model_ids == ("gpt-4o",)
    assert captured == [(
        "https://api.openai.com/v1/models",
        {"User-Agent": "Kari-AI/1.0", header: f"{prefix} candidate-only" if prefix else "candidate-only"},
        False,
    )]
    assert manager.config_manager.get_provider("openai") is config


@pytest.mark.asyncio
async def test_candidate_validation_refuses_http_and_non_model_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from ai_karen_engine.config.provider_authentication import (
        AuthenticationStatus,
        ProviderAuthenticationManager,
    )
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType,
        ProviderAuthentication,
        ProviderConfig,
        ProviderEndpoint,
    )
    config = ProviderConfig(
        name="openai",
        display_name="OpenAI",
        endpoint=ProviderEndpoint(base_url="http://api.openai.com/v1"),
        authentication=ProviderAuthentication(type=AuthenticationType.API_KEY),
    )
    manager = object.__new__(ProviderAuthenticationManager)
    manager.config_manager = SimpleNamespace(get_provider=lambda name: config)
    manager.validation_timeout = 2
    blocked = await manager.validate_candidate_api_key("openai", "private-candidate")
    assert blocked.status == AuthenticationStatus.UNKNOWN

    config.endpoint.base_url = "https://api.openai.com/v1"

    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self):
            return {"ok": True}

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setitem(
        sys.modules,
        "aiohttp",
        SimpleNamespace(
            ClientTimeout=lambda **kwargs: kwargs,
            ClientSession=lambda **kwargs: FakeSession(),
        ),
    )
    unknown = await manager.validate_candidate_api_key("openai", "private-candidate")
    assert unknown.status == AuthenticationStatus.UNKNOWN
    assert "private-candidate" not in unknown.message

def test_zai_admin_enablement_and_chat_visibility_survive_provider_restart(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager

    monkeypatch.delenv("ZAI_ENABLED", raising=False)
    monkeypatch.delenv("KARI_ZAI_ENABLED", raising=False)
    first = LLMProviderConfigManager(config_dir=tmp_path)
    assert first.get_provider("zai").enabled is False

    enabled = first.set_chat_controls("zai", provider_enabled=True, chat_enabled=True)
    assert enabled.enabled is True
    assert first.set_chat_controls(
        "zai", model_id="glm-4.5", model_enabled=False
    ).chat_model_visibility["glm-4.5"] is False

    restarted = LLMProviderConfigManager(config_dir=tmp_path)
    config = restarted.get_provider("zai")
    assert config.enabled is True
    assert config.chat_enabled is True
    assert config.chat_model_visibility["glm-4.5"] is False
    restarted.set_chat_controls("zai", model_id="glm-4.5", model_enabled=True)
    assert "glm-4.5" not in restarted.get_provider("zai").chat_model_visibility


def test_admin_cannot_override_explicit_environment_disable(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager

    monkeypatch.setenv("KARI_ZAI_ENABLED", "false")
    manager = LLMProviderConfigManager(config_dir=tmp_path)
    with pytest.raises(ValueError, match="environment"):
        manager.set_chat_controls("zai", provider_enabled=True)
    with pytest.raises(ValueError, match="Built-in"):
        manager.set_chat_controls("builtin_transformers", chat_enabled=False)
    with pytest.raises(ValueError, match="Model ID"):
        manager.set_chat_controls("zai", model_id="not-a-model", model_enabled=None)


@pytest.mark.asyncio
async def test_admin_chat_visibility_endpoint_has_audited_backend_save(
    monkeypatch: pytest.MonkeyPatch, tenant_model_settings_store,
) -> None:
    tenant_model_settings_store.update({
        "provider": "ollama", "model": "tenant-specific:latest",
        "provider_models": {"ollama": "tenant-specific:latest"},
    })
    current = SimpleNamespace(
        name="zai", enabled=False, chat_enabled=True, chat_model_visibility={},
        provider_type=ProviderType.EXTERNAL, models=[SimpleNamespace(id="glm-4.5")],
    )
    writes = []
    audit = []

    def save(name, **kwargs):
        assert name == "zai"
        writes.append(kwargs)
        current.enabled = kwargs["provider_enabled"]
        current.chat_enabled = kwargs["chat_enabled"]
        return current

    manager = SimpleNamespace(
        get_provider=lambda name: current if name == "zai" else None,
        set_chat_controls=save,
    )
    from ai_karen_engine.services.admin import admin_provider_service

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(admin_provider_service, "get_provider_config_manager", lambda: manager)
    from ai_karen_engine.services.admin import admin_provider_service as provider_service
    from ai_karen_engine.integrations import llm_registry

    service = object.__new__(provider_service.AdminProviderService)
    service._audit_mutation = lambda **kwargs: audit.append(kwargs)
    monkeypatch.setattr(provider_service, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "AdminProviderService", lambda: service)
    monkeypatch.setattr(llm_registry, "get_registry", lambda: SimpleNamespace(
        invalidate_provider_cache=lambda provider: None
    ))
    async def confirmed(tenant_model_settings=None):
        assert tenant_model_settings == tenant_model_settings_store
        return {
            "selected_provider": tenant_model_settings["provider"],
            "selected_model": tenant_model_settings["model"],
            "providers": [{"id": "zai", "enabled": current.enabled, "chat_enabled": current.chat_enabled}],
        }

    monkeypatch.setattr(settings_routes, "build_model_settings_payload", confirmed)
    result = await settings_routes.update_provider_chat_access(
        "zai",
        settings_routes.ProviderChatAccessRequest(provider_enabled=True, chat_enabled=False),
        current_user={"user_id": "administrator", "roles": ["super_admin"], "tenant_id": TEST_TENANT_ID},
    )
    assert result["providers"][0]["enabled"] is True
    assert result["providers"][0]["chat_enabled"] is False
    assert result["selected_provider"] == "ollama"
    assert result["selected_model"] == "tenant-specific:latest"
    assert writes[0]["provider_enabled"] is True
    assert audit[0]["operator_id"] == "administrator"

    async def no_unlisted_models(*_args, **_kwargs):
        return {"models": []}

    monkeypatch.setattr(settings_routes, "get_provider_models", no_unlisted_models)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_provider_chat_access(
            "zai",
            settings_routes.ProviderChatAccessRequest(
                model_id="injected-unlisted-model", model_enabled=True
            ),
            current_user={"user_id": "administrator", "roles": ["super_admin"], "tenant_id": TEST_TENANT_ID},
        )
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_consumer_model_key_rejects_unverified_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catalog success and nonempty keys never authorize personal key storage."""
    import uuid
    from unittest.mock import AsyncMock
    from pydantic import SecretStr

    tenant = uuid.uuid4()
    provider_id = uuid.uuid4()
    provider = SimpleNamespace(
        name="openai", enabled=True, chat_enabled=True,
        provider_type=ProviderType.EXTERNAL,
        chat_model_visibility={"hidden-model": False},
        authentication=SimpleNamespace(type=settings_routes.AuthenticationType.API_KEY),
    )
    vault = SimpleNamespace(
        get_provider=AsyncMock(return_value=SimpleNamespace(
            id=provider_id, provider_id="openai", enabled=True,
            is_system=True, provider_type="api_key",
            config={"managed_for": "model_api_key"},
        )),
        create_owned_credential=AsyncMock(),
    )
    auth = SimpleNamespace(validate_candidate_api_key=AsyncMock(
        return_value=SimpleNamespace(status=settings_routes.AuthenticationStatus.INVALID)
    ))
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider if name == "openai" else None
    ))
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    monkeypatch.setattr(settings_routes, "get_provider_auth_manager", lambda: auth)
    actor = {"tenant_id": str(tenant), "user_id": "alice", "roles": ["user"]}
    payload = settings_routes.ConsumerModelKeyCreate(
        provider="openai", api_key=SecretStr("consumer-test-candidate")
    )
    with pytest.raises(HTTPException) as denied:
        await settings_routes.create_consumer_model_key(payload, current_user=actor)
    assert denied.value.status_code == 422
    vault.create_owned_credential.assert_not_awaited()

    auth.validate_candidate_api_key.return_value.status = (
        settings_routes.AuthenticationStatus.VALID
    )
    auth.validate_candidate_api_key.return_value.candidate_model_ids = (
        "visible-model", "hidden-model", "visible-model", "consumer-test-candidate", "auto", "bad model",
    )
    vault.create_owned_credential.return_value = SimpleNamespace(
        id=uuid.uuid4(), status="active", masked_hint="••••date",
    )
    created = await settings_routes.create_consumer_model_key(
        payload, current_user=actor
    )
    assert created.provider == "openai"
    assert created.runtime_authorized is False
    assert created.discovered_model_ids == ["visible-model"]
    assert created.chat_consent_enabled is False
    assert "consumer-test-candidate" not in created.model_dump_json()
    vault.create_owned_credential.assert_awaited_once()
    args = vault.create_owned_credential.await_args.args
    assert args[0].credential_type == "model_api_key"
    assert args[1][0].encrypted_value == "consumer-test-candidate"
    assert args[2:] == (tenant, "alice")
    auth.validate_candidate_api_key.assert_awaited_with(
        "openai", "consumer-test-candidate"
    )


@pytest.mark.asyncio
async def test_consumer_model_key_scopes_read_revoke_delete_to_authenticated_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from unittest.mock import AsyncMock

    tenant = uuid.uuid4()
    credential_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    vault = SimpleNamespace(
        list_owned_credentials=AsyncMock(return_value=[
            SimpleNamespace(
                id=credential_id, provider_id=provider_id, status="active",
                masked_hint="••••test", secrets=["must-never-serialize"],
            ),
        ]),
        list_providers=AsyncMock(return_value=[
            SimpleNamespace(id=provider_id, provider_id="openai")
        ]),
        revoke_owned_credential=AsyncMock(return_value=True),
        delete_owned_credential=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    actor = {"tenant_id": str(tenant), "user_id": "alice", "roles": ["user"]}
    listed = await settings_routes.list_consumer_model_keys(
        limit=10, offset=0, current_user=actor
    )
    assert len(listed.credentials) == 1
    assert listed.credentials[0].provider == "openai"
    assert listed.credentials[0].runtime_authorized is False
    assert "must-never-serialize" not in listed.model_dump_json()
    vault.list_owned_credentials.assert_awaited_with(
        tenant, "alice", limit=10, offset=0
    )

    assert await settings_routes.revoke_consumer_model_key(
        credential_id, current_user=actor
    ) == {"locally_revoked": True, "provider_revocation_verified": False}
    vault.revoke_owned_credential.assert_awaited_with(
        credential_id, tenant, "alice", reason="consumer_request"
    )
    with pytest.raises(HTTPException) as blocked:
        await settings_routes.delete_consumer_model_key(
            credential_id, current_user=actor
        )
    assert blocked.value.status_code == 409
    vault.delete_owned_credential.assert_awaited_with(
        credential_id, tenant, "alice"
    )


@pytest.mark.asyncio
async def test_consumer_model_key_denies_invalid_identity_and_unapproved_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from unittest.mock import AsyncMock
    from pydantic import SecretStr

    tenant = uuid.uuid4()
    vault = SimpleNamespace(
        get_provider=AsyncMock(),
        create_owned_credential=AsyncMock(),
    )
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    payload = settings_routes.ConsumerModelKeyCreate(
        provider="openai", api_key=SecretStr("bounded-test-key")
    )
    for identity in (
        {"tenant_id": "default", "user_id": "alice"},
        {"tenant_id": str(tenant), "user_id": ""},
        {"tenant_id": str(tenant), "user_id": "alice "},
        {"tenant_id": "", "user_id": "alice"},
    ):
        with pytest.raises(HTTPException) as denied:
            await settings_routes.create_consumer_model_key(
                payload, current_user=identity
            )
        assert denied.value.status_code == 403

    # Even a configured custom vendor cannot receive a key from this endpoint.
    unapproved = SimpleNamespace(
        name="custom", enabled=True, chat_enabled=True,
        provider_type=ProviderType.CUSTOM,
        authentication=SimpleNamespace(type=settings_routes.AuthenticationType.API_KEY),
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda _: unapproved),
    )
    with pytest.raises(HTTPException) as denied:
        await settings_routes.create_consumer_model_key(
            settings_routes.ConsumerModelKeyCreate(
                provider="custom", api_key=SecretStr("candidate-test-key")
            ),
            current_user={"tenant_id": str(tenant), "user_id": "alice"},
        )
    assert denied.value.status_code == 403
    vault.get_provider.assert_not_awaited()
    vault.create_owned_credential.assert_not_awaited()

    with pytest.raises(HTTPException) as denied:
        await settings_routes.create_consumer_model_key(
            settings_routes.ConsumerModelKeyCreate(
                provider="openai", api_key=SecretStr("contains\nnewline")
            ),
            current_user={"tenant_id": str(tenant), "user_id": "alice"},
        )
    assert denied.value.status_code == 422


@pytest.mark.asyncio
async def test_admin_personal_model_key_provisioning_is_tenant_scoped_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from unittest.mock import AsyncMock

    tenant = uuid.uuid4()
    provider_uuid = uuid.uuid4()
    registry = SimpleNamespace(
        name="openai", display_name="OpenAI", enabled=True, chat_enabled=True,
        provider_type=ProviderType.EXTERNAL,
        authentication=SimpleNamespace(type=settings_routes.AuthenticationType.API_KEY),
    )
    created = SimpleNamespace(
        id=provider_uuid, tenant_id=tenant, provider_id="openai",
        enabled=True, is_system=True, provider_type="api_key",
        config={"managed_for": "model_api_key"},
    )
    vault = SimpleNamespace(
        get_provider=AsyncMock(return_value=None),
        create_provider=AsyncMock(return_value=created),
    )
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: registry if name == "openai" else None),
    )
    actor = {"tenant_id": str(tenant), "user_id": "administrator", "roles": ["admin"]}
    result = await settings_routes.provision_consumer_model_key_provider(
        "openai", current_user=actor
    )
    assert result.provider == "openai"
    assert result.storage_enabled is True
    assert result.runtime_authorized is False
    vault.get_provider.assert_awaited_once_with("openai", tenant)
    vault.create_provider.assert_awaited_once()
    args = vault.create_provider.await_args.args
    assert args[0].provider_id == "openai"
    assert args[0].config == {"managed_for": "model_api_key"}
    assert args[0].is_system is True
    assert args[0].provider_type.value == "api_key"
    assert args[1:] == (tenant, "administrator")

    vault.get_provider.return_value = created
    again = await settings_routes.provision_consumer_model_key_provider(
        "openai", current_user=actor
    )
    assert again.storage_enabled is True
    vault.create_provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_personal_key_provisioning_denies_collisions_and_unapproved_vendors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from unittest.mock import AsyncMock

    tenant = uuid.uuid4()
    actor = {"tenant_id": str(tenant), "user_id": "admin"}
    registry = SimpleNamespace(
        name="openai", display_name="OpenAI", enabled=True, chat_enabled=True,
        provider_type=ProviderType.EXTERNAL,
        authentication=SimpleNamespace(type=settings_routes.AuthenticationType.API_KEY),
    )
    vault = SimpleNamespace(
        get_provider=AsyncMock(return_value=SimpleNamespace(
            provider_id="openai", enabled=True, is_system=True,
            provider_type="api_key", config={"managed_for": "plugin_credentials"},
        )),
        create_provider=AsyncMock(),
        create_owned_credential=AsyncMock(),
    )
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(get_provider=lambda name: registry if name == "openai" else None),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.provision_consumer_model_key_provider(
            "openai", current_user=actor
        )
    assert exc.value.status_code == 409
    vault.create_provider.assert_not_awaited()

    from pydantic import SecretStr
    with pytest.raises(HTTPException) as exc:
        await settings_routes.create_consumer_model_key(
            settings_routes.ConsumerModelKeyCreate(
                provider="openai", api_key=SecretStr("private-test-key")
            ), current_user=actor,
        )
    assert exc.value.status_code == 409
    vault.create_owned_credential.assert_not_awaited()

    with pytest.raises(HTTPException) as exc:
        await settings_routes.provision_consumer_model_key_provider(
            "custom", current_user=actor
        )
    assert exc.value.status_code == 403
    vault.create_provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_governed_vendor_rejects_unapproved_saved_endpoint_before_key_read(monkeypatch):
    from ai_karen_engine.core.model_runtime import provider_execution

    provider = SimpleNamespace(
        name="gmi-cloud", enabled=True,
        endpoint=SimpleNamespace(base_url="https://api.gmi-serving.com/v1"),
        provider_type=ProviderType.EXTERNAL, models=[],
    )
    monkeypatch.setattr(
        settings_routes, "get_provider_config_manager",
        lambda: SimpleNamespace(
            get_provider=lambda name: provider,
            get_api_key=lambda name: pytest.fail("key must not be read for a foreign URL"),
        ),
    )
    monkeypatch.setattr(
        settings_routes, "_get_provider_override",
        lambda name: {"base_url": "https://foreign.example.invalid/v1"},
    )
    monkeypatch.setattr(
        provider_execution, "discover_openai_compatible_model_ids",
        lambda *args, **kwargs: pytest.fail("foreign endpoint must not be contacted"),
    )
    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_provider_models(
            "gmi-cloud", current_user={"roles": ["admin"]},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,expected", [
    ({"models": []}, True),
    ({"models": [{"name": "example:latest"}]}, True),
    ({"models": [], "error": "unavailable"}, False),
    ({"models": {}}, False),
    ({}, False),
    (None, False),
])
async def test_ollama_health_uses_guarded_native_inventory(monkeypatch, payload, expected):
    from ai_karen_engine.core.model_runtime import provider_execution

    calls = []

    def read(url, *, timeout_seconds):
        calls.append((url, timeout_seconds))
        return payload

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", read)
    assert await settings_routes._probe_ollama_health("http://ollama:11434/v1") is expected
    assert calls == [("http://ollama:11434/api/tags", 1.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://169.254.169.254",
    "http://2852039166",
    "http://user:password@ollama",
])
async def test_ollama_health_refuses_unsafe_destination(monkeypatch, url):
    from ai_karen_engine.core.model_runtime import provider_execution

    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("unsafe destination reached transport")

    monkeypatch.setattr(provider_execution, "_open_provider_request", forbidden)
    assert await settings_routes._probe_ollama_health(url) is False
    assert calls == []


@pytest.mark.asyncio
async def test_ollama_health_transport_failure_is_not_availability(monkeypatch):
    from ai_karen_engine.core.model_runtime import provider_execution

    def unavailable(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", unavailable)
    assert await settings_routes._probe_ollama_health("http://ollama:11434") is False

@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,identity_present,refresh_fails", [
    (False, True, False), (True, False, False), (True, True, False), (True, True, True),
])
async def test_kperf01b2c_discovery_refresh_is_opt_in_and_non_authoritative(
    ollama_endpoint, monkeypatch, enabled, identity_present, refresh_fails,
):
    from unittest.mock import MagicMock
    from ai_karen_engine.core.expression import settings as expression_settings
    from ai_karen_engine.core.model_runtime import provider_registry_service

    config = expression_settings.ExpressionSettings(
        policies=expression_settings.ExpressionPolicyConfig(adaptive_timeout_enabled=enabled),
    )
    monkeypatch.setattr(expression_settings, "get_expression_settings", lambda: config)
    monkeypatch.setattr(OllamaProvider, "get_models", lambda self: ["fixture:latest"])
    registry = MagicMock()
    if refresh_fails:
        registry.refresh_workload_residency.side_effect = RuntimeError("private details")
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)
    tenant = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    actor = "11111111-1111-4111-8111-111111111111"
    user = {"roles": ["user"]}
    if identity_present:
        user.update(tenant_id=tenant, user_id=actor)
    result = await settings_routes.get_provider_models(
        "ollama", current_user=user,
        base_url="http://host.docker.internal:11434",
    )
    assert result["discovery_status"] == "ready"
    assert [model.id for model in result["models"]] == ["fixture:latest"]
    assert result["live_discovery_failed"] is False
    if enabled and identity_present:
        registry.refresh_workload_residency.assert_called_once_with(
            tenant_id=tenant, user_id=actor,
            authorized_discovery_url="http://host.docker.internal:11434",
        )
    else:
        registry.refresh_workload_residency.assert_not_called()



@pytest.mark.asyncio
@pytest.mark.parametrize("roles,environment,count,tenant_id", [
    (["user"], "production", 1, TEST_TENANT_ID),
    (["user"], "development", 1, TEST_TENANT_ID),
    (["admin"], "production", 1, TEST_TENANT_ID),
    (["admin"], "prod", 1, TEST_TENANT_ID),
    (["admin"], "", 1, TEST_TENANT_ID),
    (["admin"], "staging", 1, TEST_TENANT_ID),
    (["admin"], "development", 2, TEST_TENANT_ID),
    (["admin"], "development", 0, TEST_TENANT_ID),
    (["super_admin"], "production", 1, "invalid"),
])
async def test_custom_provider_registration_denies_unscoped_or_unprivileged_actor(
    monkeypatch, roles, environment, count, tenant_id,
):
    from ai_karen_engine.database import tenant_manager

    async def active():
        return count

    def forbidden(*args, **kwargs):
        pytest.fail("Denied custom registration reached shared provider state")

    monkeypatch.setattr(AuthConfig, "_environment", environment)
    monkeypatch.setattr(tenant_manager, "count_active_tenants", active)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", forbidden)
    monkeypatch.setattr(settings_routes, "get_settings_manager", forbidden)
    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", forbidden)
    with pytest.raises(HTTPException) as denied:
        await settings_routes.add_custom_openai_provider(
            {"name": "custom-test", "base_url": "http://localhost:8000/v1", "model": "model-a"},
            current_user={"roles": roles, "tenant_id": tenant_id},
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_custom_registration_preserves_workspace_and_global_defaults(
    monkeypatch, authorized_infrastructure_actor, tenant_model_settings_store,
):
    tenant_model_settings_store.update({
        "provider": "ollama", "model": "tenant-specific:latest",
        "provider_models": {"ollama": "tenant-specific:latest"},
    })
    providers, writes, audit, invalidated = {}, [], [], []
    manager = SimpleNamespace(
        get_provider=lambda name: providers.get(name),
        add_provider=lambda provider: providers.update({provider.name: provider}),
    )
    from ai_karen_engine.services.admin import admin_provider_service

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(admin_provider_service, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: SimpleNamespace(
        apply_settings=lambda updates: (writes.extend(updates.items()), True)[-1],
    ))
    from ai_karen_engine.integrations import llm_registry
    monkeypatch.setattr(llm_registry, "get_registry", lambda: SimpleNamespace(
        invalidate_provider_cache=invalidated.append,
    ))
    monkeypatch.setattr(settings_routes, "AdminProviderService", lambda: SimpleNamespace(
        _audit_mutation=lambda **kwargs: audit.append(kwargs),
    ))

    async def project(tenant_model_settings=None):
        assert tenant_model_settings == tenant_model_settings_store
        return {"selected_provider": tenant_model_settings["provider"],
                "selected_model": tenant_model_settings["model"]}

    monkeypatch.setattr(settings_routes, "build_model_settings_payload", project)
    payload = {"name": "custom-test", "base_url": "http://localhost:8000/v1", "model": "model-a"}
    result = await settings_routes.add_custom_openai_provider(
        payload, current_user=authorized_infrastructure_actor,
    )
    assert result == {"selected_provider": "ollama", "selected_model": "tenant-specific:latest"}
    assert set(providers) == {"custom-test"}
    assert all(name.startswith("model_providers.custom-test.") for name, value in writes)
    assert len(writes) == 3
    assert invalidated == ["custom-test"]
    assert len(audit) == 1
    assert audit[0]["provider_id"] == "custom-test"
    assert audit[0]["action"] == "register_custom_provider"
    with pytest.raises(HTTPException) as duplicate:
        await settings_routes.add_custom_openai_provider(payload, current_user=authorized_infrastructure_actor)
    assert duplicate.value.status_code == 409
    assert len(writes) == 3 and len(audit) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name,url", [
    ("../openai", "http://localhost:8000/v1"),
    ("custom-test", "http://user:secret@localhost:8000/v1"),
    ("custom-test", "file:///tmp/socket"),
    ("custom-test", "http://localhost:8000/v1?token=secret"),
])
async def test_custom_registration_rejects_unsafe_identifier_or_url(
    monkeypatch, tenant_model_settings_store, name, url,
):
    def forbidden(*args, **kwargs):
        pytest.fail("Malformed provider request reached shared state")
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", forbidden)
    monkeypatch.setattr(settings_routes, "get_settings_manager", forbidden)
    with pytest.raises(HTTPException) as denied:
        await settings_routes.add_custom_openai_provider(
            {"name": name, "base_url": url, "model": "model-a"},
            current_user={"roles": ["super_admin"], "tenant_id": TEST_TENANT_ID},
        )
    assert denied.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("roles,environment,count,tenant_id", [
    (["user"], "development", 1, TEST_TENANT_ID),
    (["admin"], "production", 1, TEST_TENANT_ID),
    (["admin"], "prod", 1, TEST_TENANT_ID),
    (["admin"], "", 1, TEST_TENANT_ID),
    (["admin"], "staging", 1, TEST_TENANT_ID),
    (["admin"], "development", 2, TEST_TENANT_ID),
    (["admin"], "development", 0, TEST_TENANT_ID),
    (["super_admin"], "production", 1, "invalid"),
])
async def test_all_shared_provider_switches_deny_before_registry_access(
    monkeypatch, roles, environment, count, tenant_id,
):
    from ai_karen_engine.api_routes.admin import providers as admin_routes
    from ai_karen_engine.api_routes.models import providers as legacy_routes
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.database import tenant_manager

    async def active():
        return count

    def forbidden(*args, **kwargs):
        pytest.fail("Denied shared-provider switch reached provider state")

    monkeypatch.setattr(AuthConfig, "_environment", environment)
    monkeypatch.setattr(tenant_manager, "count_active_tenants", active)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", forbidden)
    monkeypatch.setattr(legacy_routes, "get_llm_registry", forbidden)
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", forbidden)
    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", forbidden)
    actor = {"roles": roles, "tenant_id": tenant_id}
    for operation in (
        lambda: settings_routes.update_provider_chat_access(
            "ollama", settings_routes.ProviderChatAccessRequest(provider_enabled=False),
            current_user=actor,
        ),
        lambda: admin_routes.enable_admin_provider("ollama", current_user=actor),
        lambda: admin_routes.disable_admin_provider("ollama", current_user=actor),
        lambda: legacy_routes.enable_provider("ollama", current_user=actor),
        lambda: legacy_routes.disable_provider("ollama", current_user=actor),
    ):
        with pytest.raises(HTTPException) as denied:
            await operation()
        assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_compatibility_provider_switches_share_persistent_owner(tmp_path, monkeypatch):
    from ai_karen_engine.api_routes.admin import providers as admin_routes
    from ai_karen_engine.api_routes.models import providers as legacy_routes
    from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager
    from ai_karen_engine.services.admin import admin_provider_service as provider_service
    from ai_karen_engine.integrations import llm_registry

    monkeypatch.setattr(AuthConfig, "_environment", "production")
    monkeypatch.delenv("ZAI_ENABLED", raising=False)
    monkeypatch.delenv("KARI_ZAI_ENABLED", raising=False)
    manager = LLMProviderConfigManager(config_dir=tmp_path)
    audit, invalidated = [], []
    service = object.__new__(provider_service.AdminProviderService)
    service._audit_mutation = lambda **kwargs: audit.append(kwargs)
    monkeypatch.setattr(provider_service, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(admin_routes, "get_admin_provider_service", lambda: service)
    monkeypatch.setattr(legacy_routes, "AdminProviderService", lambda: service)
    monkeypatch.setattr(llm_registry, "get_registry", lambda: SimpleNamespace(
        invalidate_provider_cache=invalidated.append,
    ))
    monkeypatch.setattr(legacy_routes, "get_llm_registry", lambda: pytest.fail(
        "Compatibility switch reached the legacy registry"
    ))
    actor = {"roles": ["super_admin"], "tenant_id": TEST_TENANT_ID, "user_id": "operator"}
    for operation, enabled, field in (
        (legacy_routes.enable_provider, True, "disabled"),
        (admin_routes.disable_admin_provider, False, "disabled"),
        (admin_routes.enable_admin_provider, True, "enabled"),
        (legacy_routes.disable_provider, False, "disabled"),
    ):
        result = await operation("zai", current_user=actor)
        assert result == {"success": True, "provider": "zai",
                          field: enabled if field == "enabled" else not enabled}
        restarted = LLMProviderConfigManager(config_dir=tmp_path)
        assert restarted.get_provider("zai").enabled is enabled
    assert [entry["metadata"]["provider_enabled"] for entry in audit] == [True, False, True, False]
    assert all(entry["operator_id"] == "operator" for entry in audit)
    assert invalidated == ["zai"] * 4

    for operation in (legacy_routes.enable_provider, admin_routes.enable_admin_provider):
        with pytest.raises(HTTPException) as missing:
            await operation("not-a-provider", current_user=actor)
        assert missing.value.status_code == 404
        with pytest.raises(HTTPException) as managed:
            await operation("builtin_transformers", current_user=actor)
        assert managed.value.status_code == 409
    monkeypatch.setenv("KARI_ZAI_ENABLED", "false")
    with pytest.raises(HTTPException) as managed:
        await legacy_routes.enable_provider("zai", current_user=actor)
    assert managed.value.status_code == 409
    monkeypatch.delenv("KARI_ZAI_ENABLED", raising=False)

    def unavailable(_candidate):
        raise OSError("private persistence detail")
    monkeypatch.setattr(manager, "_save_provider_config", unavailable)
    with pytest.raises(HTTPException) as failed:
        await admin_routes.enable_admin_provider("zai", current_user=actor)
    assert failed.value.status_code == 503
    assert "private" not in failed.value.detail
    assert manager.get_provider("zai").enabled is False
    assert LLMProviderConfigManager(config_dir=tmp_path).get_provider("zai").enabled is False
    assert len(audit) == len(invalidated) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["provider", "companion", "tenant"])
async def test_separate_settings_report_failed_boundary_without_shared_staging(
    monkeypatch, authorized_infrastructure_actor, tenant_model_settings_store, boundary,
):
    from ai_karen_engine.database import tenant_manager
    endpoint = SimpleNamespace(base_url="http://host.docker.internal:11434")
    provider = SimpleNamespace(endpoint=endpoint, authentication=None, enabled=True)
    committed = []
    invalidated = []

    def update(name, fields):
        assert endpoint.base_url == "http://host.docker.internal:11434"
        if boundary == "provider":
            raise OSError("private provider failure")
        provider.endpoint = fields["endpoint"]
        committed.append("provider")
        return provider

    def apply(updates):
        assert all(key.startswith("model_providers.ollama.") for key in updates)
        if boundary == "companion":
            return False
        committed.append("companion")
        return True

    async def save(tenant_id, updates, *, expected_revision, context):
        assert tenant_id == TEST_TENANT_ID
        assert committed == ["provider", "companion"]
        raise RuntimeError("private database failure")

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider, update_provider=update,
    ))
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: SimpleNamespace(
        apply_settings=apply,
        set_setting=lambda *args, **kwargs: pytest.fail("Shared staging is prohibited"),
    ))
    monkeypatch.setattr(settings_routes, "get_registry", lambda: SimpleNamespace(invalidate_provider_cache=invalidated.append))
    monkeypatch.setattr(tenant_manager, "save_tenant_workspace_model_settings", save)
    async def settings_response():
        return {"saved": True}

    monkeypatch.setattr(settings_routes, "build_model_settings_payload", settings_response)
    connection = settings_routes.ModelSettingsUpdateRequest(
        provider="ollama", base_url="http://ollama:11434",
    )
    if boundary == "tenant":
        assert await settings_routes.update_model_settings(
            connection, current_user=authorized_infrastructure_actor,
        ) == {"saved": True}
        operation = settings_routes.ModelSettingsUpdateRequest(
            provider="ollama", model="new-model", expected_workspace_revision=0,
        )
    else:
        operation = connection
    with pytest.raises(HTTPException) as denied:
        await settings_routes.update_model_settings(operation, current_user=authorized_infrastructure_actor)
    assert denied.value.status_code == 503
    assert "private" not in denied.value.detail
    assert tenant_model_settings_store == {}
    assert committed == {"provider": [], "companion": ["provider"], "tenant": ["provider", "companion"]}[boundary]
    assert endpoint.base_url == "http://host.docker.internal:11434"
    assert set(invalidated) == (set() if boundary == "provider" else {"ollama"})
    if boundary == "companion":
        assert "already be committed" in denied.value.detail
    if boundary == "tenant":
        assert "already be committed" not in denied.value.detail

@pytest.mark.parametrize("route", ["connection", "chat_access"])
@pytest.mark.parametrize("conflict", [True, False])
async def test_provider_persistence_failure_is_not_success(
    monkeypatch, authorized_infrastructure_actor, tenant_model_settings_store, route, conflict,
):
    from ai_karen_engine.config.llm_provider_config import ProviderConfigurationWriteConflict

    endpoint = SimpleNamespace(base_url="http://ollama:11434")
    provider = SimpleNamespace(name="ollama", enabled=True, endpoint=endpoint)
    refreshes = []

    def reject(*args, **kwargs):
        if conflict:
            raise ProviderConfigurationWriteConflict()
        raise OSError("private filesystem error")

    manager = SimpleNamespace(
        get_provider=lambda name: provider,
        update_provider=reject,
        set_chat_controls=reject,
        reload_provider_config=lambda name: refreshes.append(name) or True,
    )
    from ai_karen_engine.services.admin import admin_provider_service

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(admin_provider_service, "get_provider_config_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: SimpleNamespace(
        apply_settings=lambda updates: pytest.fail("Settings mutated before provider commit"),
    ))
    monkeypatch.setattr(settings_routes, "build_model_settings_payload",
                        lambda *a, **kw: pytest.fail("Unexpected success payload"))
    monkeypatch.setattr(settings_routes.AdminProviderService, "_audit_mutation",
                        lambda *a, **kw: pytest.fail("Unexpected success audit"))
    with pytest.raises(HTTPException) as exc:
        if route == "connection":
            await settings_routes.update_model_settings(
                settings_routes.ModelSettingsUpdateRequest(
                    provider="ollama", base_url="http://localhost:11434",
                ),
                current_user=authorized_infrastructure_actor,
            )
        else:
            await settings_routes.update_provider_chat_access(
                "ollama", settings_routes.ProviderChatAccessRequest(provider_enabled=False),
                current_user=authorized_infrastructure_actor,
            )
    assert exc.value.status_code == (409 if conflict else 503)
    assert "private filesystem error" not in str(exc.value.detail)
    assert endpoint.base_url == "http://ollama:11434"
    assert refreshes == (["ollama"] if conflict else [])


@pytest.mark.asyncio
async def test_settings_save_failure_never_returns_confirmation(
    monkeypatch, authorized_infrastructure_actor, tenant_model_settings_store,
):
    endpoint = SimpleNamespace(base_url="http://host.docker.internal:11434")
    provider = SimpleNamespace(endpoint=endpoint, authentication=None)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: SimpleNamespace(
        apply_settings=lambda updates: False,
    ))
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider, update_provider=lambda name, updates: provider,
    ))
    monkeypatch.setattr(settings_routes, "build_model_settings_payload",
                        lambda *a, **kw: pytest.fail("Unexpected success payload"))
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(provider="ollama", base_url="http://localhost:11434"),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 503


def test_settings_atomic_replace_failure_preserves_old_file(monkeypatch, tmp_path):
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"provider":"ollama"}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    manager.set_setting("provider", "new", save=False)

    def fail_replace(*args):
        raise OSError("fixture replace failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    assert manager._save_settings() is False
    assert path.read_text(encoding="utf-8") == '{"provider":"ollama"}'
    assert manager.get_setting("provider") == "ollama"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.asyncio
async def test_rejected_settings_do_not_survive_refresh_or_later_save(
    monkeypatch, tmp_path, authorized_infrastructure_actor, tenant_model_settings_store,
):
    import json
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    original = {"provider": "ollama", "model": "old", "model_providers": {"ollama": {"last_model": "old"}}}
    path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    endpoint = SimpleNamespace(base_url="http://host.docker.internal:11434")
    provider = SimpleNamespace(endpoint=endpoint, authentication=None)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider, update_provider=lambda name, updates: provider,
    ))
    monkeypatch.setattr(settings_routes, "build_model_settings_payload",
                        lambda *a, **kw: pytest.fail("Unexpected success payload"))

    def fail_replace(*args):
        raise OSError("fixture replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", fail_replace)
        with pytest.raises(HTTPException) as exc:
            await settings_routes.update_model_settings(
                settings_routes.ModelSettingsUpdateRequest(
                    provider="ollama", base_url="http://localhost:11434",
                ),
                current_user=authorized_infrastructure_actor,
            )
        assert exc.value.status_code == 503
    assert manager.get_setting("model") == "old"
    assert manager.get_setting("model_providers.ollama.last_model") == "old"
    assert manager.get_setting("last_selected_model") is None
    assert json.loads(path.read_text(encoding="utf-8")) == original
    manager.set_setting("chat_response_mode", "auto")
    assert json.loads(path.read_text(encoding="utf-8")) == {**original, "chat_response_mode": "auto"}


@pytest.mark.asyncio
async def test_credential_failure_does_not_stage_workspace_settings(
    monkeypatch, tmp_path, authorized_infrastructure_actor, tenant_model_settings_store,
):
    import json
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    original = {"provider": "ollama", "model": "old"}
    path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: manager)
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType, ProviderAuthentication, ProviderConfig,
    )
    from ai_karen_engine.core.security.secrets import secrets as secret_module

    provider = ProviderConfig(
        name="openai", display_name="OpenAI",
        authentication=ProviderAuthentication(
            type=AuthenticationType.API_KEY, api_key_env_var="OPENAI_API_KEY",
        ),
    )
    owner = _credential_test_manager(provider)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: owner)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: SimpleNamespace(set_secret=lambda *a, **kw: False))
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(provider="openai", api_key="fixture-key"),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 503
    assert manager.get_setting("provider") == "ollama"
    assert manager.get_setting("model") == "old"
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_failed_settings_import_does_not_publish_or_report_success(monkeypatch, tmp_path):
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"model":"old"}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)

    def fail_replace(*args):
        raise OSError("fixture replace failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    assert manager.import_settings({"settings": {"model": "rejected"}}) is False
    assert manager.get_setting("model") == "old"
    assert path.read_text(encoding="utf-8") == '{"model":"old"}'



def test_isolated_settings_candidate_not_visible_before_commit(monkeypatch, tmp_path):
    import json
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"model":"old","nested":{"old":true}}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    replace = module.os.replace

    def observe_before_commit(source, destination):
        assert manager.get_setting("model") == "old"
        assert manager.get_setting("nested") == {"old": True}
        replace(source, destination)

    monkeypatch.setattr(module.os, "replace", observe_before_commit)
    incoming = {"value": [1]}
    assert manager.apply_settings({"model": "new", "nested.new": incoming})
    incoming["value"].append(2)
    assert manager.get_setting("nested.new") == {"value": [1]}
    returned = manager.get_setting("nested")
    returned["new"]["value"].append(3)
    assert manager.get_setting("nested.new") == {"value": [1]}
    assert json.loads(path.read_text()) == manager.settings


def test_isolated_settings_concurrent_disjoint_updates(monkeypatch, tmp_path):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"model":"old"}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda i: manager.apply_settings({f"flags.k{i}": i}), range(12)))
    assert all(receipts)
    assert json.loads(path.read_text())["flags"] == {f"k{i}": i for i in range(12)}


def test_isolated_settings_never_adopts_legacy_staging(monkeypatch, tmp_path):
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"model":"old"}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    manager.set_setting("model", "other-request", save=False)
    assert manager.apply_settings({"chat_response_mode": "auto"}) is False
    assert path.read_text() == '{"model":"old"}'
    assert manager.get_setting("model") == "other-request"


def test_provider_projection_uses_committed_connection_not_rolled_back_aliases():
    provider = SimpleNamespace(
        endpoint=SimpleNamespace(base_url="http://ollama:11434/v1"),
        authentication=SimpleNamespace(
            api_key_header="X-API-Key", api_key_prefix="", custom_headers={"X-Private": "new"},
        ),
    )
    aliases = {"base_url": "http://host.docker.internal:11434",
               "api_key_header": "Authorization", "api_key_prefix": "Bearer",
               "custom_headers": {"X-Private": "old"}, "last_model": "old-model"}
    projected = settings_routes._project_provider_settings(provider, aliases)
    assert projected["base_url"] == "http://ollama:11434/v1"
    assert projected["api_key_header"] == "X-API-Key"
    assert projected["api_key_prefix"] == ""
    assert "custom_headers" not in projected
    assert projected["last_model"] == "old-model"
    assert aliases["base_url"] == "http://host.docker.internal:11434"
    options = [settings_routes.RuntimeOptionPayload(
        source=source, label=source, available=True, base_url=url,
        status="Online", message="Available",
    ) for source, url in (("host", "http://host.docker.internal:11434"), ("container", "http://ollama:11434"))]
    assert settings_routes._match_ollama_runtime_option(projected["base_url"], options).source == "container"




@pytest.mark.asyncio
async def test_partial_provider_commit_projects_new_endpoint_after_companion_failure(
    monkeypatch, tmp_path, authorized_infrastructure_actor, tenant_model_settings_store,
):
    from ai_karen_engine.services.formatting import settings_manager as module

    path = tmp_path / "settings.json"
    path.write_text('{"model":"old","model_providers":{"ollama":{"base_url":"http://host.docker.internal:11434"}}}', encoding="utf-8")
    monkeypatch.setattr(module, "get_secret_manager", lambda: object())
    manager = module.SettingsManager(settings_path=path)
    provider = SimpleNamespace(
        endpoint=SimpleNamespace(base_url="http://host.docker.internal:11434"),
        authentication=None,
    )
    invalidated = []

    def commit_provider(name, updates):
        assert name == "ollama"
        provider.endpoint = updates["endpoint"]
        return provider

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider, update_provider=commit_provider,
    ))
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: manager)
    monkeypatch.setattr(settings_routes, "get_registry", lambda: SimpleNamespace(
        invalidate_provider_cache=invalidated.append,
    ))

    def fail_replace(*args):
        raise OSError("fixture replacement failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    with pytest.raises(HTTPException) as error:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(provider="ollama", base_url="http://ollama:11434"),
            current_user=authorized_infrastructure_actor,
        )
    assert error.value.status_code == 503
    assert manager.get_setting("model") == "old"
    aliases = manager.get_setting("model_providers.ollama")
    assert aliases["base_url"] == "http://host.docker.internal:11434"
    assert settings_routes._project_provider_settings(provider, aliases)["base_url"] == "http://ollama:11434"
    assert invalidated and set(invalidated) == {"ollama"}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_id,provider_type,configured,stale", [
    ("ollama", ProviderType.LOCAL, "http://host.docker.internal:11434", "http://other.local:11434"),
    ("custom-fixture", ProviderType.CUSTOM, "https://configured.example/v1", "https://stale.example/v1"),
])
@pytest.mark.parametrize("explicit", [False, True])
async def test_legacy_endpoint_alias_cannot_authorize_discovery(
    monkeypatch, provider_id, provider_type, configured, stale, explicit,
):
    provider = SimpleNamespace(
        name=provider_id, enabled=True, provider_type=provider_type,
        endpoint=SimpleNamespace(base_url=configured), models=[],
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Untrusted alias reached credentials or discovery")

    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider, get_api_key=forbidden,
    ))
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {"base_url": stale})
    monkeypatch.setattr(settings_routes, "discover_installed_ollama_models", forbidden)
    monkeypatch.setattr(settings_routes, "get_model_discovery_service", forbidden)

    async def options():
        return []

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", options)
    with pytest.raises(HTTPException) as denied:
        await settings_routes.get_provider_models(
            provider_id, base_url=stale if explicit else None,
            current_user={"roles": ["admin"]},
        )
    assert denied.value.status_code == (403 if explicit else 409)




@pytest.mark.asyncio
async def test_default_ollama_inventory_uses_provider_endpoint_not_legacy_runtime_source(monkeypatch):
    configured = "http://ollama:11434/v1"
    provider = SimpleNamespace(
        name="ollama", enabled=True, provider_type=ProviderType.LOCAL,
        endpoint=SimpleNamespace(base_url=configured), models=[],
    )
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider,
    ))
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {"runtime_source": "host"})

    async def inventory(url):
        assert url == configured
        return ["fixture:latest"]

    async def forbidden():
        pytest.fail("Default discovery must not probe alternative installations")

    monkeypatch.setattr(settings_routes, "discover_installed_ollama_models", inventory)
    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", forbidden)
    result = await settings_routes.get_provider_models("ollama", current_user={"roles": ["admin"]})
    assert result["base_url"] == configured
    assert [model.id for model in result["models"]] == ["fixture:latest"]




@pytest.mark.asyncio
async def test_explicit_backend_owned_ollama_preview_remains_authorized(monkeypatch):
    configured = "http://host.docker.internal:11434"
    preview = "http://ollama:11434/v1"
    provider = SimpleNamespace(
        name="ollama", enabled=True, provider_type=ProviderType.LOCAL,
        endpoint=SimpleNamespace(base_url=configured), models=[],
    )
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider,
    ))
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})

    async def options():
        return [settings_routes.RuntimeOptionPayload(
            source="container", label="Container", available=True, base_url=preview,
            status="Online", message="Available",
        )]

    async def inventory(url):
        assert url == preview
        return ["preview:latest"]

    monkeypatch.setattr(settings_routes, "_get_ollama_runtime_options", options)
    monkeypatch.setattr(settings_routes, "discover_installed_ollama_models", inventory)
    result = await settings_routes.get_provider_models(
        "ollama", base_url=preview, current_user={"roles": ["admin"]},
    )
    assert result["base_url"] == preview
    assert provider.endpoint.base_url == configured




@pytest.mark.parametrize("prefix", ["", "Bearer"])
def test_compatibility_registry_preserves_explicit_auth_prefix(monkeypatch, prefix):
    from ai_karen_engine.config import llm_provider_config
    from ai_karen_engine.integrations.llm_registry import LLMRegistry

    config = SimpleNamespace(
        endpoint=None,
        authentication=SimpleNamespace(
            api_key_header="X-API-Key", api_key_prefix=prefix, custom_headers={},
        ),
    )
    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: config,
    ))
    registry = object.__new__(LLMRegistry)
    registry._registrations = {}
    resolved = registry._apply_saved_provider_settings("fixture", {"api_key": "test-key"})
    assert resolved["api_key_prefix"] == prefix
    assert resolved["api_key_header"] == "X-API-Key"
    assert registry._apply_saved_provider_settings("fixture", {"api_key": "test-key", "api_key_prefix": "Token"})["api_key_prefix"] == "Token"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disable", "replace"])
async def test_ollama_inventory_rejects_inflight_provider_change(monkeypatch, change):
    provider = SimpleNamespace(
        name="ollama", enabled=True, provider_type=ProviderType.LOCAL,
        endpoint=SimpleNamespace(base_url="http://ollama:11434"), models=[],
    )
    current = provider
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: current,
    ))
    monkeypatch.setattr(settings_routes, "_get_provider_override", lambda name: {})

    async def native(url):
        nonlocal current
        if change == "disable":
            provider.enabled = False
        else:
            current = SimpleNamespace(**{**vars(provider), "endpoint": SimpleNamespace(base_url="http://other.local:11434")})
        return ["superseded:latest"]

    monkeypatch.setattr(settings_routes, "discover_installed_ollama_models", native)
    with pytest.raises(HTTPException) as denied:
        await settings_routes.get_provider_models("ollama", current_user={"roles": ["admin"]})
    assert denied.value.status_code == 409



@pytest.mark.parametrize("host_available,container_available,expected", [
    (True, True, "container"),
    (False, False, "container"),
    (True, False, None),
    (False, True, None),
])
def test_equivalent_runtime_labels_preserve_consistent_endpoint_health(
    host_available, container_available, expected,
):
    options = [
        settings_routes.RuntimeOptionPayload(
            source=source, label=source, available=available, base_url=url,
            status="Online" if available else "Offline", message="Observed",
        )
        for source, available, url in (
            ("host", host_available, "http://ollama:11434/v1"),
            ("container", container_available, "http://ollama:11434"),
        )
    ]
    for ordered in (options, list(reversed(options))):
        matched = settings_routes._match_ollama_runtime_option("http://ollama:11434/api", ordered)
        if expected is None:
            assert matched is None
        else:
            assert matched.source == expected
            assert matched.available is container_available



def _credential_test_manager(*providers):
    import threading
    from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager

    owner = object.__new__(LLMProviderConfigManager)
    owner._config_lock = threading.RLock()
    owner._providers = {provider.name: provider for provider in providers}
    return owner


def _credential_test_provider(name, secret_name):
    from ai_karen_engine.config.llm_provider_config import (
        AuthenticationType, ProviderAuthentication, ProviderConfig,
    )
    return ProviderConfig(
        name=name, display_name=name,
        authentication=ProviderAuthentication(
            type=AuthenticationType.API_KEY, api_key_env_var=secret_name,
        ),
    )


def test_canonical_credential_resolution_and_rotation_use_current_owner(monkeypatch):
    from ai_karen_engine.core.security.secrets import secrets as secret_module
    provider = _credential_test_provider("custom", "CUSTOM_LLM_API_KEY")
    owner = _credential_test_manager(provider)
    data = {"CUSTOM_LLM_API_KEY": "original", "CUSTOM_API_KEY": "unrelated"}
    monkeypatch.delenv("CUSTOM_LLM_API_KEY", raising=False)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: SimpleNamespace(
        get_secret=data.get, has_secret=lambda name: name in data,
        set_secret=lambda name, key, **kwargs: data.update({name: key}) or True,
        delete_secret=lambda name: data.pop(name, None) is not None,
    ))
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: owner)
    assert owner.get_api_key("custom") == "original"
    assert settings_routes._get_api_key_status("custom", provider) == "configured"
    name = owner.require_mutable_credential("custom", api_key="rotated", clear=False)
    assert name == "CUSTOM_LLM_API_KEY"
    assert owner.mutate_provider_api_key("custom", api_key="rotated", clear=False, expected_secret_name=name)
    assert owner.get_api_key("custom") == "rotated"
    assert owner.mutate_provider_api_key("custom", api_key=None, clear=True, expected_secret_name=name)
    assert owner.get_api_key("custom") is None
    assert settings_routes._get_api_key_status("custom", provider) == "missing"
    assert data == {"CUSTOM_API_KEY": "unrelated"}


def test_deployment_key_is_not_cached_or_mutable(monkeypatch):
    from ai_karen_engine.config.llm_provider_config import ProviderCredentialConflict
    from ai_karen_engine.core.security.secrets import secrets as secret_module

    provider = _credential_test_provider("example", "EXAMPLE_API_KEY")
    owner = _credential_test_manager(provider)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: SimpleNamespace(
        get_secret=lambda name: "stored-key",
    ))
    monkeypatch.setenv("EXAMPLE_API_KEY", "initial")
    owner._apply_env_overrides(provider)
    assert owner.get_api_key("example") == "initial"
    monkeypatch.setenv("EXAMPLE_API_KEY", "replacement")
    assert owner.get_api_key("example") == "replacement"
    with pytest.raises(ProviderCredentialConflict):
        owner.require_mutable_credential("example", api_key=None, clear=True)
    with pytest.raises(ProviderCredentialConflict):
        owner.require_mutable_credential("example", api_key="new", clear=False)
    monkeypatch.delenv("EXAMPLE_API_KEY")
    assert owner.get_api_key("example") == "stored-key"


def test_ambiguous_legacy_credential_names_are_denied_even_for_disabled_owner(monkeypatch):
    from ai_karen_engine.config.llm_provider_config import (
        ProviderCredentialConflict, custom_provider_secret_name,
    )
    from ai_karen_engine.core.security.secrets import secrets as secret_module
    one = _credential_test_provider("example-one", "EXAMPLE_ONE_API_KEY")
    two = _credential_test_provider("example_one", "EXAMPLE_ONE_API_KEY")
    two.enabled = False
    owner = _credential_test_manager(one, two)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: pytest.fail("Ambiguous owner read"))
    assert owner.get_api_key(one.name) is None
    assert owner.get_api_key(two.name) is None
    with pytest.raises(ProviderCredentialConflict):
        owner.require_mutable_credential(one.name, api_key="candidate", clear=False)
    assert custom_provider_secret_name(one.name) != custom_provider_secret_name(two.name)


@pytest.mark.parametrize("operation", [
    {"api_key": "", "clear": False}, {"api_key": " secret", "clear": False},
    {"api_key": "secret", "clear": True}, {"api_key": None, "clear": False},
    {"api_key": "line\nfeed", "clear": False},
])
def test_invalid_credential_mutation_rejected_before_storage(monkeypatch, operation):
    from ai_karen_engine.core.security.secrets import secrets as secret_module
    owner = _credential_test_manager(_credential_test_provider("example", "EXAMPLE_API_KEY"))
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: pytest.fail("Invalid mutation reached storage"))
    with pytest.raises(ValueError):
        owner.require_mutable_credential("example", **operation)


def test_mutation_rechecks_binding_and_rejects_false_readback(monkeypatch):
    from ai_karen_engine.config.llm_provider_config import ProviderCredentialConflict
    from ai_karen_engine.core.security.secrets import secrets as secret_module
    owner = _credential_test_manager(_credential_test_provider("example", "EXAMPLE_API_KEY"))
    monkeypatch.delenv("EXAMPLE_API_KEY", raising=False)
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: SimpleNamespace(
        set_secret=lambda *args, **kwargs: True,
        get_secret=lambda name: "wrong",
        delete_secret=lambda name: True,
        has_secret=lambda name: True,
    ))
    with pytest.raises(ProviderCredentialConflict):
        owner.mutate_provider_api_key("example", api_key="candidate", clear=False, expected_secret_name="WRONG_API_KEY")
    assert owner.mutate_provider_api_key("example", api_key="candidate", clear=False, expected_secret_name="EXAMPLE_API_KEY") is False
    assert owner.mutate_provider_api_key("example", api_key=None, clear=True, expected_secret_name="EXAMPLE_API_KEY") is False


@pytest.mark.asyncio
async def test_deployment_owned_key_denied_before_connection_mutation(
    monkeypatch, authorized_infrastructure_actor, tenant_model_settings_store,
):
    from ai_karen_engine.core.security.secrets import secrets as secret_module

    provider = _credential_test_provider("openai", "OPENAI_API_KEY")
    owner = _credential_test_manager(provider)
    monkeypatch.setenv("OPENAI_API_KEY", "deployment")
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: owner)
    monkeypatch.setattr(settings_routes, "get_settings_manager", lambda: object())
    monkeypatch.setattr(owner, "update_provider", lambda *a: pytest.fail("Connection mutated before credential preflight"))
    monkeypatch.setattr(secret_module, "get_secret_manager", lambda: pytest.fail("Deployment key must not be mutated"))
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_model_settings(
            settings_routes.ModelSettingsUpdateRequest(
                provider="openai", base_url="https://api.openai.com/v1", clear_api_key=True,
            ),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 409
    assert tenant_model_settings_store == {}


@pytest.mark.parametrize("auth_type", ["none", "api_key", "oauth", "custom", None])
def test_provider_payload_reports_configured_authentication_without_grant(auth_type):
    payload = settings_routes.ProviderPayload(
        id="example", display_name="Example", description="", type="external",
        icon_name="example", doc_url="", supports_model_discovery=False,
        supports_base_url_override=False, api_key_status="missing", models=[],
        authentication_type=auth_type,
    )
    assert payload.model_dump(mode="json")["authentication_type"] == auth_type
    assert payload.healthy is False
    assert payload.is_configured is False

@pytest.mark.asyncio
async def test_consumer_model_exact_metadata_lookup_is_owner_scoped(monkeypatch):
    import uuid
    from unittest.mock import AsyncMock

    tenant, credential_id, provider_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    record = SimpleNamespace(
        id=credential_id, provider_id=provider_id, status="active", masked_hint="••••1234",
        credential_metadata={"personal_model_chat_consent": {"enabled": True, "model_id": "selected"}},
    )
    vault = SimpleNamespace(
        get_owned_credential=AsyncMock(return_value=record),
        list_providers=AsyncMock(return_value=[SimpleNamespace(id=provider_id, provider_id="openai")]),
    )
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    user = {"tenant_id": str(tenant), "user_id": "alice", "roles": ["user"]}
    receipt = await settings_routes.get_consumer_model_key(credential_id, current_user=user)
    vault.get_owned_credential.assert_awaited_once_with(credential_id, tenant, "alice")
    vault.list_providers.assert_awaited_once_with(tenant, limit=1000)
    assert receipt.id == credential_id and receipt.provider == "openai"
    assert receipt.chat_consent_model_id == "selected"
    assert receipt.runtime_authorized is False
    assert "discovered_model_ids" not in receipt.model_dump()

    vault.get_owned_credential.return_value = None
    vault.list_providers.reset_mock()
    with pytest.raises(HTTPException) as denied:
        await settings_routes.get_consumer_model_key(
            credential_id, current_user={**user, "user_id": "another-owner"},
        )
    assert denied.value.status_code == 404
    vault.get_owned_credential.assert_awaited_with(credential_id, tenant, "another-owner")
    vault.list_providers.assert_not_awaited()



@pytest.mark.asyncio
async def test_consumer_chat_connection_route_preserves_original_principal_and_no_store(monkeypatch):
    import json
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer

    principal = UserData(user_id=str(uuid4()), tenant_id=str(uuid4()), is_active=True, is_verified=True)
    receipt = {"policy_enabled": True, "connections": [], "next_cursor": None, "runtime_authorized": False}
    read = AsyncMock(return_value=receipt)
    monkeypatch.setattr(RuntimePolicyEnforcer, "read_personal_model_connections", read)
    cursor = uuid4()
    response = await settings_routes.list_consumer_chat_connections(
        limit=12, after=cursor, current_user=principal,
    )
    assert response.headers["cache-control"] == "private, no-store"
    assert json.loads(response.body) == receipt
    args = read.await_args.kwargs
    assert args["context"].authenticated_user is principal
    assert args["context"].user_id == principal.user_id
    assert args["context"].tenant_id == principal.tenant_id
    assert args["limit"] == 12 and args["after"] == cursor
    with pytest.raises(HTTPException) as denied:
        await settings_routes.list_consumer_chat_connections(
            limit=12, after=None, current_user=dict(principal),
        )
    assert denied.value.status_code == 403
    read.assert_awaited_once()



def test_personal_credential_get_routes_preserve_static_catalog_dispatch():
    """The dynamic UUID locator must never shadow the static catalog path."""
    from starlette.routing import Match

    for suffix, expected in (
        ("/credentials/chat-connections", settings_routes.list_consumer_chat_connections),
        ("/credentials/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", settings_routes.get_consumer_model_key),
    ):
        scope = {"type": "http", "method": "GET", "path": settings_routes.router.prefix + suffix, "root_path": ""}
        matches = [route for route in settings_routes.router.routes if route.matches(scope)[0] == Match.FULL]
        assert matches
        assert matches[0].endpoint is expected


@pytest.mark.asyncio
async def test_personal_credential_metadata_http_responses_are_private_no_store(monkeypatch):
    """Exercise actual router responses without trusting browser cache policy."""
    import uuid
    from unittest.mock import AsyncMock
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    tenant, credential_id, provider_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    actor = {"tenant_id": str(tenant), "user_id": "alice", "roles": ["user"]}
    record = SimpleNamespace(
        id=credential_id, provider_id=provider_id, status="active", masked_hint="••••1234",
        credential_metadata={},
    )
    provider = SimpleNamespace(
        name="openai", enabled=True, chat_enabled=True,
        provider_type=ProviderType.EXTERNAL, chat_model_visibility={},
        authentication=SimpleNamespace(type=settings_routes.AuthenticationType.API_KEY),
    )
    definition = SimpleNamespace(
        id=provider_id, provider_id="openai", enabled=True, is_system=True,
        provider_type="api_key", config={"managed_for": "model_api_key"},
    )
    vault = SimpleNamespace(
        list_owned_credentials=AsyncMock(return_value=[record]),
        get_owned_credential=AsyncMock(return_value=record),
        list_providers=AsyncMock(return_value=[definition]),
        get_provider=AsyncMock(return_value=definition),
        create_owned_credential=AsyncMock(return_value=record),
        set_owned_personal_model_chat_consent=AsyncMock(return_value=True),
    )
    auth = SimpleNamespace(validate_candidate_api_key=AsyncMock(return_value=SimpleNamespace(
        status=settings_routes.AuthenticationStatus.VALID, candidate_model_ids=("visible-model",),
    )))
    monkeypatch.setattr(settings_routes, "get_credential_vault_service", lambda: vault)
    monkeypatch.setattr(settings_routes, "get_provider_auth_manager", lambda: auth)
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: SimpleNamespace(
        get_provider=lambda name: provider if name == "openai" else None,
    ))
    app = FastAPI()
    app.include_router(settings_routes.router)
    app.dependency_overrides[settings_routes.get_current_user] = lambda: actor
    root = settings_routes.router.prefix + "/credentials"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listed = await client.get(root)
        exact = await client.get(root + "/" + str(credential_id))
        created = await client.post(root, json={"provider": "openai", "api_key": "synthetic-test-key"})
        consent = await client.post(root + "/" + str(credential_id) + "/chat-consent",
                                    json={"enabled": True, "model_id": "visible-model"})
    assert [r.status_code for r in (listed, exact, created, consent)] == [200, 200, 201, 200]
    for receipt in (listed, exact, created, consent):
        assert receipt.headers["cache-control"] == "private, no-store"
        assert "synthetic-test-key" not in receipt.text
    assert created.json()["discovered_model_ids"] == ["visible-model"]
    assert exact.json()["id"] == str(credential_id)
    assert consent.json()["runtime_authorized"] is False
    vault.get_owned_credential.assert_awaited_once_with(credential_id, tenant, "alice")



@pytest.fixture
def isolated_expression_config(monkeypatch: pytest.MonkeyPatch):
    """Use real normalization/projection with isolated persisted config."""
    from copy import deepcopy
    from importlib import import_module

    module = import_module("ai_karen_engine.config.config_manager")
    config = {
        "active_engine": "local",
        "enabled_engines": ["local"],
        "fallback_order": ["local", "ollama", "cloud"],
        "engines": {
            "local": {
                "enabled": True,
                "base_url": "https://private.example/path?secret=CONFIG-SECRET",
                "note": "SECRET-NOTE",
                "metadata": {
                    "preferred_provider": "ollama",
                    "preferred_model": "qwen2.5:7b",
                    "api_key": "SECRET-KEY",
                    "custom_headers": {"Authorization": "SECRET-HEADER"},
                },
            },
        },
        "policies": {"allow_external": False},
    }
    writes = []

    def read(section, default=None):
        assert section == "expression"
        return deepcopy(config)

    def write(updates):
        assert set(updates) == {"expression"}
        config.clear()
        config.update(deepcopy(updates["expression"]))
        writes.append(deepcopy(config))
        return {"expression": deepcopy(config)}

    monkeypatch.setattr(module.config_manager, "get_config_value", read)
    monkeypatch.setattr(module, "read_config_snapshot", lambda: {"expression": read("expression")})
    monkeypatch.setattr(module, "update_config", write)
    return config, writes


@pytest.mark.parametrize("roles,environment,count,tenant", [
    (["user"], "development", 1, TEST_TENANT_ID),
    (["admin"], "production", 1, TEST_TENANT_ID),
    (["admin"], "development", 2, TEST_TENANT_ID),
    (["admin"], "development", None, TEST_TENANT_ID),
    (["super_admin"], "production", 1, "invalid"),
])
@pytest.mark.asyncio
async def test_expression_shared_mutation_denied_before_config_access(
    monkeypatch, roles, environment, count, tenant,
):
    from importlib import import_module
    from ai_karen_engine.database import tenant_manager

    module = import_module("ai_karen_engine.config.config_manager")
    monkeypatch.setattr(AuthConfig, "_environment", environment)

    async def tenant_count():
        if count is None:
            raise RuntimeError("tenant count unavailable")
        return count

    def denied(*args, **kwargs):
        pytest.fail("Denied Expression mutation touched shared configuration")

    monkeypatch.setattr(tenant_manager, "count_active_tenants", tenant_count)
    monkeypatch.setattr(module.config_manager, "get_config_value", denied)
    monkeypatch.setattr(module, "read_config_snapshot", denied)
    monkeypatch.setattr(module, "update_config", denied)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_expression_settings(
            settings_routes.ExpressionSettingsUpdateRequest(active_engine="cloud"),
            current_user={"roles": roles, "tenant_id": tenant},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_expression_shared_mutation_requires_active_tenant(
    monkeypatch, isolated_expression_config,
):
    from ai_karen_engine.database import tenant_manager

    async def missing_tenant(tenant_id):
        raise tenant_manager.ActiveTenantNotFound(tenant_id)

    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", missing_tenant)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_expression_settings(
            settings_routes.ExpressionSettingsUpdateRequest(active_engine="cloud"),
            current_user={"roles": ["super_admin"], "tenant_id": TEST_TENANT_ID},
        )
    assert exc.value.status_code == 404
    assert isolated_expression_config[1] == []


@pytest.mark.asyncio
async def test_expression_read_projection_uses_normalized_config_not_raw_metadata(
    monkeypatch, isolated_expression_config, tenant_model_settings_store,
):
    config, writes = isolated_expression_config
    config["active_engine"] = "builtin"
    config["fallback_order"] = ["builtin", "local", "removed", "cloud"]
    monkeypatch.setattr(AuthConfig, "_environment", "production")
    receipt = await settings_routes.get_expression_settings(
        current_user={"roles": ["admin"], "tenant_id": TEST_TENANT_ID},
    )
    assert receipt["can_manage_runtime"] is False
    assert receipt["active_engine"] == "local"
    assert receipt["enabled_engines"] == ["local"]
    assert receipt["fallback_order"] == ["local", "cloud"]
    assert receipt["engines"]["local"]["metadata"] == {
        "preferred_provider": "ollama", "preferred_model": "qwen2.5:7b"
    }
    assert "base_url" not in receipt["engines"]["local"]
    assert "note" not in receipt["engines"]["local"]
    assert "SECRET" not in repr(receipt)
    assert writes == []


@pytest.mark.asyncio
async def test_expression_authorized_pair_and_empty_fallback_are_read_back(
    isolated_expression_config, authorized_infrastructure_actor, caplog,
):
    config, writes = isolated_expression_config
    request = settings_routes.ExpressionSettingsUpdateRequest(
        fallback_order=[],
        engine_configs={
            "local": {"metadata": {"preferred_provider": "ollama", "preferred_model": "qwen2.5:3b"}}
        },
    )
    receipt = await settings_routes.update_expression_settings(
        request, current_user=authorized_infrastructure_actor,
    )
    assert receipt["can_manage_runtime"] is True
    assert receipt["active_engine"] == "local"
    assert receipt["fallback_order"] == []
    assert receipt["engines"]["local"]["metadata"] == {
        "preferred_provider": "ollama", "preferred_model": "qwen2.5:3b",
    }
    assert config["engines"]["local"]["metadata"]["api_key"] == "SECRET-KEY"
    assert len(writes) == 1
    assert "SECRET" not in caplog.text
    assert "SECRET" not in repr(receipt)


@pytest.mark.asyncio
async def test_expression_availability_updates_both_config_representations(
    isolated_expression_config, authorized_infrastructure_actor,
):
    config, writes = isolated_expression_config
    receipt = await settings_routes.update_expression_settings(
        settings_routes.ExpressionSettingsUpdateRequest(
            engine_configs={"local": {"enabled": False}, "cloud": {"enabled": True}}
        ),
        current_user=authorized_infrastructure_actor,
    )
    assert receipt["enabled_engines"] == ["cloud"]
    assert receipt["engines"]["local"]["enabled"] is False
    assert receipt["engines"]["cloud"]["enabled"] is True
    assert config["enabled_engines"] == ["cloud"]
    assert config["policies"]["allow_external"] is False
    assert len(writes) == 1


@pytest.mark.parametrize("payload", [
    {"active_engine": "builtin"},
    {"fallback_order": ["local", "local"]},
    {"engine_configs": {"unknown": {"enabled": True}}},
    {"enabled_engines": ["local"], "engine_configs": {"local": {"enabled": False}}},
    {"engine_configs": {"local": {"metadata": {"preferred_provider": "auto", "preferred_model": "some-model"}}}},
])
@pytest.mark.asyncio
async def test_expression_invalid_configuration_does_not_persist(
    payload, isolated_expression_config, authorized_infrastructure_actor,
):
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_expression_settings(
            settings_routes.ExpressionSettingsUpdateRequest(**payload),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 422
    assert isolated_expression_config[1] == []


@pytest.mark.parametrize("payload", [
    {"engine_configs": {"local": {"base_url": "https://untrusted.invalid"}}},
    {"engine_configs": {"local": {"metadata": {"api_key": "secret"}}}},
    {"engine_configs": {"local": {"metadata": {"preferred_model": "only-model"}}}},
    {"engine_configs": {"local": {"enabled": "true"}}},
    {"allow_external": "true"},
    {"tenant_id": TEST_TENANT_ID},
    {"fallback_order": ["local"] * 6},
])
def test_expression_request_rejects_unsupported_or_coerced_fields(payload):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings_routes.ExpressionSettingsUpdateRequest.model_validate(payload)


@pytest.mark.asyncio
async def test_expression_write_failure_redacts_config_and_exception(
    monkeypatch, isolated_expression_config, authorized_infrastructure_actor, caplog,
):
    from importlib import import_module

    module = import_module("ai_karen_engine.config.config_manager")

    def failed_write(updates):
        raise RuntimeError("SECRET-EXCEPTION")

    monkeypatch.setattr(module, "update_config", failed_write)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_expression_settings(
            settings_routes.ExpressionSettingsUpdateRequest(active_engine="cloud"),
            current_user=authorized_infrastructure_actor,
        )
    assert exc.value.status_code == 503
    assert "SECRET" not in str(exc.value.detail)
    assert "SECRET" not in caplog.text


@pytest.mark.asyncio
async def test_expression_read_failure_is_not_default_success(
    monkeypatch, tenant_model_settings_store, isolated_expression_config, caplog,
):
    from importlib import import_module
    module = import_module("ai_karen_engine.config.config_manager")

    def failed_read(*args, **kwargs):
        raise RuntimeError("SECRET-READ")

    monkeypatch.setattr(module.config_manager, "get_config_value", failed_read)
    monkeypatch.setattr(module, "read_config_snapshot", failed_read)
    with pytest.raises(HTTPException) as exc:
        await settings_routes.get_expression_settings(
            current_user={"roles": ["user"], "tenant_id": TEST_TENANT_ID},
        )
    assert exc.value.status_code == 503
    assert "SECRET" not in str(exc.value.detail)
    assert "SECRET" not in caplog.text


def test_expression_metadata_accepts_portal_alias_model():
    payload = settings_routes.ExpressionEngineMetadataUpdate(
        preferred_provider="hermes_proxy",
        preferred_model="~anthropic/claude-sonnet-latest",
    )
    assert payload.preferred_model == "~anthropic/claude-sonnet-latest"
