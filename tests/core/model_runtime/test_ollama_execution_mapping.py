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
