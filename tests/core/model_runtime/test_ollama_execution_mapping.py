"""Ensure settings and endpoint identities resolve to the Ollama runtime."""

from __future__ import annotations

import pytest

from ai_karen_engine.config import llm_provider_config as provider_config
from ai_karen_engine.config.provider_execution_resolver import (
    resolve_provider_configuration_id,
    resolve_provider_execution,
)


def test_configured_ollama_provider_resolves_explicitly() -> None:
    spec = resolve_provider_execution("ollama")
    assert spec is not None
    assert spec.provider_id == "ollama"
    assert spec.runtime_engine == "ollama"
    assert spec.execution_family == "openai_compatible"
    assert spec.adapter_class == "OpenAICompatibleProvider"
    assert "not explicitly mapped" not in spec.notes


@pytest.fixture
def provider_manager(tmp_path, monkeypatch):
    monkeypatch.delenv("KARI_OLLAMA_ENABLED", raising=False)
    manager = provider_config.LLMProviderConfigManager(config_dir=tmp_path)
    monkeypatch.setattr(provider_config, "_provider_config_manager", manager)
    return manager


def test_ollama_identities_share_persisted_enablement_across_restart(provider_manager, tmp_path, monkeypatch):
    for enabled in (True, False, True):
        provider_manager.set_chat_controls("ollama", provider_enabled=enabled)
        for identity in ("ollama", "ollama-local"):
            assert resolve_provider_configuration_id(identity) == "ollama"
            spec = resolve_provider_execution(identity)
            assert spec is not None
            assert spec.provider_id == identity
            assert spec.enabled is enabled
            assert spec.configured is enabled
            assert spec.base_url == provider_manager.get_provider("ollama").endpoint.base_url
        restarted = provider_config.LLMProviderConfigManager(config_dir=tmp_path)
        monkeypatch.setattr(provider_config, "_provider_config_manager", restarted)
        for identity in ("ollama", "ollama-local"):
            spec = resolve_provider_execution(identity)
            assert spec is not None
            assert spec.enabled is enabled
            assert spec.configured is enabled
        provider_manager = restarted


@pytest.mark.parametrize("identity", ["ollama", "ollama-local"])
def test_missing_ollama_configuration_cannot_default_enabled(provider_manager, monkeypatch, identity):
    original = provider_manager.get_provider
    monkeypatch.setattr(provider_manager, "get_provider", lambda name: None if name == "ollama" else original(name))
    spec = resolve_provider_execution(identity)
    assert spec is not None
    assert spec.enabled is False
    assert spec.configured is False


def test_conflicting_ollama_alias_registration_is_not_an_execution_spec(provider_manager, monkeypatch):
    from copy import deepcopy

    original = provider_manager.get_provider
    alias = deepcopy(original("ollama"))
    alias.name = "ollama-local"
    alias.enabled = True
    provider_manager.set_chat_controls("ollama", provider_enabled=False)
    monkeypatch.setattr(provider_manager, "get_provider", lambda name: alias if name == alias.name else original(name))
    assert resolve_provider_execution("ollama-local") is None
    spec = resolve_provider_execution("ollama")
    assert spec is not None
    assert spec.enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["text", "schema", "tools", "stream"])
@pytest.mark.parametrize("identity", ["ollama", "ollama-local"])
async def test_stale_ollama_snapshot_denied_before_credentials_and_http(
    provider_manager, tmp_path, monkeypatch, mode, identity,
):
    from dataclasses import replace
    import httpx
    from ai_karen_engine.core.model_runtime.provider_endpoint import BUILTIN_PROVIDER_ENDPOINTS
    from ai_karen_engine.core.model_runtime import provider_execution as wire

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    endpoint = replace(
        next(item for item in BUILTIN_PROVIDER_ENDPOINTS if item.provider_id == "ollama-local"),
        provider_id=identity,
    )
    assert endpoint.enabled is True

    def forbidden(*args, **kwargs):
        pytest.fail("Disabled configuration reached credential resolution or HTTP")

    monkeypatch.setattr(wire, "_resolve_api_key", forbidden)
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    provider_manager.set_chat_controls("ollama", provider_enabled=False)

    async def invoke():
        kwargs = dict(messages=[], model="test-model", max_tokens=8, temperature=0.0)
        if mode == "stream":
            return [part async for part in wire.stream_provider_endpoint(
                endpoint, timeout_ms=1000, **kwargs,
            )]
        if mode == "tools":
            return await wire.execute_structured_provider_endpoint(endpoint, tools=[], **kwargs)
        if mode == "schema":
            kwargs["response_schema"] = {"type": "object"}
        return await wire.execute_provider_endpoint(endpoint, **kwargs)

    for manager in (provider_manager, provider_config.LLMProviderConfigManager(config_dir=tmp_path)):
        monkeypatch.setattr(provider_config, "_provider_config_manager", manager)
        with pytest.raises(wire.ProviderExecutionError, match="^provider_configuration_disabled$") as caught:
            await invoke()
        assert not caught.value.shared_health_failure_observed


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["text", "stream"])
async def test_ollama_enablement_rechecked_after_client_entry(
    provider_manager, monkeypatch, mode,
):
    from contextlib import asynccontextmanager
    from ai_karen_engine.core.model_runtime.provider_endpoint import BUILTIN_PROVIDER_ENDPOINTS
    from ai_karen_engine.core.model_runtime import provider_execution as wire

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    endpoint = next(item for item in BUILTIN_PROVIDER_ENDPOINTS if item.provider_id == "ollama-local")

    class NoWire:
        def stream(self, *args, **kwargs):
            pytest.fail("Configuration changed before wire handoff")

    @asynccontextmanager
    async def client(_timeout):
        provider_manager.set_chat_controls("ollama", provider_enabled=False)
        yield NoWire()

    monkeypatch.setattr(wire, "_provider_http_client", client)
    kwargs = dict(messages=[], model="test-model", max_tokens=8, temperature=0.0)
    with pytest.raises(wire.ProviderExecutionError, match="^provider_configuration_disabled$") as caught:
        if mode == "stream":
            async for _ in wire.stream_provider_endpoint(endpoint, timeout_ms=1000, **kwargs):
                pytest.fail("Disabled configuration yielded content")
        else:
            await wire.execute_provider_endpoint(endpoint, **kwargs)
    assert not caught.value.shared_health_failure_observed


def test_bound_enablement_preserves_unbound_host_endpoint_behavior(provider_manager):
    from ai_karen_engine.config.provider_execution_resolver import get_bound_provider_enablement

    assert get_bound_provider_enablement("lmstudio-desktop") is None
    assert get_bound_provider_enablement("llamacpp-server") is None
    for enabled in (True, False, True):
        provider_manager.set_chat_controls("ollama", provider_enabled=enabled)
        assert get_bound_provider_enablement("ollama") is enabled
        assert get_bound_provider_enablement("ollama-local") is enabled
