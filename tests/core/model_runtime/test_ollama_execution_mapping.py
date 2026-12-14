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
    (provider_manager.config_dir / "ollama.json").unlink()
    assert provider_manager.get_provider("ollama") is not None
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
    provider_manager.add_provider(alias)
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


def test_registry_projects_current_ollama_eligibility_and_retires_observed_health_identity(
    provider_manager, tmp_path, monkeypatch,
):
    from ai_karen_engine.core.model_runtime.provider_registry_service import (
        ProviderCapability, ProviderRegistryService,
    )

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None and endpoint.enabled
    token = registry.capture_endpoint_registration(endpoint)
    assert token is not None

    def assert_disabled():
        projected = registry.get_provider_endpoint("ollama-local")
        assert projected is not None and not projected.enabled
        assert endpoint.enabled
        assert registry.capture_endpoint_registration(endpoint) is None
        for name in ("ollama", "ollama-local", "ollama_local"):
            status = registry.get_provider_status(name)
            assert status is not None and not status.is_available
        assert not next(item for item in registry.list_provider_endpoints()
                        if item.provider_id == "ollama-local").enabled
        for healthy_only in (True, False):
            assert "ollama-local" not in {
                item.provider_id for item in registry.resolve_capable_targets(
                    {"chat_completion"}, healthy_only=healthy_only,
                )
            }
            fallback = registry.select_best_target(
                {"chat_completion"}, preferred_target_id="ollama-local",
                healthy_only=healthy_only,
            )
            assert fallback is None or fallback.provider_id != "ollama-local"
        for name in ("ollama", "ollama-local", "ollama_local"):
            assert registry.select_provider_with_fallback(
                preferred_provider=name, capability=ProviderCapability.TEXT_GENERATION,
            ) not in {"ollama", "ollama-local", "ollama_local"}
        assert "ollama-local" not in registry.get_available_providers(
            capability=ProviderCapability.TEXT_GENERATION,
        )

    provider_manager.set_chat_controls("ollama", provider_enabled=False)
    assert_disabled()
    restarted = provider_config.LLMProviderConfigManager(config_dir=tmp_path)
    monkeypatch.setattr(provider_config, "_provider_config_manager", restarted)
    assert_disabled()
    restarted.set_chat_controls("ollama", provider_enabled=True)
    restored = registry.get_provider_endpoint("ollama-local")
    assert restored is not None and restored.enabled
    assert registry.get_provider_status("ollama-local").is_available
    assert "ollama-local" in {item.provider_id for item in registry.resolve_capable_targets(
        {"chat_completion"}, healthy_only=False,
    )}
    current = registry.capture_endpoint_registration(restored)
    assert current is not None and current is not token


def test_registry_bound_config_lookup_failure_is_not_eligible(provider_manager, monkeypatch):
    from ai_karen_engine.config import provider_execution_resolver
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    registry = ProviderRegistryService()

    def failed(_provider):
        raise RuntimeError("private configuration failure")

    monkeypatch.setattr(provider_execution_resolver, "get_bound_provider_enablement", failed)
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None and not endpoint.enabled
    assert registry.capture_endpoint_registration(endpoint) is None
    assert not registry.get_provider_status("ollama-local").is_available


@pytest.mark.parametrize("identity", ["ollama", "ollama-local"])
def test_retained_core_client_denies_disabled_generation_embedding_and_health(
    provider_manager, monkeypatch, identity,
):
    from ai_karen_engine.core.model_runtime import openai_compatible_client as raw
    from ai_karen_engine.core.model_runtime.provider_contracts import (
        EmbeddingFailed, ProviderNotAvailable,
    )

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    client = raw.OpenAICompatibleRuntimeClient(
        model="local-model", base_url="http://127.0.0.1:11434/v1",
        provider_name=identity,
    )
    client._require_local_compatibility_transport()
    provider_manager.set_chat_controls("ollama", provider_enabled=False)

    def forbidden(*args, **kwargs):
        pytest.fail("Retained disabled Core client reached HTTP")

    monkeypatch.setattr(raw, "_open_provider_request", forbidden)
    with pytest.raises(ProviderNotAvailable, match="^provider_configuration_disabled$"):
        client.generate_text("private")
    with pytest.raises(ProviderNotAvailable, match="^provider_configuration_disabled$"):
        list(client.stream_generate("private"))
    with pytest.raises(EmbeddingFailed, match="^provider_configuration_disabled$"):
        client.embed("private")
    health = client.health_check()
    assert health["status"] == "unhealthy"
    assert health["error"] == "provider_configuration_disabled"
    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    client._require_local_compatibility_transport()


@pytest.mark.parametrize("identity", ["ollama", "ollama-local"])
def test_retained_sdk_adapter_denies_inference_and_retry_after_disablement(
    provider_manager, monkeypatch, identity,
):
    from types import SimpleNamespace
    from ai_karen_engine.integrations.providers.openai_compatible_provider import (
        OpenAICompatibleProvider,
    )
    from ai_karen_engine.integrations import llm_utils
    from ai_karen_engine.core.model_runtime.provider_execution import ProviderExecutionError

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    adapter = OpenAICompatibleProvider(
        model="local-model", provider_name=identity,
        base_url="http://127.0.0.1:11434/v1", api_key="EMPTY", max_retries=2,
    )
    assert adapter.initialization_error is None
    attempts = []

    def forbidden(*args, **kwargs):
        pytest.fail("Disabled retained SDK adapter reached model execution")

    adapter.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=forbidden)),
        embeddings=SimpleNamespace(create=forbidden),
    )
    monkeypatch.setattr(
        "ai_karen_engine.integrations.providers.openai_provider.record_llm_metric",
        lambda *args, **kwargs: None,
    )
    provider_manager.set_chat_controls("ollama", provider_enabled=False)
    with pytest.raises(llm_utils.GenerationFailed, match="provider_configuration_disabled"):
        adapter.generate_text("private")
    with pytest.raises(llm_utils.GenerationFailed, match="provider_configuration_disabled"):
        list(adapter.stream_generate("private"))
    with pytest.raises(llm_utils.EmbeddingFailed, match="provider_configuration_disabled"):
        adapter.embed("private")
    assert adapter.health_check()["error"] == "provider_configuration_disabled"

    provider_manager.set_chat_controls("ollama", provider_enabled=True)

    def first_attempt(*args, **kwargs):
        attempts.append("first")
        provider_manager.set_chat_controls("ollama", provider_enabled=False)
        raise RuntimeError("transient fixture")

    monkeypatch.setattr(adapter, "_is_retryable_error", lambda exc: True)
    monkeypatch.setattr("ai_karen_engine.integrations.providers.openai_provider.time.sleep", lambda _: None)
    with pytest.raises(ProviderExecutionError, match="^provider_configuration_disabled$"):
        adapter._retry_with_backoff(first_attempt)
    assert attempts == ["first"]


def test_legacy_registry_default_chain_respects_bound_config_without_credentials(
    provider_manager,
):
    from ai_karen_engine.integrations.llm_registry import LLMRegistry, ProviderRegistration

    registry = object.__new__(LLMRegistry)
    registry._registrations = {
        name: ProviderRegistration(name=name, provider_class="OpenAICompatibleProvider",
                                   description=name, requires_api_key=False)
        for name in ("ollama", "ollama-local", "lmstudio-desktop")
    }
    registry._priorities = ["ollama", "ollama-local", "lmstudio-desktop"]
    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    assert registry.default_chain() == registry._priorities
    provider_manager.set_chat_controls("ollama", provider_enabled=False)
    assert registry.default_chain() == ["lmstudio-desktop"]
    assert registry.default_chain(healthy_only=True) == ["lmstudio-desktop"]


def test_bound_admission_reads_other_process_commit_without_worker_restart(
    provider_manager, tmp_path, monkeypatch,
):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from ai_karen_engine.config.provider_execution_resolver import get_bound_provider_enablement
    from ai_karen_engine.core.model_runtime.provider_execution import (
        ProviderExecutionError, require_bound_provider_enablement,
    )

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    original = provider_manager.get_provider("ollama")
    source = Path(__file__).resolve().parents[3] / "src"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(source), os.environ.get("PYTHONPATH", "")]
    )}
    script = (
        "import sys; from pathlib import Path; "
        "from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager; "
        "manager = LLMProviderConfigManager(config_dir=Path(sys.argv[1])); "
        "manager.set_chat_controls('ollama', provider_enabled=sys.argv[2] == 'true')"
    )

    def commit_in_other_process(enabled):
        subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), str(enabled).lower()],
            env=env, check=True, capture_output=True, timeout=30,
        )

    require_bound_provider_enablement("ollama-local")
    commit_in_other_process(False)
    # Neither the process singleton nor the acquired object was reloaded.
    assert provider_manager.get_provider("ollama") is original
    assert original.enabled is True
    for identity in ("ollama", "ollama-local"):
        assert get_bound_provider_enablement(identity) is False
        spec = resolve_provider_execution(identity)
        assert spec is not None and not spec.enabled and not spec.configured
        with pytest.raises(ProviderExecutionError, match="^provider_configuration_disabled$"):
            require_bound_provider_enablement(identity)

    commit_in_other_process(True)
    for identity in ("ollama", "ollama-local"):
        assert get_bound_provider_enablement(identity) is True
        require_bound_provider_enablement(identity)


@pytest.mark.parametrize("malformation", ["invalid_json", "string_enabled", "wrong_identity"])
def test_invalid_committed_config_cannot_reuse_enabled_worker_cache(
    provider_manager, malformation,
):
    import json
    from ai_karen_engine.config.provider_execution_resolver import get_bound_provider_enablement
    from ai_karen_engine.core.model_runtime.provider_execution import (
        ProviderExecutionError, require_bound_provider_enablement,
    )

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    path = provider_manager.config_dir / "ollama.json"
    if malformation == "invalid_json":
        path.write_text("{broken", encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        if malformation == "string_enabled":
            data["enabled"] = "false"
        else:
            data["name"] = "not-ollama"
        path.write_text(json.dumps(data), encoding="utf-8")
    assert provider_manager.get_provider("ollama").enabled is True
    for identity in ("ollama", "ollama-local"):
        assert get_bound_provider_enablement(identity) is False
        with pytest.raises(ProviderExecutionError, match="^provider_configuration_disabled$"):
            require_bound_provider_enablement(identity)


def test_stale_manager_cannot_overwrite_committed_ollama_disablement(
    provider_manager, tmp_path, monkeypatch,
):
    from copy import deepcopy

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    stale = provider_config.LLMProviderConfigManager(config_dir=tmp_path)
    before = stale.get_provider("ollama")
    provider_manager.set_chat_controls("ollama", provider_enabled=False)
    committed = (tmp_path / "ollama.json").read_bytes()
    notices = []
    stale.add_change_listener(lambda *args: notices.append(args))
    with pytest.raises(RuntimeError, match="^provider_configuration_write_conflict$"):
        stale.set_chat_controls("ollama", chat_enabled=False)
    with pytest.raises(RuntimeError, match="^provider_configuration_write_conflict$"):
        stale.update_provider("ollama", {"priority": 42})
    with pytest.raises(RuntimeError, match="^provider_configuration_write_conflict$"):
        stale.add_provider(deepcopy(before))
    with pytest.raises(RuntimeError, match="^provider_configuration_write_conflict$"):
        stale.remove_provider("ollama")
    assert stale.get_provider("ollama") is before
    assert notices == []
    # Bulk save handles individual failures but must not overwrite this record.
    stale.save_all_configs()
    assert (tmp_path / "ollama.json").read_bytes() == committed
    assert stale.read_persisted_provider("ollama").enabled is False
    assert stale.reload_provider_config("ollama")
    updated = stale.update_provider("ollama", {"priority": 42})
    assert updated.enabled is False and updated.priority == 42
    assert provider_manager.read_persisted_provider("ollama").enabled is False
    assert provider_manager.read_persisted_provider("ollama").priority == 42


def test_cross_process_stale_writer_is_rejected_after_disable(
    provider_manager, tmp_path,
):
    import os
    import subprocess
    import sys
    from pathlib import Path

    provider_manager.set_chat_controls("ollama", provider_enabled=True)
    source = Path(__file__).resolve().parents[3] / "src"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(source), os.environ.get("PYTHONPATH", "")]
    )}
    script = """
import sys
from pathlib import Path
from ai_karen_engine.config.llm_provider_config import LLMProviderConfigManager
manager = LLMProviderConfigManager(config_dir=Path(sys.argv[1]))
print("ready", flush=True)
assert sys.stdin.readline().strip() == "commit"
try:
    manager.update_provider("ollama", {"priority": 42})
except RuntimeError as exc:
    assert str(exc) == "provider_configuration_write_conflict"
    print("conflict", flush=True)
else:
    raise AssertionError("stale write succeeded")
"""
    # Communicate through files with a bounded readiness deadline, avoiding
    # an unbounded blocking read if child initialization fails.
    import time
    ready = tmp_path / "writer.ready"
    script = script.replace(
        'print("ready", flush=True)', 'Path(sys.argv[2]).touch()'
    )
    with subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), str(ready)],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    ) as child:
        try:
            deadline = time.monotonic() + 15
            while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ready.exists()
            provider_manager.set_chat_controls("ollama", provider_enabled=False)
            out, err = child.communicate("commit\n", timeout=15)
            assert child.returncode == 0, err
            assert out.strip() == "conflict"
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
    assert provider_manager.read_persisted_provider("ollama").enabled is False


def test_failed_ollama_write_does_not_publish_mutation(provider_manager, monkeypatch):
    original = provider_manager.get_provider("ollama")
    committed = (provider_manager.config_dir / "ollama.json").read_bytes()
    notices = []
    provider_manager.add_change_listener(lambda *args: notices.append(args))

    def fail(*args):
        raise OSError("fixture write failed")

    monkeypatch.setattr(provider_manager, "_write_provider_config", fail)
    with pytest.raises(OSError):
        provider_manager.update_provider("ollama", {"enabled": not original.enabled})
    assert provider_manager.get_provider("ollama") is original
    assert (provider_manager.config_dir / "ollama.json").read_bytes() == committed
    assert notices == []


def test_bulk_save_cannot_capture_candidate_before_same_manager_mutation(
    provider_manager, monkeypatch,
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    manager = provider_manager
    manager.set_chat_controls("ollama", provider_enabled=True)
    captured = threading.Event()
    release = threading.Event()
    update_started = threading.Event()
    original_save = manager._save_provider_config

    def pause_bulk(config):
        if config.name == "ollama" and threading.current_thread().name.startswith("bulk"):
            captured.set()
            assert release.wait(10), "bulk fixture not released"
        return original_save(config)

    monkeypatch.setattr(manager, "_save_provider_config", pause_bulk)

    def disable():
        update_started.set()
        return manager.set_chat_controls("ollama", provider_enabled=False)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="bulk") as bulk, ThreadPoolExecutor(max_workers=1) as writer:
        saved = bulk.submit(manager.save_all_configs)
        try:
            assert captured.wait(10)
            mutation = writer.submit(disable)
            assert update_started.wait(10)
            # The bulk thread holds the manager lock while selecting and saving.
            assert not mutation.done()
        finally:
            release.set()
        saved.result(timeout=10)
        assert mutation.result(timeout=10).enabled is False
    assert manager.get_provider("ollama").enabled is False
    assert manager.read_persisted_provider("ollama").enabled is False
