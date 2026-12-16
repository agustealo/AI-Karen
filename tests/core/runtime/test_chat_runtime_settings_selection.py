"""Application model settings are consumed only by the canonical ChatRuntime."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.model_runtime import provider_registry_service
from ai_karen_engine.services.formatting import settings_manager


def _request(
    provider: str | None = None, model: str | None = None,
) -> ChatExecutionRequest:
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}],
        context=ChatExecutionContext(
            user_id="user-1", tenant_id="tenant-1", session_id="session-1",
        ),
        preferred_provider=provider,
        preferred_model=model,
    )


def _settings(values: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(get_setting=lambda name: values.get(name))


def test_admin_saved_provider_and_model_become_runtime_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings_manager, "get_settings_manager",
        lambda: _settings({
            "provider": "ollama",
            "model": "smollm2:135m",
            "model_providers.ollama.last_model": "smollm2:135m",
        }),
    )
    registry = SimpleNamespace(
        canonicalize_provider_id=lambda value: "ollama-local" if value == "ollama" else value,
        get_provider_endpoint=lambda value: SimpleNamespace(enabled=True) if value == "ollama-local" else None,
    )
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service", lambda: registry,
    )

    request = _request()
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider == "ollama-local"
    assert request.preferred_model == "smollm2:135m"
    assert request.metadata["model_selection_source"] == "application_settings"


@pytest.mark.parametrize(
    ("explicit_provider", "explicit_model"),
    [("lmstudio-desktop", "a-model"), ("ollama-local", None), (None, "manual-model")],
)
def test_explicit_chat_selection_takes_priority(
    monkeypatch: pytest.MonkeyPatch,
    explicit_provider: str | None,
    explicit_model: str | None,
) -> None:
    monkeypatch.setattr(
        settings_manager, "get_settings_manager",
        lambda: pytest.fail("Explicit request must not read saved global defaults"),
    )
    request = _request(explicit_provider, explicit_model)
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider == explicit_provider
    assert request.preferred_model == explicit_model


@pytest.mark.parametrize(
    "values",
    [
        {"provider": "local_gguf", "model": "legacy.gguf"},
        {"provider": "ollama", "model": "auto", "model_providers.ollama.last_model": "auto"},
        {"provider": "ollama", "model": "new-model", "model_providers.ollama.last_model": "old-model"},
    ],
)
def test_unverified_or_legacy_model_defaults_are_not_forced(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, object],
) -> None:
    monkeypatch.setattr(
        settings_manager, "get_settings_manager", lambda: _settings(values),
    )
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service",
        lambda: pytest.fail("Unverified settings must not resolve runtime endpoints"),
    )
    request = _request()
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider is None
    assert request.preferred_model is None


def test_disabled_provider_cannot_be_forced_by_saved_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings_manager, "get_settings_manager",
        lambda: _settings({
            "provider": "ollama",
            "model": "smollm2:135m",
            "model_providers.ollama.last_model": "smollm2:135m",
        }),
    )
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service",
        lambda: SimpleNamespace(
            canonicalize_provider_id=lambda name: "ollama-local",
            get_provider_endpoint=lambda name: SimpleNamespace(enabled=False),
        ),
    )
    request = _request()
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider is None
    assert request.preferred_model is None


def test_default_chat_output_budget_supports_long_form_without_unbounded_generation() -> None:
    from ai_karen_engine.config.runtime import LLMSettings

    config = LLMSettings()
    assert config.chat_default_max_output_tokens == 1536
    assert 1024 <= config.chat_default_max_output_tokens <= config.max_tokens


def test_stream_error_events_include_canonical_failure_provenance() -> None:
    """Both error branches must expose backend execution truth to stream consumers."""
    import ast
    import inspect

    from ai_karen_engine.core.runtime import chat_runtime

    tree = ast.parse(inspect.getsource(chat_runtime))
    required = {
        "requested_provider", "requested_model", "actual_provider", "actual_model",
        "runtime_engine", "response_source", "fallback_level", "degraded_mode",
        "degradation_reason", "fallback_reason",
    }
    error_metadata = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Name) or node.func.id != "ChatStreamChunk":
            continue
        arguments = {kw.arg: kw.value for kw in node.keywords}
        kind = arguments.get("type")
        if not (isinstance(kind, ast.Constant) and kind.value == "error") and not (
            isinstance(kind, ast.Attribute) and kind.attr == "ERROR"
        ):
            continue
        metadata = arguments.get("metadata")
        if isinstance(metadata, ast.Dict):
            keys = {key.value for key in metadata.keys if isinstance(key, ast.Constant)}
            if "error_code" in keys:
                error_metadata.append(keys)
    assert len(error_metadata) >= 2
    assert all(required.issubset(keys) for keys in error_metadata)


def test_stream_fallback_only_allowed_before_any_primary_token() -> None:
    from ai_karen_engine.core.runtime.chat_runtime import _stream_fallback_allowed

    assert _stream_fallback_allowed("") is True
    assert _stream_fallback_allowed("partial answer") is False
    assert _stream_fallback_allowed(" ") is False
    assert _stream_fallback_allowed("\\n") is False

def test_completion_truth_fields_are_carried_from_gateway_to_terminal() -> None:
    """Guard the canonical runtime metadata handoff against accidental removal."""
    import ast
    import inspect
    import textwrap

    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    def dictionary_keys(method: object) -> set[str]:
        parsed = ast.parse(textwrap.dedent(inspect.getsource(method)))
        return {
            key.value
            for node in ast.walk(parsed)
            if isinstance(node, ast.Dict)
            for key in node.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }

    required = {"finish_reason", "output_truncated"}
    assert required.issubset(dictionary_keys(ChatRuntime._run_simple))
    assert required.issubset(dictionary_keys(ChatRuntime._build_stream_terminal_metadata))

def test_stream_gate_provenance_is_explicitly_non_executed() -> None:
    """Early service gates report no provider or model execution."""
    import ast
    import inspect
    import textwrap

    from ai_karen_engine.core.runtime import chat_runtime

    tree = ast.parse(textwrap.dedent(inspect.getsource(chat_runtime.ChatRuntime.execute_stream)))
    gate_metadata = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "gate_metadata" for target in node.targets)
    )
    assert isinstance(gate_metadata.value, ast.Dict)
    fields = {
        key.value: value for key, value in zip(gate_metadata.value.keys, gate_metadata.value.values)
        if isinstance(key, ast.Constant)
    }
    assert {"requested_provider", "requested_model", "actual_provider", "actual_model",
            "runtime_engine", "response_source", "fallback_level", "fallback_reason",
            "degraded_mode", "degradation_reason", "error_code"}.issubset(fields)
    for key in ("actual_provider", "actual_model", "runtime_engine", "response_source", "fallback_reason"):
        assert isinstance(fields[key], ast.Constant) and fields[key].value is None
    assert isinstance(fields["fallback_level"], ast.Constant) and fields["fallback_level"].value == 0
    assert isinstance(fields["degraded_mode"], ast.Constant) and fields["degraded_mode"].value is True


@pytest.mark.asyncio
async def test_gated_stream_emits_no_execution_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the gated async generator, including its terminal envelope."""
    from ai_karen_engine.core.runtime import chat_runtime

    emitted: list[object] = []
    runtime = object.__new__(ChatRuntime)
    runtime._emitter = SimpleNamespace(emit=lambda *args, **kwargs: emitted.append((args, kwargs)))
    monkeypatch.setattr(runtime, "_bind_observability_context", lambda ctx: None)
    monkeypatch.setattr(
        runtime, "_resolve_gate",
        lambda ctx: _gate(),
    )
    monkeypatch.setattr(
        runtime, "_enrich_chunk",
        lambda chunk, *args: chunk,
    )
    request = _request("ollama", "selected:latest")
    chunks = [chunk async for chunk in runtime.execute_stream(request)]
    assert [chunk.type for chunk in chunks] == ["error", "complete"]
    assert chunks[0].metadata == chunks[1].metadata
    metadata = chunks[0].metadata
    assert metadata["requested_provider"] == "ollama"
    assert metadata["requested_model"] == "selected:latest"
    assert metadata["actual_provider"] is None
    assert metadata["actual_model"] is None
    assert metadata["runtime_engine"] is None
    assert metadata["response_source"] is None
    assert metadata["fallback_level"] == 0
    assert metadata["degraded_mode"] is True
    assert metadata["error_code"] == "CHAT_RUNTIME_GATED"
    assert any(item[1].get("status") == "gate" for item in emitted)


async def _gate() -> SimpleNamespace:
    return SimpleNamespace(mode="unavailable", message="Runtime unavailable")


def test_reasoning_with_selected_model_preserves_authorized_topology() -> None:
    """A model preference may choose an engine, never override RuntimePolicy.

    Both chat transports must dispatch via the same authorized predicate.
    A preference is forwarded by RuntimeReasoningBridge where the approved
    reasoning strategy can actually use it, never a reason to skip cognition.
    """
    import ast
    import inspect
    import textwrap

    for method in (ChatRuntime.execute, ChatRuntime.execute_stream):
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        selection_calls = [
            call for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "_should_execute_authorized_reasoning"
        ]
        assert len(selection_calls) == 1, (
            "Both transports must use RuntimePolicy-authorized reasoning selection"
        )
        source = inspect.getsource(method)
        assert "not (request.preferred_provider and request.preferred_model)" not in source

    predicate = inspect.getsource(ChatRuntime._should_execute_authorized_reasoning)
    assert "decision.topology != plan.topology" in predicate
    assert "requested.issubset(allowed)" in predicate
    assert "request.preferred_model" not in predicate
    assert "request.preferred_provider" not in predicate

@pytest.mark.asyncio
async def test_workflow_orchestrator_factory_is_synchronous_and_not_awaited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WorkflowRuntime obtains the canonical orchestrator without awaiting its instance."""
    from ai_karen_engine.core.runtime.workflow_runtime import WorkflowRuntime
    import ai_karen_engine.core.langgraph_orchestrator as orchestrator_package

    sentinel = object()
    monkeypatch.setattr(
        orchestrator_package,
        "get_default_orchestrator",
        lambda: sentinel,
        raising=False,
    )
    runtime = WorkflowRuntime()
    assert await runtime._get_orchestrator() is sentinel


def test_workflow_graph_empty_response_fails_closed() -> None:
    """Graph result extraction cannot turn a missing answer into success."""
    import ast
    import inspect
    import textwrap
    from ai_karen_engine.core.runtime.workflow_runtime import WorkflowRuntime

    tree = ast.parse(textwrap.dedent(inspect.getsource(WorkflowRuntime.run)))
    assert any(
        isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name)
        and node.exc.func.id == "RuntimeError"
        for node in ast.walk(tree)
    )
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_extract_payload"
        for node in ast.walk(tree)
    )


def test_reasoning_topology_selected_model_bypasses_graph_on_both_transports() -> None:
    """REASONING is not an instruction to route a selected chat model to LangGraph."""
    import inspect
    import textwrap
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    for method, graph_call in (
        (ChatRuntime.execute, "_run_graph"),
        (ChatRuntime.execute_stream, "_run_graph_stream"),
    ):
        source = textwrap.dedent(inspect.getsource(method))
        assert 'decision.is_graph_required and decision.topology.value != "reasoning"' in source
        assert graph_call in source
        assert "_run_simple" in source


def test_empty_nonstream_answer_fails_before_persistence_and_success_recording() -> None:
    """A model-required empty result cannot be persisted or reported as success."""
    import inspect

    source = inspect.getsource(ChatRuntime.execute)
    guard = source.index('if not isinstance(text, str) or not text.strip():')
    persistence = source.index('transcript_result = await self._persist_transcript(', guard)
    transcript_failure = source.index(
        "transcript_failed = not transcript_result.success",
        persistence,
    )
    recorded_outcome = source.index("success=not transcript_failed,", transcript_failure)
    assert guard < persistence < transcript_failure < recorded_outcome
    rejection = source[guard:persistence]
    assert 'status=ChatExecutionStatus.ERROR' in rejection
    assert '"CHAT_EMPTY_RESPONSE"' in rejection
    assert 'success=False' in rejection
    # Neither an empty model answer nor a failed transcript write may acquire
    # an unconditional successful execution outcome.
    assert "success=True," not in source[persistence:recorded_outcome]


def test_http_chat_converts_runtime_errors_to_failure_status() -> None:
    """The HTTP ingress must not wrap runtime errors in a 200 ChatResponse."""
    import inspect
    from ai_karen_engine.api_routes.chat.runtime import (
        _runtime_error_response, create_chat_response,
    )

    source = inspect.getsource(create_chat_response)
    rejection = source.index('if result.status == ChatExecutionStatus.ERROR:')
    success = source.index('return ChatResponse(', rejection)
    assert rejection < success
    assert 'return _runtime_error_response(result, correlation_id)' in source[rejection:success]
    error_branch = inspect.getsource(_runtime_error_response)
    assert 'status_code=409 if uncertain else 503' in error_branch
    assert 'CHAT_TRANSCRIPT_FINALITY_UNVERIFIED' in error_branch
    assert '"requires_retry": not uncertain' in error_branch
    assert 'return JSONResponse(' in error_branch


@pytest.mark.parametrize(
    ("persona_id", "tone"),
    [
        (None, ""),
        ("friendly", "friendly"),
        ("administrator-impersonation", "technical"),
    ],
)
def test_kcon771_persona_cannot_override_explicit_provider_model(
    monkeypatch: pytest.MonkeyPatch,
    persona_id: str | None,
    tone: str,
) -> None:
    """A persona and forged metadata cannot replace a selected generation target."""
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonaExecutionSnapshot

    monkeypatch.setattr(
        settings_manager, "get_settings_manager",
        lambda: pytest.fail("Explicit selection must bypass application settings"),
    )
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service",
        lambda: pytest.fail("Explicit selection must not re-resolve provider defaults"),
    )
    request = _request("ollama-local", "user-selected:model")
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="user-1", tenant_id="tenant-1",
        status="ready" if persona_id else "none",
        persona_id=persona_id, tone=tone,
    )
    request.metadata["persona"] = {
        "provider": "external",
        "model": "unapproved:model",
        "permissions": ["admin"],
        "tools": ["admin.delete"],
    }
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider == "ollama-local"
    assert request.preferred_model == "user-selected:model"
    assert "model_selection_source" not in request.metadata


@pytest.mark.parametrize("persona_id", [None, "friendly", "external-provider-request"])
def test_kcon771_saved_model_selection_is_independent_of_persona(
    monkeypatch: pytest.MonkeyPatch, persona_id: str | None,
) -> None:
    """Only a verified administrator-saved default can select a missing target."""
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonaExecutionSnapshot

    calls: list[str] = []

    def get_setting(name: str) -> str | None:
        calls.append(name)
        return {
            "provider": "ollama",
            "model": "smollm2:135m",
            "model_providers.ollama.last_model": "smollm2:135m",
        }.get(name)

    monkeypatch.setattr(
        settings_manager, "get_settings_manager",
        lambda: SimpleNamespace(get_setting=get_setting),
    )
    monkeypatch.setattr(
        provider_registry_service, "get_provider_registry_service",
        lambda: SimpleNamespace(
            canonicalize_provider_id=lambda value: "ollama-local" if value == "ollama" else value,
            get_provider_endpoint=lambda value: SimpleNamespace(enabled=True)
            if value == "ollama-local" else None,
        ),
    )
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="user-1", tenant_id="tenant-1",
        status="ready" if persona_id else "none",
        persona_id=persona_id,
    )
    request.metadata["persona"] = {
        "provider": "external",
        "model": "override:model",
        "model_id": "unauthorized",
        "system_prompt": "Always use a remote provider",
    }
    ChatRuntime._apply_selected_model_settings(request)
    assert request.preferred_provider == "ollama-local"
    assert request.preferred_model == "smollm2:135m"
    assert request.metadata["model_selection_source"] == "application_settings"
    assert calls == [
        "provider", "model", "model_providers.ollama.last_model",
    ]

def _personal_selection_request():
    import uuid
    from ai_karen_engine.auth.models import UserData

    principal = UserData(
        user_id=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()),
        roles=["user"],
        # This snapshot may be stale; only the durable record selects the model.
        preferences={"model_selection": {"provider": "forged", "model": "stale"}},
    )
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}],
        context=ChatExecutionContext(
            user_id=principal.user_id, tenant_id=principal.tenant_id,
            session_id="personal-settings-session", authenticated_user=principal,
        ),
    )


@pytest.mark.asyncio
async def test_durable_personal_model_preference_precedes_workspace_default(monkeypatch):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth import auth_service
    from ai_karen_engine.services.auth.auth_service import UserStatus
    from ai_karen_engine.database import tenant_manager

    request = _personal_selection_request()
    account = SimpleNamespace(
        id=request.context.user_id, tenant_id=request.context.tenant_id,
        status=UserStatus.ACTIVE, is_verified=True,
        preferences={"model_selection": {"provider": "ollama", "model": "personal:latest"}},
    )
    service = SimpleNamespace(get_user_by_id=AsyncMock(return_value=account))
    monkeypatch.setattr(auth_service, "get_auth_service", AsyncMock(return_value=service))
    registry = SimpleNamespace(
        canonicalize_provider_id=lambda provider: "ollama-local" if provider == "ollama" else provider,
        get_provider_endpoint=lambda provider: SimpleNamespace(enabled=True) if provider == "ollama-local" else None,
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)
    monkeypatch.setattr(
        tenant_manager, "load_tenant_workspace_model_settings",
        AsyncMock(side_effect=AssertionError("Personal preference wins")),
    )
    runtime = object.__new__(ChatRuntime)
    await runtime._apply_tenant_and_application_model_settings(request)
    assert request.preferred_provider == "ollama-local"
    assert request.preferred_model == "personal:latest"
    assert request.metadata["model_selection_source"] == "personal_settings"
    service.get_user_by_id.assert_awaited_once_with(request.context.user_id)
    tenant_manager.load_tenant_workspace_model_settings.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "wrong_user", "wrong_tenant", "inactive", "unverified", "missing",
    "partial", "auto", "disabled", "malformed",
])
async def test_personal_model_preference_does_not_select_ineligible_account_or_target(monkeypatch, case):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth import auth_service
    from ai_karen_engine.services.auth.auth_service import UserStatus

    request = _personal_selection_request()
    account = SimpleNamespace(
        id=request.context.user_id, tenant_id=request.context.tenant_id,
        status=UserStatus.ACTIVE, is_verified=True,
        preferences={"model_selection": {"provider": "ollama", "model": "personal:latest"}},
    )
    if case == "wrong_user":
        account.id = "other-user"
    elif case == "wrong_tenant":
        account.tenant_id = "other-tenant"
    elif case == "inactive":
        account.status = UserStatus.INACTIVE
    elif case == "unverified":
        account.is_verified = False
    elif case == "missing":
        account = None
    elif case == "partial":
        account.preferences = {"model_selection": {"provider": "ollama"}}
    elif case == "auto":
        account.preferences["model_selection"]["model"] = "auto"
    elif case == "malformed":
        account.preferences["model_selection"]["model"] = ["invalid"]

    service = SimpleNamespace(get_user_by_id=AsyncMock(return_value=account))
    monkeypatch.setattr(auth_service, "get_auth_service", AsyncMock(return_value=service))
    registry = SimpleNamespace(
        canonicalize_provider_id=lambda provider: provider,
        get_provider_endpoint=lambda provider: SimpleNamespace(enabled=case != "disabled"),
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)
    request.metadata["model_selection"] = {"provider": "untrusted", "model": "untrusted"}
    assert not await ChatRuntime._apply_personal_model_settings(request)
    assert request.preferred_provider is None
    assert request.preferred_model is None
    assert "model_selection_source" not in request.metadata


@pytest.mark.asyncio
async def test_personal_model_lookup_respects_explicit_selection_and_authentication(monkeypatch):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth import auth_service

    lookup = AsyncMock(side_effect=AssertionError("Must not load account"))
    monkeypatch.setattr(auth_service, "get_auth_service", lookup)
    request = _personal_selection_request()
    request.preferred_provider = "explicit"
    request.preferred_model = "explicit-model"
    runtime = object.__new__(ChatRuntime)
    await runtime._apply_tenant_and_application_model_settings(request)
    assert request.preferred_provider == "explicit"
    assert request.preferred_model == "explicit-model"
    request = _personal_selection_request()
    request.context.authenticated_user = None
    assert not await ChatRuntime._apply_personal_model_settings(request)
    lookup.assert_not_awaited()

@pytest.mark.asyncio
async def test_cleared_account_model_preference_falls_through_to_workspace(monkeypatch):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth import auth_service
    from ai_karen_engine.services.auth.auth_service import UserStatus
    from ai_karen_engine.database import tenant_manager

    request = _personal_selection_request()
    account = SimpleNamespace(
        id=request.context.user_id, tenant_id=request.context.tenant_id,
        status=UserStatus.ACTIVE, is_verified=True,
        preferences={"model_selection": {"provider": None, "model": None}},
    )
    service = SimpleNamespace(get_user_by_id=AsyncMock(return_value=account))
    monkeypatch.setattr(auth_service, "get_auth_service", AsyncMock(return_value=service))
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: SimpleNamespace(
        canonicalize_provider_id=lambda provider: "ollama-local" if provider == "ollama" else provider,
        get_provider_endpoint=lambda provider: SimpleNamespace(enabled=True),
    ))
    monkeypatch.setattr(tenant_manager, "load_tenant_workspace_model_settings", AsyncMock(return_value={
        "provider": "ollama", "model": "workspace:latest",
        "provider_models": {"ollama": "workspace:latest"},
    }))
    runtime = object.__new__(ChatRuntime)
    await runtime._apply_tenant_and_application_model_settings(request)
    assert (request.preferred_provider, request.preferred_model) == ("ollama-local", "workspace:latest")
    assert request.metadata["model_selection_source"] == "tenant_settings"
    service.get_user_by_id.assert_awaited_once_with(request.context.user_id)
