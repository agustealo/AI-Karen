"""Contracts and runtime behavior for strict local-only workspace mode."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_karen_engine.config.channels import load_channel_host_settings
from ai_karen_engine.config.runtime import RuntimeSettings, local_only_mode_enabled
from ai_karen_engine.config.web_search import build_provider_configs
from ai_karen_engine.core.expression.settings import ExpressionSettings
from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
    parse_ollama_revision_inventory,
)
from ai_karen_engine.core.model_runtime.provider_endpoint import (
    ProviderEndpoint,
    ProviderEndpointType,
)
from ai_karen_engine.core.model_runtime.provider_execution import (
    ProviderExecutionError,
    execute_provider_endpoint,
    stream_provider_endpoint,
)
from ai_karen_engine.core.model_runtime.runtime_engine import (
    EndpointKind,
    EndpointProtocol,
    Locality,
    RuntimeEngine,
)
from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan, ExecutionTopology
from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer
from ai_karen_engine.integrations.providers.ollama_provider import OllamaProvider
from ai_karen_engine.services.search.web_search_client import WebSearchClient
from ai_karen_engine.services.search.web_search_provider_registry import (
    WebSearchProviderRegistry,
)
from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_COMPOSE = REPO_ROOT / "docker-compose.yml"
LOCAL_ONLY_COMPOSE = REPO_ROOT / "deploy" / "compose" / "docker-compose.local-only.yml"


def _service_block(text: str, service: str) -> str:
    lines = text.splitlines()
    marker = f"  {service}:"
    start = next(index for index, line in enumerate(lines) if line == marker)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indentation = len(line) - len(line.lstrip(" "))
        if indentation <= 2:
            end = index
            break
    return "\n".join(lines[start:end])


def test_local_only_compose_overlay_enforces_hardening_and_loopback_ports() -> None:
    assert LOCAL_ONLY_COMPOSE.is_file()
    text = LOCAL_ONLY_COMPOSE.read_text(encoding="utf-8")

    for snippet in (
        'KAREN_LOCAL_ONLY_MODE: "true"',
        'ALLOW_PUBLIC_COPILOT: "false"',
        'AUTH_DEV_MODE: "false"',
        'AUTH_ALLOW_DEV_LOGIN: "false"',
        'KARI_AUTH_BYPASS: "false"',
        'AUTH_ENABLE_SESSION_VALIDATION: "true"',
        'ENABLE_RATE_LIMITING: "true"',
        'AUTH_ENABLE_RATE_LIMITING: "true"',
        'HF_HUB_OFFLINE: "1"',
        'DISABLE_HUGGINGFACE_HUB: "1"',
        'TRANSFORMERS_OFFLINE: "true"',
        'HF_DATASETS_OFFLINE: "1"',
        'SENTENCE_TRANSFORMERS_OFFLINE: "true"',
        'KAREN_BUILTIN_VLLM_ENABLED: "false"',
        'KAREN_CHANNEL_HOST_ENABLED: "false"',
        'SEARXNG_URL: ""',
        'EMAIL_ENABLED: "false"',
        'KARI_JOB_ENC_KEY: "${KARI_JOB_ENC_KEY:?',
        'RATE_LIMIT_REDIS_URL: "redis://:${REDIS_PASSWORD:?REDIS_PASSWORD is required}@redis:6379/0"',
        'AUTH_RATE_LIMIT_REDIS_URL: "redis://:${REDIS_PASSWORD:?REDIS_PASSWORD is required}@redis:6379/0"',
    ):
        assert snippet in text, f"Missing local-only invariant: {snippet}"

    redis_block = _service_block(text, "redis")
    assert '"127.0.0.1:${REDIS_PORT:-6380}:6379"' in redis_block
    assert "noeviction" in redis_block
    assert "--appendonly" in redis_block
    assert "--appendfsync" in redis_block
    assert "always" in redis_block

    api_block = _service_block(text, "api")
    assert '"127.0.0.1:8000:8000"' in api_block
    assert '"127.0.0.1:9092:9091"' in api_block

    web_block = _service_block(text, "web")
    assert '"127.0.0.1:8010:8010"' in web_block
    assert 'ALLOW_PUBLIC_COPILOT: "false"' in web_block

    searxng_block = _service_block(text, "searxng")
    assert "external-search" in searxng_block


def test_base_compose_binds_loopback_and_fixes_container_rate_limit_redis_url() -> None:
    text = BASE_COMPOSE.read_text(encoding="utf-8")

    for expected_port in (
        '- "127.0.0.1:${REDIS_PORT:-6380}:6379"',
        '- "127.0.0.1:8000:8000"',
        '- "127.0.0.1:9092:9091"',
        '- "127.0.0.1:8010:8010"',
        '- "127.0.0.1:9090:9090"',
        '- "127.0.0.1:3001:3000"',
    ):
        assert expected_port in text

    assert 'AUTH_RATE_LIMIT_REDIS_URL: "redis://:${REDIS_PASSWORD}@redis:6379/0"' in text
    assert 'RATE_LIMIT_REDIS_URL: "redis://:${REDIS_PASSWORD}@redis:6379/0"' in text
    assert 'AUTH_RATE_LIMIT_REDIS_URL: "${REDIS_URL}"' not in text


def test_local_only_mode_boolean_parser_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KAREN_LOCAL_ONLY_MODE", raising=False)
    assert local_only_mode_enabled() is False

    for truthy in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", truthy)
        assert local_only_mode_enabled() is True

    for falsy in ("", "0", "false", "no", "off"):
        monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", falsy)
        assert local_only_mode_enabled() is False

    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "sometimes")
    with pytest.raises(ValueError, match="KAREN_LOCAL_ONLY_MODE must be a boolean"):
        local_only_mode_enabled()


def test_runtime_policy_and_expression_settings_enforce_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "true")

    runtime_settings = RuntimeSettings()
    runtime_settings.apply_env_overrides()
    assert runtime_settings.providers.require_local is True

    enforcer = RuntimePolicyEnforcer()
    constraints = enforcer._resolve_provider_constraints(
        {"provider_constraints": {"local_only": False, "external_allowed": True}}
    )
    assert constraints.local_only is True
    assert constraints.external_allowed is False

    plan = AuthorizedExecutionPlan(
        execution_id="exec-1",
        policy_decision_id="pol-1",
        authorized_user_id="user-1",
        authorized_tenant_id="tenant-1",
        authorized_session_id="session-1",
        topology=ExecutionTopology.DIRECT,
    )
    context = SimpleNamespace(
        user_id="user-1",
        tenant_id="tenant-1",
        session_id="session-1",
        require_authenticated_user=lambda: SimpleNamespace(user_id="user-1"),
    )
    policies = SimpleNamespace(allow_external_engines=True, require_admin_for_external=False)
    assert (
        RuntimePolicyEnforcer.authorize_external_provider_execution(
            context=context,
            plan=plan,
            expression_policies=policies,
        )
        is False
    )

    monkeypatch.setattr(
        "ai_karen_engine.config.config_manager.config_manager.get_config_value",
        lambda *_args, **_kwargs: {
            "active_engine": "cloud",
            "fallback_order": ["local", "cloud"],
            "policies": {"allow_external": True, "allow_third_party": True},
            "engines": {
                "local": {"enabled": True, "fallback_eligible": True},
                "cloud": {"enabled": True, "fallback_eligible": True},
            },
        },
    )
    expr_settings = ExpressionSettings.load_from_config()
    assert expr_settings.active_engine == "local"
    assert expr_settings.policies.allow_external_engines is False
    assert expr_settings.engines["cloud"].enabled is False
    assert expr_settings.engines["cloud"].fallback_eligible is False
    assert "cloud" not in expr_settings.engine_fallback_order


def test_web_search_is_denied_without_network_in_local_only_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "true")

    configs = build_provider_configs(
        {"search": {"duckduckgo": {"enabled": True}, "searxng": {"enabled": True}}}
    )
    for cfg in configs.values():
        assert cfg["enabled"] is False
    assert configs["searxng"]["instances"] == []

    registry = WebSearchProviderRegistry(settings={"duckduckgo": {"enabled": True}})
    assert registry.is_enabled("duckduckgo") is False
    assert registry.select_provider() is None
    assert registry.sorted_enabled() == []

    client = WebSearchClient(registry=registry)
    response = asyncio.run(client.search("latest local news"))
    assert response.results == []
    assert response.provider == "none"
    assert response.error == "Web search is unavailable in strict local-only mode."


def test_internet_capability_service_reports_local_only_unavailability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "true")

    result = asyncio.run(
        InternetCapabilityService().execute("Whats the history of jamaica")
    )
    assert result["status"] == "unavailable_local_only"
    assert result["success"] is False
    assert result["can_execute"] is False
    assert "strict local-only mode" in result["reason"]
    assert result["results"] == []
    assert result["sources"] == []
    assert result["metadata"]["degradation_reason"] == "local_only_mode_external_disabled"


def test_ollama_cloud_and_remote_proxied_models_are_filtered_and_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "models": [
            {
                "name": "qwen3:4b-instruct",
                "model": "qwen3:4b-instruct",
                "digest": "0edcdef34593eac1" + "0" * 48,
                "remote_host": None,
            },
            {
                "name": "minimax-m2.5:cloud",
                "model": "minimax-m2.5:cloud",
                "digest": "c0d5751c800fd16b" + "0" * 48,
                "remote_host": "https://ollama.com:443",
            },
        ]
    }

    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "true")
    observations = parse_ollama_revision_inventory(payload)
    assert [obs.model_id for obs in observations] == ["qwen3:4b-instruct"]

    provider = OllamaProvider(base_url="http://host.docker.internal:11434")
    monkeypatch.setattr(provider, "_read_native_inventory", lambda: payload)
    assert provider.get_models() == ["qwen3:4b-instruct"]

    cloud_provider = OllamaProvider(
        model="minimax-m2.5:cloud",
        base_url="http://host.docker.internal:11434",
    )
    with pytest.raises(Exception, match="strict local-only mode"):
        cloud_provider.generate_text("hello")

    local_ollama_endpoint = ProviderEndpoint(
        provider_id="ollama",
        display_name="Ollama",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        kind=EndpointKind.LOCAL_ENDPOINT,
        locality=Locality.LOCAL,
        protocol=EndpointProtocol.OPENAI_COMPATIBLE,
        runtime_engine=RuntimeEngine.OLLAMA,
        base_url="http://host.docker.internal:11434/v1",
        tenant_scoped=False,
        supports_streaming=True,
    )
    with pytest.raises(ProviderExecutionError, match="local_only_remote_model_denied"):
        asyncio.run(
            execute_provider_endpoint(
                local_ollama_endpoint,
                messages=[{"role": "user", "content": "hi"}],
                model="minimax-m2.5:cloud",
                max_tokens=32,
                temperature=0.0,
            )
        )

    async def _drain_stream() -> None:
        async for _event in stream_provider_endpoint(
            local_ollama_endpoint,
            messages=[{"role": "user", "content": "hi"}],
            model="minimax-m2.5:cloud",
            max_tokens=32,
            temperature=0.0,
            timeout_ms=5000,
        ):
            pass

    with pytest.raises(ProviderExecutionError, match="local_only_remote_model_denied"):
        asyncio.run(_drain_stream())

    remote_endpoint = ProviderEndpoint(
        provider_id="openai",
        display_name="OpenAI",
        endpoint_type=ProviderEndpointType.REMOTE_API,
        kind=EndpointKind.CLOUD_PROVIDER,
        locality=Locality.CLOUD,
        protocol=EndpointProtocol.OPENAI_COMPATIBLE,
        runtime_engine=RuntimeEngine.REMOTE_API,
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
    )
    with pytest.raises(ProviderExecutionError, match="local_only_external_provider_denied"):
        asyncio.run(
            execute_provider_endpoint(
                remote_endpoint,
                messages=[{"role": "user", "content": "hi"}],
                model="gpt-4o-mini",
                max_tokens=32,
                temperature=0.0,
            )
        )


def test_channel_host_cannot_enable_in_strict_local_only_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAREN_LOCAL_ONLY_MODE", "true")
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "false")
    settings = load_channel_host_settings()
    assert settings.enabled is False

    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "true")
    with pytest.raises(ValueError, match="strict local-only mode"):
        load_channel_host_settings()


def test_model_settings_projection_marks_external_providers_unavailable_in_local_only_mode() -> None:
    settings_source = (
        REPO_ROOT / "src" / "ai_karen_engine" / "api_routes" / "models" / "settings.py"
    ).read_text(encoding="utf-8")
    assert "local_only_mode_enabled()" in settings_source
    assert "policy_allowed = False" in settings_source
    assert 'policy_rejection_reason = "Disabled in strict local-only mode"' in settings_source
    assert 'degraded_reason = "local_only_mode_external_disabled"' in settings_source
