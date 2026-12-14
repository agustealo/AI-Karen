"""KCHAT-AUTH-05B1: factual execution receipts and worker-safe model calls."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_karen_engine.core.model_runtime.embedding_manager import EmbeddingManager
from ai_karen_engine.core.model_runtime.inference_port import (
    InferenceRequest,
    ModelManagerInferencePort,
)
from ai_karen_engine.core.model_runtime.model_manager import (
    ModelManager,
    RuntimeSelection,
)
from ai_karen_engine.core.model_runtime.provider_contracts import EmbeddingFailed, ProviderNotAvailable
from ai_karen_engine.core.model_runtime.provider_execution import ProviderExecutionResult
from ai_karen_engine.core.model_runtime.openai_compatible_client import OpenAICompatibleRuntimeClient
from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType


def _test_governed_admission():
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.policy.runtime_policy import (
        PolicyDecision,
        RuntimePolicyEnforcer,
    )
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan, ExecutionBudget, ExecutionBudgetMeter

    budget = ExecutionBudget(max_model_calls=2, max_duration_ms=60000)
    plan = AuthorizedExecutionPlan(
        execution_id=f"test-exec-{uuid4().hex}",
        policy_decision_id="test-policy",
        authorized_user_id="test-user",
        authorized_tenant_id="test-tenant",
        authorized_session_id="test-session",
        budget=budget,
    )
    admission = GovernedToolModelAdmission(
        plan=plan,
        meter=ExecutionBudgetMeter(budget),
        user_id="test-user",
        tenant_id="test-tenant",
        session_id="test-session",
        policy_decision_id="test-policy",
        request_id="test-request",
        correlation_id="test-correlation",
        authenticated_context=ChatExecutionContext(
            user_id="test-user",
            tenant_id="test-tenant",
            session_id="test-session",
            request_id="test-request",
            correlation_id="test-correlation",
            authenticated_user=UserData(
                user_id="test-user",
                tenant_id="test-tenant",
                roles=["user"],
                permissions=[],
                is_active=True,
                is_verified=True,
            ),
        ),
    )
    context = admission.authenticated_context
    issuer = RuntimePolicyEnforcer()
    issued_decision = PolicyDecision(
        decision_id=plan.policy_decision_id,
        policy_version="fixture",
        allowed=True,
        runtime_constraints={
            "authorized_user_id": context.user_id,
            "authorized_tenant_id": context.tenant_id,
            "authorized_session_id": context.session_id,
            "correlation_id": context.correlation_id,
            "max_model_calls": plan.budget.max_model_calls,
            "max_tool_calls": plan.budget.max_tool_calls,
        },
    )
    issuer._record_issued_model_decision(issued_decision)
    issuer.bind_chat_model_policy(context=context, decision=issued_decision)
    context.bind_runtime_model_authority(admission.plan, admission.meter)
    return admission


@pytest.mark.asyncio
async def test_sync_generation_runs_in_worker_thread() -> None:
    loop_thread = threading.get_ident()
    called_from = []

    class Provider:
        def generate_text(self, prompt: str) -> str:
            called_from.append(threading.get_ident())
            return prompt

    assert await ModelManager.invoke_provider(Provider(), "actual model output") == "actual model output"
    assert called_from and called_from[0] != loop_thread


@pytest.mark.asyncio
async def test_async_generation_runs_in_event_loop() -> None:
    current_loop = asyncio.get_running_loop()

    class Provider:
        async def generate_text(self, prompt: str) -> str:
            assert asyncio.get_running_loop() is current_loop
            return prompt

    assert await ModelManager.invoke_provider(Provider(), "response") == "response"


@pytest.mark.asyncio
async def test_sync_embedding_does_not_block_event_loop() -> None:
    loop_thread = threading.get_ident()
    called_from = []

    class Provider:
        def embed(self, text: str) -> list[float]:
            called_from.append(threading.get_ident())
            return [0.5]

    manager = object.__new__(ModelManager)
    assert await manager.invoke_embedding(Provider(), "input") == [0.5]
    assert called_from and called_from[0] != loop_thread


@pytest.mark.asyncio
async def test_async_embedding_stays_on_event_loop() -> None:
    current_loop = asyncio.get_running_loop()

    class Provider:
        async def embed(self, text: str) -> list[float]:
            assert asyncio.get_running_loop() is current_loop
            return [0.25]

    manager = object.__new__(ModelManager)
    assert await manager.invoke_embedding(Provider(), "input") == [0.25]


@pytest.mark.asyncio
async def test_manager_receipt_records_only_actual_selection(monkeypatch) -> None:
    selection = RuntimeSelection(
        provider_id="selected-provider",
        display_name="Selected",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="registered-model",
        runtime_engine="ollama",
    )
    manager = object.__new__(ModelManager)
    calls = []

    def select(*args, **kwargs):
        calls.append("select")
        if len(calls) > 1:
            raise AssertionError("Provider was reselected after generation")
        return selection

    monkeypatch.setattr(manager, "select_provider", select)
    runtime = OpenAICompatibleRuntimeClient(
        model="registered-model",
        base_url="http://127.0.0.1:11434/v1",
        provider_name="selected-provider",
    )
    monkeypatch.setattr(
        runtime, "generate_text_with_model",
        lambda prompt, **kw: ("output", "registered-model"),
    )
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    monkeypatch.setattr(manager, "_record_provider_result", lambda *a, **kw: None)
    result = await manager.generate_chat([{"role": "user", "content": "hello"}], return_receipt=True)
    assert result == ProviderExecutionResult(
        text="output",
        provider_id="selected-provider",
        model="registered-model",
        runtime_engine="ollama",
    )
    assert calls == ["select"]


@pytest.mark.asyncio
async def test_default_nonreceipt_generation_preserves_registered_model(monkeypatch) -> None:
    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="local", display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="registered-model", runtime_engine="ollama",
    )
    provider = SimpleNamespace(generate_text=lambda prompt: "actual plain text")
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: provider)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    results = []
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: results.append("success"),
            record_failure=lambda: results.append("failure"),
        ),
    )
    monkeypatch.setattr(
        manager, "_record_provider_result",
        lambda provider_id, succeeded, *a, **kw: results.append(succeeded),
    )
    output = await manager.generate_chat([{"role": "user", "content": "hello"}])
    assert output == "actual plain text"
    assert results == [True, "success"]


@pytest.mark.asyncio
async def test_unregistered_model_override_is_denied_before_model_construction(monkeypatch) -> None:
    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="approved",
    )
    attempts = []
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: attempts.append("runtime"))
    with pytest.raises(ProviderNotAvailable, match="requested_model_not_registry_eligible"):
        await manager.generate_chat([{"role": "user", "content": "private"}], model="unlisted")
    assert attempts == []


@pytest.mark.asyncio
async def test_reported_model_drift_is_not_recorded_as_success(monkeypatch) -> None:
    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="registered-model",
    )
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    runtime = OpenAICompatibleRuntimeClient(
        model="registered-model",
        base_url="http://127.0.0.1:11434/v1",
        provider_name="local",
    )
    monkeypatch.setattr(
        runtime, "generate_text_with_model",
        lambda prompt, **kwargs: ("untrusted response", "different-server-model"),
    )
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    results = []
    monkeypatch.setattr(
        manager, "_record_provider_result",
        lambda provider_id, success, *a, **kw: results.append(success),
    )
    with pytest.raises(ProviderNotAvailable, match="executed_model_registry_identity_drift"):
        await manager.generate_chat(
            [{"role": "user", "content": "private"}], return_receipt=True
        )
    assert results == [False]


@pytest.mark.asyncio
async def test_port_uses_execution_receipt_without_second_selection(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime import model_manager as manager_module

    calls = []

    async def generate_chat(messages, **kwargs):
        calls.append(kwargs)
        return ProviderExecutionResult(
            text="actual output", provider_id="actually-used",
            model="actual-model", runtime_engine="ollama",
        )

    manager = SimpleNamespace(
        generate_chat=generate_chat,
        select_provider=lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("Post-execution provider reselection is forbidden")
        ),
    )
    monkeypatch.setattr(manager_module, "get_model_manager", lambda: manager)
    result = await ModelManagerInferencePort().generate(
        InferenceRequest(
            messages=[{"role": "user", "content": "hello"}],
            execution_admission=_test_governed_admission(),
        )
    )
    assert result.text == "actual output"
    assert result.provider == "actually-used"
    assert result.model == "actual-model"
    assert result.metadata == {"runtime_engine": "ollama"}
    assert len(calls) == 1
    assert calls[0]["return_receipt"] is True


@pytest.mark.asyncio
async def test_port_denies_legacy_unattributed_response(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime import model_manager as manager_module

    async def legacy_call(*args, **kwargs):
        return "unattributed"

    monkeypatch.setattr(
        manager_module, "get_model_manager",
        lambda: SimpleNamespace(generate_chat=legacy_call),
    )
    with pytest.raises(ProviderNotAvailable, match="inference_execution_provenance_unavailable"):
        await ModelManagerInferencePort().generate(
            InferenceRequest(
                messages=[{"role": "user", "content": "hello"}],
                execution_admission=_test_governed_admission(),
            )
        )



@pytest.mark.asyncio
@pytest.mark.parametrize("unobserved_model", [None, "", " ", 42, "auto"])
async def test_compatibility_receipt_refuses_missing_model_identity(
    monkeypatch, unobserved_model,
) -> None:
    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="ollama-local", display_name="Ollama",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="registered-model", runtime_engine="ollama",
    )
    runtime = OpenAICompatibleRuntimeClient(
        model="registered-model",
        base_url="http://127.0.0.1:11434/v1",
        provider_name="ollama-local",
    )
    monkeypatch.setattr(
        runtime, "_request",
        lambda path, payload: {
            "model": unobserved_model,
            "choices": [{"message": {"content": "response without model receipt"}}],
        },
    )
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    recorded = []
    monkeypatch.setattr(
        manager, "_record_provider_result",
        lambda provider_id, success, *a, **kw: recorded.append(success),
    )
    with pytest.raises(ProviderNotAvailable, match="compatibility_execution_model_unobserved"):
        await manager.generate_chat(
            [{"role": "user", "content": "private prompt"}], return_receipt=True,
        )
    assert recorded == [False]
    # Legacy text-only compatibility API is not an audited execution receipt.
    assert runtime.generate_text("legacy prompt") == "response without model receipt"


def test_compatible_client_keeps_configured_default_separate_from_response(monkeypatch) -> None:
    client = OpenAICompatibleRuntimeClient(
        model="auto", base_url="http://127.0.0.1:11434/v1", provider_name="local",
    )
    monkeypatch.setattr(
        client, "_request",
        lambda path, payload: {
            "model": "observed-server-model",
            "choices": [{"message": {"content": "actual output"}}],
        },
    )
    assert client.generate_text_with_model("prompt") == ("actual output", "observed-server-model")
    assert client.model == "auto"
    assert client.generate_text("prompt") == "actual output"
    assert client.model == "auto"


@pytest.mark.asyncio
async def test_concurrent_auto_model_receipts_never_cross_attribute(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime import model_manager as manager_module

    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="ollama-local", display_name="Ollama",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model=None, runtime_engine="ollama",
    )
    client = OpenAICompatibleRuntimeClient(
        model="auto", base_url="http://127.0.0.1:11434/v1", provider_name="ollama-local",
    )
    barrier = threading.Barrier(2)

    def execute(path, payload):
        barrier.wait(timeout=3.0)
        content = payload["messages"][0]["content"]
        suffix = "A" if "first" in content else "B"
        return {
            "model": f"model-{suffix}",
            "choices": [{"message": {"content": f"output-{suffix}"}}],
        }

    monkeypatch.setattr(client, "_request", execute)
    monkeypatch.setattr(manager, "select_provider", lambda *args, **kwargs: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: client)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    monkeypatch.setattr(manager, "_record_provider_result", lambda *a, **kw: None)
    results = await asyncio.gather(
        manager.generate_chat([{"role": "user", "content": "first"}], return_receipt=True),
        manager.generate_chat([{"role": "user", "content": "second"}], return_receipt=True),
    )
    assert [(x.text, x.model, x.runtime_engine) for x in results] == [
        ("output-A", "model-A", "ollama"),
        ("output-B", "model-B", "ollama"),
    ]
    assert client.model == "auto"


def test_native_generation_reports_its_loaded_model_at_execution() -> None:
    from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
        TransformersRuntime,
    )

    class Pipeline:
        tokenizer = SimpleNamespace(eos_token_id=0)

        def __call__(self, prompt, **kwargs):
            return [{"generated_text": prompt + " authentic completion"}]

    native = TransformersRuntime()
    native._transformers_available = True
    native._pipeline = Pipeline()
    native._generation_lock = threading.RLock()
    native.model_path = "gpt2"
    assert native.generate_text_with_model("prompt") == ("authentic completion", "gpt2")
    assert native.generate("prompt") == "authentic completion"


@pytest.mark.asyncio
async def test_native_model_fallback_drift_is_denied_before_receipt(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
        TransformersRuntime,
    )

    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="builtin_transformers",
        display_name="Transformers",
        endpoint_type=ProviderEndpointType.BUILTIN_TRANSFORMERS,
        model="approved-local-model",
        runtime_engine="transformers",
    )
    runtime = TransformersRuntime()
    monkeypatch.setattr(
        runtime, "generate_text_with_model",
        lambda prompt, **kwargs: ("generated text", "gpt2"),
    )
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    recorded = []
    monkeypatch.setattr(
        manager, "_record_provider_result",
        lambda provider, success, *args, **kwargs: recorded.append(success),
    )
    with pytest.raises(ProviderNotAvailable, match="executed_model_registry_identity_drift"):
        await manager.generate_chat(
            [{"role": "user", "content": "private prompt"}],
            return_receipt=True,
        )
    assert recorded == [False]


@pytest.mark.asyncio
async def test_native_relative_model_path_resolves_to_same_actual_model(monkeypatch, tmp_path) -> None:
    from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
        TransformersRuntime,
    )

    folder = tmp_path / "installed-model"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)
    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="builtin_transformers", display_name="Transformers",
        endpoint_type=ProviderEndpointType.BUILTIN_TRANSFORMERS,
        model="installed-model", runtime_engine="transformers",
    )
    runtime = TransformersRuntime()
    monkeypatch.setattr(
        runtime, "generate_text_with_model",
        lambda prompt, **kwargs: ("real text", str(folder.resolve())),
    )
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    successes = []
    monkeypatch.setattr(
        manager, "_record_provider_result",
        lambda provider, success, *args, **kwargs: successes.append(success),
    )
    receipt = await manager.generate_chat(
        [{"role": "user", "content": "hello"}], return_receipt=True,
    )
    assert receipt.text == "real text"
    assert receipt.model == str(folder.resolve())
    assert receipt.runtime_engine == "transformers"
    assert successes == [True]


@pytest.mark.asyncio
async def test_auto_native_receipt_uses_observed_model_not_auto(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
        TransformersRuntime,
    )

    manager = object.__new__(ModelManager)
    selection = RuntimeSelection(
        provider_id="builtin_transformers",
        display_name="Transformers",
        endpoint_type=ProviderEndpointType.BUILTIN_TRANSFORMERS,
        model="auto",
        runtime_engine="transformers",
    )
    runtime = TransformersRuntime()
    monkeypatch.setattr(
        runtime, "generate_text_with_model",
        lambda prompt, **kwargs: ("actual text", "gpt2"),
    )
    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: runtime)
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    monkeypatch.setattr(
        manager, "_get_breaker",
        lambda _: SimpleNamespace(
            allow_request=lambda: True,
            record_success=lambda: None,
            record_failure=lambda: None,
        ),
    )
    monkeypatch.setattr(manager, "_record_provider_result", lambda *a, **kw: None)
    receipt = await manager.generate_chat(
        [{"role": "user", "content": "hello"}], return_receipt=True,
    )
    assert receipt.text == "actual text"
    assert receipt.model == "gpt2"
    assert receipt.runtime_engine == "transformers"


def test_real_only_embedding_refuses_missing_model() -> None:
    manager = object.__new__(EmbeddingManager)
    manager.model_loaded = False
    manager.model = None
    manager._simple_embedding_fallback = lambda text: (_ for _ in ()).throw(
        AssertionError("Synthetic fallback must not be invoked")
    )
    with pytest.raises(EmbeddingFailed, match="embedding_model_unavailable"):
        manager.embed_authoritative("private input")


def test_real_only_embedding_refuses_failures_and_invalid_vectors() -> None:
    manager = object.__new__(EmbeddingManager)
    manager.model_loaded = True
    manager.model = object()
    manager._get_cached_embedding = lambda text: (_ for _ in ()).throw(
        AssertionError("Legacy cache cannot establish model provenance")
    )
    manager._compute_embedding = lambda text: [0.25, 0.75]
    assert manager.embed_authoritative("  sample  ") == [0.25, 0.75]
    manager._compute_embedding = lambda text: (_ for _ in ()).throw(RuntimeError("encoder"))
    with pytest.raises(EmbeddingFailed, match="embedding_model_execution_failed"):
        manager.embed_authoritative("sample")
    manager._compute_embedding = lambda text: [float("nan")]
    with pytest.raises(EmbeddingFailed, match="embedding_model_vector_invalid"):
        manager.embed_authoritative("sample")


@pytest.mark.asyncio
async def test_manager_embedding_uses_real_model_path_only() -> None:
    manager = object.__new__(ModelManager)
    loop_thread = threading.get_ident()
    calls = []

    def real_embedding(text):
        calls.append(threading.get_ident())
        return [0.4, 0.2]

    manager.embedding_manager = SimpleNamespace(
        model_name="local-embedding-model",
        model_loaded=True,
        model=object(),
        embed_authoritative=real_embedding,
        embed=lambda _: (_ for _ in ()).throw(
            AssertionError("Legacy synthetic embedding path invoked")
        ),
    )
    admission = _test_governed_admission()
    assert await manager.generate_embedding(
        "sample", execution_admission=admission
    ) == [0.4, 0.2]
    assert calls and calls[0] != loop_thread
    assert admission.meter.model_calls == 1
    with pytest.raises(ProviderNotAvailable, match="embedding_execution_options_unsupported"):
        await manager.generate_embedding(
            "sample", model="unlisted", execution_admission=admission
        )
    assert admission.meter.model_calls == 1


def test_model_manager_revalidates_registry_and_refreshes_endpoint_cache() -> None:
    endpoint = ProviderEndpoint(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url="http://127.0.0.1:11434/v1",
        default_model="model-a",
    )
    state = {"endpoint": endpoint}
    manager = object.__new__(ModelManager)
    manager.registry = SimpleNamespace(get_provider_endpoint=lambda _: state["endpoint"])
    manager._runtime_cache = {}
    manager._runtime_cache_endpoints = {}
    manager._runtime_cache_lock = threading.Lock()
    built = []

    def build(selected_endpoint):
        instance = object()
        built.append(instance)
        return instance

    manager._build_runtime = build
    selection = RuntimeSelection(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="model-a",
        base_url=endpoint.base_url,
    )
    first = manager.resolve_runtime(selection)
    assert manager.resolve_runtime(selection) is first
    assert len(built) == 1
    state["endpoint"] = replace(endpoint, base_url="http://127.0.0.1:1234/v1")
    with pytest.raises(ProviderNotAvailable, match="runtime_selection_registry_drift"):
        manager.resolve_runtime(selection)
    refreshed = manager.resolve_runtime(replace(selection, base_url=state["endpoint"].base_url))
    assert refreshed is not first and len(built) == 2
    state["endpoint"] = replace(state["endpoint"], enabled=False)
    with pytest.raises(ProviderNotAvailable, match="runtime_selection_registry_drift"):
        manager.resolve_runtime(replace(selection, base_url=state["endpoint"].base_url))


def test_credential_env_endpoints_are_rebuilt_instead_of_reusing_bearers() -> None:
    endpoint = ProviderEndpoint(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url="http://127.0.0.1:11434/v1",
        default_model="model-a",
        api_key_env="SOME_RUNTIME_CREDENTIAL_KEY",
    )
    manager = object.__new__(ModelManager)
    manager.registry = SimpleNamespace(get_provider_endpoint=lambda _: endpoint)
    manager._runtime_cache = {}
    manager._runtime_cache_endpoints = {}
    manager._runtime_cache_lock = threading.Lock()
    instances = []
    manager._build_runtime = lambda _: instances.append(object()) or instances[-1]
    selection = RuntimeSelection(
        provider_id="local",
        display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="model-a",
        base_url=endpoint.base_url,
    )
    assert manager.resolve_runtime(selection) is not manager.resolve_runtime(selection)
    assert len(instances) == 2
    assert manager._runtime_cache == {}


def test_transformers_constructor_does_not_spawn_warmup(monkeypatch):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)

    def forbidden(*args, **kwargs):
        pytest.fail("construction must not launch model loading")

    monkeypatch.setattr(module.TransformersRuntime, "warm", forbidden)
    monkeypatch.setattr(module.threading, "Thread", forbidden)
    runtime = module.TransformersRuntime(model_path="selected-local-model")
    assert runtime._pipeline is None
    assert runtime.model_path == "selected-local-model"


def test_governed_warm_never_downloads_or_tries_unselected_model(monkeypatch, tmp_path):
    import sys
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    selected = str(tmp_path / "selected")
    calls = []

    def unavailable(path, **kwargs):
        calls.append((path, kwargs))
        raise OSError("local model unavailable")

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "false")
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=unavailable),
        AutoModelForCausalLM=SimpleNamespace(from_pretrained=unavailable),
        pipeline=lambda *a, **kw: pytest.fail("unavailable model must not create a pipeline"),
    ))
    runtime = module.TransformersRuntime(model_path=selected)
    with pytest.raises(ProviderNotAvailable, match="native_authorized_model_unavailable"):
        runtime.generate_text_with_model("private input", required_model=selected)
    assert calls == [(selected, {"local_files_only": True})]
    assert runtime._pipeline is None


@pytest.mark.parametrize("load_succeeds", [False, True])
def test_governed_generation_never_invokes_stale_pipeline(monkeypatch, load_succeeds):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    runtime = module.TransformersRuntime(model_path="old-model")
    runtime._pipeline = lambda *args, **kwargs: pytest.fail("wrong model must not see prompt")
    calls = []

    def warm(model_path, *, exact_only, checkpoint=None):
        calls.append((model_path, exact_only))
        return load_succeeds

    monkeypatch.setattr(runtime, "warm", warm)
    with pytest.raises(ProviderNotAvailable, match="native_authorized_model_"):
        runtime.generate_text_with_model("private input", required_model="selected-model")
    assert calls == [("selected-model", True)]


def test_governed_generation_checks_deadline_after_loading_and_lock(monkeypatch):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    runtime = module.TransformersRuntime(model_path="selected-model")
    runtime._pipeline = lambda *args, **kwargs: pytest.fail("expired request must not generate")

    def expired():
        raise ProviderNotAvailable("governed_model_execution_deadline_exhausted")

    with pytest.raises(ProviderNotAvailable, match="execution_deadline_exhausted"):
        runtime.generate_text_with_model(
            "private input", required_model="selected-model", before_generate=expired,
        )


def test_native_lock_wait_observes_cancellation_without_acquiring():
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    attempts = []

    class ContendedLock:
        def acquire(self, *, timeout):
            attempts.append(timeout)
            return False

        def release(self):
            pytest.fail("must not release a lock that was never acquired")

    def checkpoint():
        if attempts:
            raise ProviderNotAvailable("governed_model_execution_cancelled")

    with pytest.raises(ProviderNotAvailable, match="execution_cancelled"):
        with module._checkpointed_lock(ContendedLock(), checkpoint):
            pytest.fail("cancelled worker must not enter the critical section")
    assert len(attempts) == 1


def test_cancelled_native_load_never_starts_next_loading_stage(monkeypatch):
    import sys
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    stopped = threading.Event()
    calls = []

    def tokenizer(path, **kwargs):
        calls.append(path)
        stopped.set()
        return object()

    def checkpoint():
        if stopped.is_set():
            raise ProviderNotAvailable("governed_model_execution_cancelled")

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=tokenizer),
        AutoModelForCausalLM=SimpleNamespace(
            from_pretrained=lambda *a, **kw: pytest.fail("cancelled load must not load model"),
        ),
        pipeline=lambda *a, **kw: pytest.fail("cancelled load must not create pipeline"),
    ))
    runtime = module.TransformersRuntime(model_path="selected-model")
    with pytest.raises(ProviderNotAvailable, match="execution_cancelled"):
        runtime.generate_text_with_model(
            "private input", required_model="selected-model", before_generate=checkpoint,
        )
    assert calls == ["selected-model"]
    assert runtime._pipeline is None


def test_native_generation_stopping_criteria_uses_host_checkpoint(monkeypatch):
    import sys
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    stopped = threading.Event()
    tokens = []

    def checkpoint():
        if stopped.is_set():
            raise ProviderNotAvailable("governed_model_execution_cancelled")

    class Pipeline:
        device = SimpleNamespace(type="cpu", index=None)
        tokenizer = SimpleNamespace(eos_token_id=0)

        def __call__(self, prompt, **kwargs):
            criteria = kwargs["stopping_criteria"]
            assert len(criteria) == 1
            assert criteria[0](None, None) is False
            tokens.append("first token")
            stopped.set()
            criteria[0](None, None)
            pytest.fail("stopped generation must not return a partial response")

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        StoppingCriteria=object, StoppingCriteriaList=list,
    ))
    runtime = module.TransformersRuntime(model_path="selected-model")
    runtime._pipeline = Pipeline()
    with pytest.raises(ProviderNotAvailable, match="execution_cancelled"):
        runtime.generate_text_with_model(
            "private input", required_model="selected-model", before_generate=checkpoint,
        )
    assert tokens == ["first token"]


@pytest.mark.parametrize("failure", ["constructor", "cancelled", "wrong_device", "fence"])
def test_governed_pipeline_placement_fences_even_before_publication(monkeypatch, failure):
    import sys
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    events = []
    stopped = threading.Event()
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    device = SimpleNamespace(type="cuda", index=2)
    runtime = module.TransformersRuntime(model_path="selected-model", device="cuda:2")

    def checkpoint():
        if stopped.is_set():
            raise ProviderNotAvailable("governed_model_execution_cancelled")

    def make_pipeline(*args, **kwargs):
        assert kwargs["device"] == 2
        assert runtime._generation_lock._is_owned()
        events.append("placement")
        if failure == "constructor":
            raise RuntimeError("constructor failed after enqueue")
        if failure == "cancelled":
            stopped.set()
        actual = SimpleNamespace(type="cuda", index=3) if failure == "wrong_device" else device
        return SimpleNamespace(device=actual)

    def synchronize(observed):
        assert observed is device
        assert runtime._generation_lock._is_owned()
        events.append("fence")
        if failure == "fence":
            raise RuntimeError("driver failure")

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        device=lambda kind, index=None: device if (kind, index) == ("cuda", 2) else pytest.fail("unexpected placement"),
        cuda=SimpleNamespace(is_available=lambda: True, synchronize=synchronize),
        float16=object(),
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=lambda *a, **kw: object()),
        AutoModelForCausalLM=SimpleNamespace(from_pretrained=lambda *a, **kw: object()),
        pipeline=make_pipeline,
    ))
    if failure == "constructor":
        assert runtime.warm("selected-model", exact_only=True, checkpoint=checkpoint) is False
    else:
        expected = "execution_cancelled" if failure == "cancelled" else "retirement_unverified"
        with pytest.raises(ProviderNotAvailable, match=expected):
            runtime.warm("selected-model", exact_only=True, checkpoint=checkpoint)
    assert events == ["placement", "fence"]
    assert runtime._pipeline is None
    assert module.TransformersRuntime._native_retirement_hold.is_set() == (
        failure in {"wrong_device", "fence"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["returned", "empty", "raised"])
async def test_compatibility_call_cannot_change_canonical_provider_health(monkeypatch, caplog, outcome):
    from ai_karen_engine.core.model_runtime.provider_health_monitor import (
        HealthStatus, ProviderHealthMonitor,
    )
    from ai_karen_engine.core.runtime.resilience.circuit_breaker import CircuitBreaker

    manager = object.__new__(ModelManager)
    monitor = ProviderHealthMonitor()
    manager.health_monitor = monitor
    selection = RuntimeSelection(
        provider_id="local", display_name="Local",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        model="registered-model", runtime_engine="ollama",
    )
    def generate(_prompt):
        if outcome == "raised":
            raise RuntimeError("private upstream exception body")
        return "" if outcome == "empty" else "plain compatibility response"

    monkeypatch.setattr(manager, "select_provider", lambda *a, **kw: selection)
    monkeypatch.setattr(manager, "resolve_runtime", lambda _: SimpleNamespace(generate_text=generate))
    monkeypatch.setattr(manager, "_provider_is_healthy", lambda _: True)
    compatibility = CircuitBreaker("compatibility.local", failure_threshold=1)
    canonical = CircuitBreaker("local", failure_threshold=1)
    keys = []
    def get_breaker(key):
        keys.append(key)
        return compatibility if key == "compatibility.local" else canonical

    monkeypatch.setattr(manager, "_get_breaker", get_breaker)
    if outcome == "raised":
        with pytest.raises(RuntimeError, match="private upstream exception body"):
            await manager.generate_chat([{"role": "user", "content": "hello"}])
    else:
        response = await manager.generate_chat([{"role": "user", "content": "hello"}])
        assert response == ("" if outcome == "empty" else "plain compatibility response")
    assert keys == ["compatibility.local"]
    assert canonical.failures == 0
    assert monitor.get_provider_health("local").health_status is HealthStatus.UNKNOWN
    assert "private upstream exception body" not in caplog.text


def test_compatibility_diagnostic_never_stores_raw_error(monkeypatch, caplog):
    from ai_karen_engine.core.model_runtime.provider_health_monitor import (
        HealthStatus, ProviderHealthMonitor,
    )
    manager = object.__new__(ModelManager)
    manager.health_monitor = ProviderHealthMonitor()
    manager._record_provider_result(
        "local", False, 0.0, error_message="private upstream exception body",
    )
    assert manager.health_monitor.get_provider_health("local").health_status is HealthStatus.UNKNOWN
    assert "private upstream exception body" not in caplog.text

@pytest.mark.parametrize("mismatch", ["path", "model", "tokenizer"])
def test_native_component_retirement_rejects_replaced_identity(monkeypatch, tmp_path, mismatch):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path=str(tmp_path / "selected"))
    active = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cpu"))
    runtime._pipeline = active
    target = str(tmp_path / "other") if mismatch == "path" else runtime.model_path
    expected = (
        object() if mismatch == "model" else active.model,
        object() if mismatch == "tokenizer" else active.tokenizer,
    )
    monkeypatch.setattr(runtime, "_synchronize_native_device", lambda _: pytest.fail("foreign retirement fenced device"))
    assert runtime.retire_generation_components(target, expected=expected) is False
    assert runtime._pipeline is active


@pytest.mark.parametrize("entrypoint", ["shutdown", "exact_components"])
def test_native_shutdown_fences_device_before_detaching_pipeline(monkeypatch, tmp_path, entrypoint):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path=str(tmp_path / "selected"))
    active = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cuda", index=2))
    runtime._pipeline = active
    observed = []

    def synchronize(device):
        assert runtime._generation_lock._is_owned()
        assert runtime._lock.locked()
        assert runtime._pipeline is active
        observed.append(device)

    monkeypatch.setattr(runtime, "_synchronize_native_device", synchronize)
    if entrypoint == "shutdown":
        runtime.shutdown()
    else:
        assert runtime.retire_generation_components(
            runtime.model_path, expected=(active.model, active.tokenizer),
        ) is True
    assert runtime._pipeline is None
    assert observed == [active.device]
    runtime.shutdown()
    assert observed == [active.device]
    # The runtime retains its selected path for a later authorized load.
    assert runtime.model_path == str(tmp_path / "selected")


@pytest.mark.parametrize("failure", ["driver", "unknown_device"])
def test_native_shutdown_retains_pipeline_on_uncertain_retirement(monkeypatch, failure):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module
    from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path="selected")
    active = SimpleNamespace(model=object(), tokenizer=object(), device=None)
    runtime._pipeline = active
    if failure == "driver":
        def fail(_device):
            raise RuntimeError("driver retirement failure")
        monkeypatch.setattr(runtime, "_synchronize_native_device", fail)
    with pytest.raises(NativeRetirementUnverified):
        runtime.shutdown()
    assert runtime._pipeline is active
    assert module.TransformersRuntime._native_retirement_hold.is_set()
    other = module.TransformersRuntime(model_path="other")
    with pytest.raises(ProviderNotAvailable, match="native_device_retirement_hold"):
        other.warm("other", exact_only=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["load", "borrow"])
async def test_native_shutdown_waits_for_existing_runtime_owner(monkeypatch, owner):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path="selected")
    active = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cpu"))
    runtime._pipeline = active
    entered = threading.Event()
    retiring = threading.Event()
    release = threading.Event()
    observed = threading.Event()

    def hold():
        # Simulate actual loader lock ownership or use the real borrow API.
        context = (
            runtime._lock if owner == "load" else
            runtime.borrow_generation_components(
                "selected", expected=(active.model, active.tokenizer),
            )
        )
        with context:
            entered.set()
            assert release.wait(5)
            assert runtime._pipeline is active

    def synchronize(_device):
        assert release.is_set()
        observed.set()

    def retire():
        retiring.set()
        runtime.shutdown()

    monkeypatch.setattr(runtime, "_synchronize_native_device", synchronize)
    holding = asyncio.create_task(asyncio.to_thread(hold))
    retirement = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        retirement = asyncio.create_task(asyncio.to_thread(retire))
        assert await asyncio.to_thread(retiring.wait, 5)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(retirement), timeout=0.15)
        assert not observed.is_set()
        assert runtime._pipeline is active
    finally:
        release.set()
        await asyncio.wait_for(holding, timeout=5)
        if retirement is not None:
            await asyncio.wait_for(retirement, timeout=5)
    assert observed.is_set()
    assert runtime._pipeline is None

def _native_cache_fixture(monkeypatch):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    endpoint = ProviderEndpoint(
        provider_id="native", display_name="Native",
        endpoint_type=ProviderEndpointType.BUILTIN_TRANSFORMERS,
        default_model="model-a",
    )
    state = {"endpoint": endpoint}
    manager = object.__new__(ModelManager)
    manager.registry = SimpleNamespace(get_provider_endpoint=lambda _: state["endpoint"])
    manager._runtime_cache = {}
    manager._runtime_cache_endpoints = {}
    manager._runtime_cache_lock = threading.Lock()
    built = []

    def build(selected):
        runtime = module.TransformersRuntime(model_path=selected.default_model)
        built.append(runtime)
        return runtime

    manager._build_runtime = build
    selection = RuntimeSelection(
        provider_id="native", display_name="Native",
        endpoint_type=ProviderEndpointType.BUILTIN_TRANSFORMERS, model="model-a",
    )
    runtime = manager.resolve_runtime(selection)
    active = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cpu"))
    runtime._pipeline = active
    state["endpoint"] = replace(endpoint, default_model="model-b")
    return manager, runtime, active, replace(selection, model="model-b"), built


def test_native_cache_replacement_disables_superseded_runtime(monkeypatch):
    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)
    # A scoped specialist borrow is not an unscoped compatibility exposure.
    with runtime.borrow_generation_components("model-a"):
        assert runtime.generation_components()[:2] == (active.model, active.tokenizer)
        with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_busy"):
            manager.resolve_runtime(selection)
    replacement = manager.resolve_runtime(selection)
    assert len(built) == 2 and replacement is not runtime
    assert runtime._pipeline is None
    assert manager.resolve_runtime(selection) is replacement
    with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_retired"):
        runtime.warm("model-a", exact_only=True)
    with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_retired"):
        runtime.generation_components()
    with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_retired"):
        with runtime.borrow_generation_components("model-a"):
            pytest.fail("retired runtime borrowed")


def test_native_cache_replacement_denies_unscoped_component_exposure(monkeypatch):
    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)
    assert runtime.generation_components()[:2] == (active.model, active.tokenizer)
    with pytest.raises(ProviderNotAvailable, match="native_runtime_component_references_unverified"):
        manager.resolve_runtime(selection)
    assert runtime._pipeline is active
    assert manager._runtime_cache["native"] is runtime
    assert len(built) == 1


def test_native_cache_replacement_preserves_owner_on_failed_retirement(monkeypatch):
    from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified

    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)

    def fail(_device):
        raise RuntimeError("device failure")

    monkeypatch.setattr(runtime, "_synchronize_native_device", fail)
    with pytest.raises(NativeRetirementUnverified):
        manager.resolve_runtime(selection)
    assert manager._runtime_cache["native"] is runtime
    assert runtime._pipeline is active
    assert len(built) == 1


@pytest.mark.asyncio
async def test_native_cache_replacement_never_synchronizes_cuda_on_event_loop(monkeypatch):
    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)
    active.device = SimpleNamespace(type="cuda", index=2)
    loop_thread = threading.get_ident()
    observed = []

    def synchronize(device):
        assert device is active.device
        observed.append(threading.get_ident())

    monkeypatch.setattr(runtime, "_synchronize_native_device", synchronize)
    with pytest.raises(ProviderNotAvailable, match="native_runtime_retirement_requires_worker"):
        manager.resolve_runtime(selection)
    assert not observed
    assert runtime._pipeline is active
    replacement = await asyncio.to_thread(manager.resolve_runtime, selection)
    assert len(built) == 2 and replacement is not runtime
    assert observed and observed[0] != loop_thread


def test_native_cache_replacement_does_not_wait_for_loader(monkeypatch):
    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)
    with runtime._lock:
        with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_busy"):
            manager.resolve_runtime(selection)
        assert manager._runtime_cache["native"] is runtime
        assert runtime._pipeline is active
        assert len(built) == 1
    assert manager.resolve_runtime(selection) is not runtime


def test_native_cache_replacement_does_not_wait_for_another_resolver(monkeypatch):
    manager, runtime, active, selection, built = _native_cache_fixture(monkeypatch)
    with manager._runtime_cache_lock:
        with pytest.raises(ProviderNotAvailable, match="model_runtime_cache_busy"):
            manager.resolve_runtime(selection)
    assert runtime._pipeline is active
    assert len(built) == 1

def test_native_generation_identity_is_nonowning_and_rejects_same_path_replacement(monkeypatch):
    import gc
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    class Component:
        pass

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path="selected")
    runtime._pipeline = SimpleNamespace(
        model=Component(), tokenizer=Component(), device=SimpleNamespace(type="cpu"),
    )
    with runtime.borrow_generation_components("selected"):
        identity = runtime.capture_generation_identity("selected")
    with runtime.borrow_generation_components("selected", expected=identity):
        pass
    runtime.shutdown()
    gc.collect()
    assert identity.model() is None and identity.tokenizer() is None
    runtime._pipeline = SimpleNamespace(
        model=Component(), tokenizer=Component(), device=SimpleNamespace(type="cpu"),
    )
    with pytest.raises(ProviderNotAvailable, match="identity_drift"):
        with runtime.borrow_generation_components("selected", expected=identity):
            pytest.fail("expired model identity admitted")


def test_native_generation_identity_requires_live_borrow(monkeypatch):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    runtime = module.TransformersRuntime(model_path="selected")
    runtime._pipeline = SimpleNamespace(model=object(), tokenizer=object())
    with pytest.raises(ProviderNotAvailable, match="identity_drift"):
        runtime.capture_generation_identity("selected")
    with runtime.borrow_generation_components("selected"):
        with pytest.raises(ProviderNotAvailable, match="component_references_unverified"):
            runtime.capture_generation_identity("selected")


@pytest.mark.parametrize("component", ["model", "tokenizer"])
def test_native_generation_identity_rejects_replaced_live_component(monkeypatch, component):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    class Component:
        pass

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    runtime = module.TransformersRuntime(model_path="selected")
    active = SimpleNamespace(model=Component(), tokenizer=Component())
    runtime._pipeline = active
    original = getattr(active, component)
    with runtime.borrow_generation_components("selected"):
        identity = runtime.capture_generation_identity("selected")
    setattr(active, component, Component())
    assert original is not getattr(active, component)
    with pytest.raises(ProviderNotAvailable, match="identity_drift"):
        with runtime.borrow_generation_components("selected", expected=identity):
            pytest.fail("changed component admitted")


@pytest.mark.parametrize("outcome", ["retired", "unscoped", "device_failure"])
def test_native_retarget_retires_before_loading_next_model(monkeypatch, outcome):
    import sys
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module
    from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    monkeypatch.setattr(module.TransformersRuntime, "_native_retirement_hold", threading.Event())
    runtime = module.TransformersRuntime(model_path="old")
    old = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cpu"))
    runtime._pipeline = old
    events = []

    def synchronize(device):
        assert runtime._pipeline is old
        assert runtime._generation_lock._is_owned()
        assert runtime._lock.locked()
        assert device is old.device
        events.append("retire")
        if outcome == "device_failure":
            raise RuntimeError("driver failure")

    def load(path, **kwargs):
        assert runtime._pipeline is None
        assert path == "new"
        assert kwargs["local_files_only"] is True
        events.append("load")
        return object()

    def pipeline(*args, **kwargs):
        events.append("publish")
        return SimpleNamespace(
            model=kwargs["model"], tokenizer=kwargs["tokenizer"],
            device=SimpleNamespace(type="cpu"),
        )

    monkeypatch.setattr(runtime, "_synchronize_native_device", synchronize)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=load),
        AutoModelForCausalLM=SimpleNamespace(from_pretrained=load),
        pipeline=pipeline,
    ))
    if outcome == "unscoped":
        runtime.generation_components()
        with pytest.raises(ProviderNotAvailable, match="component_references_unverified"):
            runtime.warm("new", exact_only=True)
        assert events == []
    elif outcome == "device_failure":
        with pytest.raises(NativeRetirementUnverified):
            runtime.warm("new", exact_only=True)
        assert events == ["retire"]
    else:
        assert runtime.warm("new", exact_only=True) is True
        assert events == ["retire", "load", "load", "publish"]
        assert runtime.model_path == "new"
        assert runtime._pipeline is not old
        return
    assert runtime._pipeline is old and runtime.model_path == "old"


@pytest.mark.parametrize("operation", ["warm", "shutdown", "retire"])
def test_native_retirement_inside_borrow_rejects_lock_order_reversal(monkeypatch, operation):
    from ai_karen_engine.core.model_runtime.providers import transformers_runtime as module

    monkeypatch.setattr(module, "_lazy_import_transformers", lambda: True)
    runtime = module.TransformersRuntime(model_path="selected")
    active = SimpleNamespace(model=object(), tokenizer=object(), device=SimpleNamespace(type="cpu"))
    runtime._pipeline = active
    with runtime.borrow_generation_components("selected") as pair:
        with pytest.raises(ProviderNotAvailable, match="native_runtime_cache_busy"):
            if operation == "warm":
                runtime.warm("other", exact_only=True)
            elif operation == "shutdown":
                runtime.shutdown()
            else:
                runtime.retire_generation_components("selected", expected=pair)
    assert runtime._pipeline is active
