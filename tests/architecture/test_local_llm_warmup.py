"""Behavioral tests for the opt-in local LLM stack warmup."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.server.startup import warm_local_llm_stack


class _FakeApp:
    def __init__(self) -> None:
        self.state = SimpleNamespace()


def _patch_warm_collaborators(monkeypatch: pytest.MonkeyPatch, settings) -> None:
    import ai_karen_engine.services.formatting.settings_manager as settings_manager_module
    import ai_karen_engine.api_routes.chat.copilot as copilot_module
    import ai_karen_engine.llm_orchestrator as orchestrator_module

    monkeypatch.setattr(
        settings_manager_module, "get_settings_manager", lambda: settings
    )
    monkeypatch.setattr(
        copilot_module,
        "get_chat_runtime_service",
        lambda: SimpleNamespace(),
    )
    monkeypatch.setattr(
        orchestrator_module,
        "get_orchestrator",
        lambda: SimpleNamespace(_ensure_minimum_models_registered=lambda: None),
    )


@pytest.mark.asyncio
async def test_warmup_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KARI_WARM_LOCAL_LLM_ON_STARTUP", raising=False)
    generated: list[tuple[str, int]] = []
    app = _FakeApp()
    import ai_karen_engine.server.startup as startup

    settings = SimpleNamespace(
        get_setting=lambda key, default=None: (
            "ollama" if key == "provider" else "qwen3:4b-instruct"
        )
    )
    _patch_warm_collaborators(monkeypatch, settings)
    import ai_karen_engine.integrations.providers.ollama_provider as provider_module

    class _Provider:
        initialization_error: str | None = None

        def __init__(self, model: str, timeout: int = 60) -> None:
            return None

        def generate_text(self, prompt: str, **kwargs) -> str:
            generated.append((prompt, kwargs.get("max_tokens")))
            return "ready"

    monkeypatch.setattr(provider_module, "OllamaProvider", _Provider)

    await warm_local_llm_stack(app)
    assert generated == []
    assert getattr(app.state, "local_llm_warmed", False) is False


@pytest.mark.asyncio
async def test_enabled_warmup_registers_and_loads_selected_weights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KARI_WARM_LOCAL_LLM_ON_STARTUP", "true")
    registered: list[bool] = []
    generated: list[tuple[str, int]] = []
    app = _FakeApp()
    import ai_karen_engine.server.startup as startup

    settings = SimpleNamespace(
        get_setting=lambda key, default=None: (
            "ollama" if key == "provider" else "qwen3:4b-instruct"
        )
    )
    import ai_karen_engine.services.formatting.settings_manager as settings_manager_module
    import ai_karen_engine.api_routes.chat.copilot as copilot_module
    import ai_karen_engine.llm_orchestrator as orchestrator_module

    monkeypatch.setattr(
        settings_manager_module, "get_settings_manager", lambda: settings
    )
    monkeypatch.setattr(
        copilot_module,
        "get_chat_runtime_service",
        lambda: SimpleNamespace(),
    )

    class _Orch:
        def _ensure_minimum_models_registered(self) -> None:
            registered.append(True)

    monkeypatch.setattr(orchestrator_module, "get_orchestrator", lambda: _Orch())

    import ai_karen_engine.integrations.providers.ollama_provider as provider_module

    class _Provider:
        initialization_error: str | None = None

        def __init__(self, model: str, timeout: int = 60) -> None:
            assert model == "qwen3:4b-instruct"
            assert timeout == 150

        def generate_text(self, prompt: str, **kwargs) -> str:
            generated.append((prompt, kwargs.get("max_tokens")))
            return "ready"

    monkeypatch.setattr(provider_module, "OllamaProvider", _Provider)

    await warm_local_llm_stack(app)
    assert registered == [True]
    assert generated and generated[0][1] == 8
    assert app.state.local_llm_warmed is True


@pytest.mark.asyncio
async def test_enabled_warmup_skips_remote_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARI_WARM_LOCAL_LLM_ON_STARTUP", "true")
    app = _FakeApp()
    import ai_karen_engine.server.startup as startup

    settings = SimpleNamespace(
        get_setting=lambda key, default=None: (
            "openai" if key == "provider" else "gpt-x"
        )
    )
    import ai_karen_engine.services.formatting.settings_manager as settings_manager_module
    import ai_karen_engine.api_routes.chat.copilot as copilot_module

    def fail() -> None:
        raise AssertionError("remote provider must not warm")

    monkeypatch.setattr(
        settings_manager_module, "get_settings_manager", lambda: settings
    )
    monkeypatch.setattr(
        copilot_module, "get_chat_runtime_service", fail
    )
    await warm_local_llm_stack(app)
    assert getattr(app.state, "local_llm_warmed", False) is False


@pytest.mark.asyncio
async def test_warm_probe_failure_does_not_break_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARI_WARM_LOCAL_LLM_ON_STARTUP", "true")
    app = _FakeApp()
    import ai_karen_engine.server.startup as startup

    settings = SimpleNamespace(
        get_setting=lambda key, default=None: (
            "ollama" if key == "provider" else "qwen3:4b-instruct"
        )
    )
    _patch_warm_collaborators(monkeypatch, settings)
    import ai_karen_engine.integrations.providers.ollama_provider as provider_module

    class _Provider:
        initialization_error: str | None = None

        def __init__(self, model: str, timeout: int = 60) -> None:
            return None

        def generate_text(self, prompt: str, **kwargs) -> str:
            raise RuntimeError("daemon offline")

    monkeypatch.setattr(provider_module, "OllamaProvider", _Provider)

    await warm_local_llm_stack(app)
    assert getattr(app.state, "local_llm_warmed", False) is False
