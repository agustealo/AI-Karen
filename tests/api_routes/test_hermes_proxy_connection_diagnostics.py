"""Hermes proxy connection diagnostics: one truthful answer per failure class."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.models import settings as settings_routes
from ai_karen_engine.config.llm_provider_config import ProviderType
from ai_karen_engine.core.model_runtime.provider_execution import ProviderExecutionError


PROVIDER_ID = "hermes_proxy"
MANAGED_TOKEN = "managed-proxy-token-value"


def _provider(**overrides):
    base = dict(
        name=PROVIDER_ID,
        display_name="Hermes Subscription Proxy",
        provider_type=ProviderType.EXTERNAL,
        enabled=True,
        chat_enabled=True,
        endpoint=SimpleNamespace(base_url="http://host.docker.internal:8645/v1"),
        models=[],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch):
    """Install a provider manager double keyed by explicit credential state."""

    state = {
        "provider": _provider(),
        "api_key": MANAGED_TOKEN,
        "env_managed_credential": False,
    }

    def get_provider(name):
        return state["provider"] if name == state["provider"].name else None

    def credential_source(name):
        # Ownership is independent of whether a value is currently stored.
        return None if state["env_managed_credential"] else "HERMES_PROXY_TOKEN"

    double = SimpleNamespace(
        get_provider=get_provider,
        get_api_key=lambda name: state["api_key"] if name == PROVIDER_ID else None,
        credential_secret_name=credential_source,
        state=state,
    )
    monkeypatch.setattr(settings_routes, "get_provider_config_manager", lambda: double)
    return double


def _approved_target(monkeypatch: pytest.MonkeyPatch, url: str = "http://host.docker.internal:8645/v1"):
    monkeypatch.setenv("KARI_HERMES_PROXY_BASE_URL", url)


async def _diagnose(**kwargs):
    return await settings_routes.get_provider_connection_diagnostics(
        PROVIDER_ID, **kwargs,
    )


async def test_ready_when_target_token_runtime_and_live_inventory_hold(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.provider_execution.discover_hermes_proxy_model_ids",
        lambda base_url, *, api_key: ["deepseek/deepseek-v4-flash", "moonshotai/kimi-k3.2-flash"],
    )

    result = await _diagnose(probe=True)

    assert result["ready"] is True
    assert result["blockers"] == []
    assert result["deployment"]["approved"] is True
    assert result["deployment"]["target"] == "http://host.docker.internal:8645/v1"
    assert result["deployment"]["editable"] is False
    assert result["credential"] == {
        "env_var": "HERMES_PROXY_TOKEN",
        "present": True,
        "source": "managed",
        "editable": True,
        "detail": "Stored in the encrypted credential store.",
    }
    assert result["probe"]["model_count"] == 2
    assert result["probe"]["authenticated"] is True
    assert result["runtime"]["configured_model_count"] == 0


async def test_unapproved_target_fails_closed_and_names_the_env_var(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    # A saved/typed arbitrary URL must never become the token's destination.
    monkeypatch.setenv("KARI_HERMES_PROXY_BASE_URL", "http://169.254.169.254/v1")

    result = await _diagnose(probe=True)

    assert result["deployment"]["approved"] is False
    assert result["deployment"]["target"] is None
    assert result["deployment"]["env_var"] == "KARI_HERMES_PROXY_BASE_URL"
    assert "KARI_HERMES_PROXY_BASE_URL=http://host.docker.internal:8645/v1" in (
        result["deployment"]["compose_hint"]
    )
    assert "deployment_target_not_approved" in result["blockers"]
    assert result["probe"]["error_code"] == "deployment_target_not_approved"
    assert result["ready"] is False
    assert [action["code"] for action in result["next_actions"]][0] == "set_deployment_target"


async def test_missing_token_reports_store_action(monkeypatch: pytest.MonkeyPatch, manager) -> None:
    _approved_target(monkeypatch)
    manager.state["api_key"] = None

    result = await _diagnose(probe=True)

    assert result["credential"]["present"] is False
    assert result["credential"]["source"] == "missing"
    assert result["credential"]["editable"] is True
    assert "credential_missing" in result["blockers"]
    assert result["probe"]["error_code"] == "credential_missing"
    assert "store_token" in {action["code"] for action in result["next_actions"]}


async def test_environment_token_is_reported_but_not_editable(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)
    monkeypatch.setenv("HERMES_PROXY_TOKEN", "deployment-supplied-token")
    manager.state["env_managed_credential"] = True

    result = await _diagnose()

    assert result["credential"]["source"] == "environment"
    assert result["credential"]["present"] is True
    assert result["credential"]["editable"] is False


async def test_probe_authentication_rejection_is_distinct_from_unreachable(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)

    def reject(base_url, *, api_key):
        raise ProviderExecutionError("hermes_proxy_authentication_unverified")

    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.provider_execution.discover_hermes_proxy_model_ids",
        reject,
    )

    result = await _diagnose(probe=True)

    assert result["probe"]["reachable"] is True
    assert result["probe"]["authenticated"] is False
    assert result["blockers"] == ["authentication_rejected"]
    assert [action["code"] for action in result["next_actions"]] == ["rotate_token"]


async def test_probe_transport_failure_reports_unreachable(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)

    def unreachable(base_url, *, api_key):
        raise OSError("connection refused")

    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.provider_execution.discover_hermes_proxy_model_ids",
        unreachable,
    )

    result = await _diagnose(probe=True)

    assert result["probe"]["reachable"] is False
    assert result["probe"]["error_code"] == "endpoint_unreachable"
    assert result["blockers"] == ["endpoint_unreachable"]
    assert [action["code"] for action in result["next_actions"]] == ["start_proxy"]


async def test_disabled_publication_is_reported_without_a_probe(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)
    manager.state["provider"] = _provider(enabled=False, chat_enabled=False)

    result = await _diagnose()

    assert result["probe"]["ran"] is False
    assert result["blockers"] == ["provider_disabled", "chat_publication_disabled"]
    assert result["ready"] is False


async def test_diagnostics_never_echo_the_credential(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.provider_execution.discover_hermes_proxy_model_ids",
        lambda base_url, *, api_key: ["deepseek/deepseek-v4-flash"],
    )

    payload = json.dumps(await _diagnose(probe=True))

    assert MANAGED_TOKEN not in payload


async def test_other_providers_are_not_served_by_this_route(
    monkeypatch: pytest.MonkeyPatch, manager,
) -> None:
    _approved_target(monkeypatch)

    with pytest.raises(HTTPException) as excinfo:
        await settings_routes.get_provider_connection_diagnostics(
            "openai", probe=False,
        )

    assert excinfo.value.status_code == 404
