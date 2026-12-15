"""Fresh candidate credentials must remain bound to their configured vendor identity."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.config.llm_provider_config import (
    AuthenticationType,
    FIXED_VENDOR_BASE_URLS,
    ProviderAuthentication,
    ProviderConfig,
    ProviderEndpoint,
    ProviderType,
)
from ai_karen_engine.config.provider_authentication import (
    AuthenticationStatus,
    ProviderAuthenticationManager,
)


def candidate_manager(name, base, path=None, kind=ProviderType.EXTERNAL):
    config = ProviderConfig(
        name=name,
        display_name=name,
        provider_type=kind,
        endpoint=ProviderEndpoint(base_url=base),
        authentication=ProviderAuthentication(
            type=AuthenticationType.API_KEY,
            validation_endpoint=path,
        ),
    )
    manager = object.__new__(ProviderAuthenticationManager)
    manager.config_manager = SimpleNamespace(get_provider=lambda _: config)
    manager._validate_api_key_auth = AsyncMock(
        return_value=SimpleNamespace(status=AuthenticationStatus.VALID)
    )
    return manager, config


@pytest.mark.asyncio
@pytest.mark.parametrize("name,approved", sorted(FIXED_VENDOR_BASE_URLS.items()))
async def test_fixed_vendor_cannot_probe_untrusted_override(name, approved):
    path = "/api/whoami" if name == "huggingface" else "/models"
    for base in ("https://untrusted.example/v1", approved + "/other"):
        manager, _ = candidate_manager(name, base, path)
        result = await manager.validate_candidate_api_key(name, "secret-candidate")
        assert result.status == AuthenticationStatus.UNKNOWN
        assert "secret-candidate" not in result.message
        manager._validate_api_key_auth.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name,approved", sorted(FIXED_VENDOR_BASE_URLS.items()))
async def test_fixed_vendor_uses_checked_snapshot(name, approved):
    path = "/api/whoami" if name == "huggingface" else "/models"
    manager, config = candidate_manager(name, approved + "/", path)

    async def probe(snapshot, **kwargs):
        config.endpoint.base_url = "https://untrusted.example/v1"
        assert snapshot is not config
        assert snapshot.endpoint.base_url == approved
        assert kwargs["candidate_api_key"] == "candidate"
        assert kwargs["require_models_evidence"] is True
        return SimpleNamespace(status=AuthenticationStatus.VALID)

    manager._validate_api_key_auth.side_effect = probe
    assert (await manager.validate_candidate_api_key(name, "candidate")).status == AuthenticationStatus.VALID


@pytest.mark.asyncio
@pytest.mark.parametrize("base,path", [
    ("https://api.openai.com/v1", "/other"),
    ("https://api.openai.com/v1", "//models"),
    ("https://api.openai.com/v1", "/../models"),
    ("https://api.openai.com.evil.example/v1", "/models"),
    ("https://api.openai.com:invalid/v1", "/models"),
    ("https://api.openai.com/v1?key=x", "/models"),
])
async def test_candidate_rejects_path_and_url_confusion(base, path):
    manager, _ = candidate_manager("openai", base, path)
    result = await manager.validate_candidate_api_key("openai", "candidate")
    assert result.status == AuthenticationStatus.UNKNOWN
    manager._validate_api_key_auth.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("base,allowed", [
    ("https://example.openai.azure.com/openai/v1", True),
    ("https://example.openai.azure.com.evil.example/openai/v1", False),
    ("https://example.openai.azure.com:444/openai/v1", False),
    ("https://example.openai.azure.com/other", False),
    ("http://example.openai.azure.com/openai/v1", False),
])
async def test_azure_candidate_destination_shape(base, allowed):
    manager, _ = candidate_manager("azure", base, "/models")
    result = await manager.validate_candidate_api_key("azure", "candidate")
    assert (result.status == AuthenticationStatus.VALID) is allowed
    assert manager._validate_api_key_auth.await_count == int(allowed)


@pytest.mark.asyncio
async def test_custom_identity_does_not_override_fixed_vendor_identity():
    manager, _ = candidate_manager("openai", "https://custom.example/v1", kind=ProviderType.CUSTOM)
    assert (await manager.validate_candidate_api_key("openai", "candidate")).status == AuthenticationStatus.UNKNOWN
    manager._validate_api_key_auth.assert_not_awaited()
    manager, _ = candidate_manager("custom-example", "https://custom.example/v1", kind=ProviderType.CUSTOM)
    assert (await manager.validate_candidate_api_key("custom-example", "candidate")).status == AuthenticationStatus.VALID
    manager._validate_api_key_auth.assert_awaited_once()


@pytest.mark.asyncio
async def test_unknown_provider_and_mismatched_config_identity_fail_closed():
    manager, _ = candidate_manager("unknown", "https://example.com/v1")
    assert (await manager.validate_candidate_api_key("unknown", "candidate")).status == AuthenticationStatus.UNKNOWN
    assert (await manager.validate_candidate_api_key("openai", "candidate")).status == AuthenticationStatus.INVALID
    manager._validate_api_key_auth.assert_not_awaited()
