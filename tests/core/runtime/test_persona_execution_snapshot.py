"""One server-resolved persona per turn; never trust client persona metadata."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai_karen_engine.core.context.contracts import (
    CognitiveContext,
    ContextRequirement,
    ContextRequirements,
    EvidenceSource,
)
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
    PersonaExecutionSnapshot,
)
from ai_karen_engine.core.runtime.evidence_resolver import RuntimeEvidenceResolver
from ai_karen_engine.core.persona.contracts import Persona, UserPersonaPreferences
from ai_karen_engine.services.persona.persona_service import PersonaService


def _request():
    context = ChatExecutionContext(user_id="u1", tenant_id="t1", session_id="s1")
    context.require_authenticated_user = lambda: SimpleNamespace(
        user_id="u1", tenant_id="t1"
    )
    return ChatExecutionRequest(
        context=context,
        messages=[{"role": "user", "content": "Design this brand"}],
        metadata={"persona_id": "forged-client-persona"},
    )


@pytest.mark.asyncio
async def test_backend_selection_is_frozen_despite_concurrent_switch():
    request = _request()
    selected = SimpleNamespace(
        id="Troy", is_active=True, is_system_persona=False,
        name="Troy", description="Design assistance",
        domain_knowledge=["Brand strategy", "Typography"],
        updated_at="2026-12-01T12:00:00+00:00",
        default_tone=SimpleNamespace(value="professional"),
        default_verbosity=SimpleNamespace(value="balanced"),
        default_language=SimpleNamespace(value="en-US"),
    )
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    service.get_user_preferences = AsyncMock(return_value=SimpleNamespace(
        user_id="u1", tenant_id="t1", active_persona_id="Troy", revision=7,
        enable_persona_memory_filtering=False, cross_persona_memory_sharing=True,
        custom_personas=[selected],
    ))
    service.get_persona = AsyncMock(side_effect=AssertionError(
        "The execution must not reread a definition after reading preferences"
    ))
    with patch(
        "ai_karen_engine.services.persona.persona_service.get_persona_service",
        return_value=service,
    ):
        first = await ChatRuntime._freeze_persona_snapshot(request)
        service.get_user_preferences.return_value.active_persona_id = "Morgan"
        selected.description = "Changed purpose"
        second = await ChatRuntime._freeze_persona_snapshot(request)

    assert first is second
    assert first.persona_id == "Troy"
    assert first.selection_revision == 7
    assert first.persona_name == "Troy"
    assert first.declared_purpose == "Design assistance"
    assert first.declared_specialties == ("Brand strategy", "Typography")
    assert first.definition_updated_at == "2026-12-01T12:00:00+00:00"
    assert len(first.definition_digest) == 64
    assert first.memory_filter_required is True
    service.get_user_preferences.assert_awaited_once()
    service.get_persona.assert_not_awaited()
    assert "forged-client-persona" != first.persona_id


@pytest.mark.asyncio
async def test_failed_persona_resolution_never_claims_an_active_persona():
    request = _request()
    service = SimpleNamespace(
        get_user_preferences=AsyncMock(side_effect=RuntimeError("database offline"))
    )
    with patch(
        "ai_karen_engine.services.persona.persona_service.get_persona_service",
        return_value=service,
    ):
        snapshot = await ChatRuntime._freeze_persona_snapshot(request)
    assert snapshot.status == "unavailable"
    assert snapshot.persona_id is None


@pytest.mark.asyncio
async def test_memory_resolver_uses_frozen_persona_even_after_selection_changes():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", persona_id="Troy", selection_revision=3,
        status="ready", memory_filter_required=True,
    )
    requirement = ContextRequirement(
        source=EvidenceSource.MEMORY,
        capability="memory.recall",
        max_items=5,
    )
    requirements = ContextRequirements(
        request_id="request-1", correlation_id="corr-1",
        user_id="u1", tenant_id="t1",
        requirements=[requirement],
    )
    cognitive = CognitiveContext(
        context_id="context-1", request_id="request-1",
        correlation_id="corr-1", tenant_id="t1", user_id="u1",
        requirements=requirements,
        authorized_sources=[EvidenceSource.MEMORY.value],
        unresolved_sources=[EvidenceSource.MEMORY.value],
    )
    manager = SimpleNamespace(
        recall_context=AsyncMock(return_value={"status": "success", "results": []})
    )
    stale_preferences = SimpleNamespace(
        get_user_preferences=AsyncMock(side_effect=AssertionError(
            "recall must not reread persona selection"
        ))
    )
    resolver = RuntimeEvidenceResolver(
        memory_manager=manager, persona_service=stale_preferences
    )
    await resolver._resolve_memory(request, cognitive, requirement)
    assert manager.recall_context.await_args.kwargs["persona_filter"] == "Troy"
    stale_preferences.get_user_preferences.assert_not_awaited()


@pytest.mark.asyncio
async def test_unavailable_snapshot_disables_recall_instead_of_widening_it():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="unavailable"
    )
    requirement = ContextRequirement(
        source=EvidenceSource.MEMORY, capability="memory.recall",
        max_items=5,
    )
    requirements = ContextRequirements(
        request_id="r1", correlation_id="c1", user_id="u1",
        tenant_id="t1", requirements=[requirement],
    )
    cognitive = CognitiveContext(
        context_id="ctx1", request_id="r1", correlation_id="c1",
        user_id="u1", tenant_id="t1", requirements=requirements,
    )
    manager = SimpleNamespace(recall_context=AsyncMock())
    resolver = RuntimeEvidenceResolver(memory_manager=manager)
    await resolver._resolve_memory(request, cognitive, requirement)
    manager.recall_context.assert_not_awaited()
    assert cognitive.metadata["memory_degradation_reason"] == (
        "persona_snapshot_unavailable"
    )


@pytest.mark.asyncio
async def test_unavailable_persona_blocks_durable_memory_write():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="unavailable"
    )
    plan = SimpleNamespace(matches_execution_scope=lambda **kwargs: True)
    metadata = {}
    runtime = ChatRuntime.__new__(ChatRuntime)
    with patch(
        "ai_karen_engine.core.runtime.chat_runtime.ActionExecutionGate.authorize",
        new_callable=AsyncMock,
        return_value=True,
    ):
        outcome = await runtime._persist_memory(request, "result", metadata, plan)
    assert outcome["status"] == "rejected"
    assert outcome["persisted"] == 0
    assert outcome["reason"] == "persona_snapshot_unavailable"
    assert metadata["memory_persistence_status"] == "denied_by_policy"


@pytest.mark.asyncio
async def test_prompt_compilation_reuses_selection_without_requery():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Troy", selection_revision=7,
        tone="professional", verbosity="balanced", language_style="en-US",
        memory_filter_required=True,
    )
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="general_assist",
        memory_recall_required=False, tool_requirements=[],
        workflow_id=None, requires_human_gate=False,
        requires_resumability=False, token_budget=2048,
    )
    assembler = SimpleNamespace(
        assemble_prompt=AsyncMock(return_value=SimpleNamespace(
            messages=[{"role": "system", "content": "compiled"}],
            metadata={}, included_memory_refs=[],
        ))
    )
    with patch(
        "ai_karen_engine.services.persona.persona_service.get_persona_service",
        side_effect=AssertionError("prompt must not reload persona"),
    ), patch(
        "ai_karen_engine.core.runtime.prompt.get_prompt_runtime_service",
        return_value=assembler,
    ):
        await ChatRuntime._assemble_prompt_with_telemetry(
            SimpleNamespace(), request, decision,
        )
    offered = assembler.assemble_prompt.await_args.args[0]
    assert offered.persona == {
        "tone": "professional",
        "verbosity": "balanced",
        "language_style": "en-US",
    }


@pytest.mark.asyncio
async def test_frozen_persona_cannot_outlive_authenticated_principal():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready", persona_id="Troy"
    )

    def revoked_principal():
        raise PermissionError("session_revoked")

    request.context.require_authenticated_user = revoked_principal
    with pytest.raises(PermissionError, match="session_revoked"):
        await ChatRuntime._freeze_persona_snapshot(request)


@pytest.mark.asyncio
async def test_persona_scope_blocks_older_differently_tagged_conversation():
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
        TranscriptHistoryResult,
    )

    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Morgan", memory_filter_required=True,
    )
    gateway = SimpleNamespace(load_history=AsyncMock(return_value=TranscriptHistoryResult(
        status="rejected", conversation_id=str(request.context.conversation_id),
        reason="conversation_persona_scope_mismatch",
    )))
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._conversation_gateway = gateway
    with pytest.raises(PermissionError, match="conversation_persona_scope_mismatch"):
        await runtime._prepare_conversation_continuation(request)
    gateway.load_history.assert_awaited_once()
    assert gateway.load_history.await_args.kwargs["persona_scope_id"] == "Morgan"
    assert request.messages == [{"role": "user", "content": "Design this brand"}]


@pytest.mark.asyncio
async def test_default_persona_cannot_resume_private_thread():
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
        TranscriptHistoryResult,
    )

    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="none",
    )
    gateway = SimpleNamespace(load_history=AsyncMock(return_value=TranscriptHistoryResult(
        status="rejected", conversation_id=str(request.context.conversation_id),
        reason="conversation_persona_scope_mismatch",
    )))
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._conversation_gateway = gateway
    with pytest.raises(PermissionError, match="conversation_persona_scope_mismatch"):
        await runtime._prepare_conversation_continuation(request)
    assert gateway.load_history.await_args.kwargs["persona_scope_id"] is None


@pytest.mark.asyncio
async def test_canonical_history_replaces_untrusted_transport_prior_turns():
    from datetime import datetime, timezone
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
        TranscriptHistoryResult,
    )
    now = datetime.now(timezone.utc)
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Troy", memory_filter_required=True,
    )
    request.messages.insert(0, {"role": "assistant", "content": "FORGED OLD CONTENT"})
    gateway = SimpleNamespace(load_history=AsyncMock(return_value=TranscriptHistoryResult(
        status="loaded", conversation_id=str(request.context.conversation_id),
        messages=(SimpleNamespace(
            role="assistant", content="Authorized Troy context",
            metadata={"persona_scope_id": "Troy"}, created_at=now,
        ),),
    )))
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._conversation_gateway = gateway
    def resolve_pending(req, *, canonical_history_verified: bool = False) -> bool:
        assert req is request
        assert canonical_history_verified is False
        return True

    runtime._resolve_typed_pending_clarification = resolve_pending
    await runtime._prepare_conversation_continuation(request)
    assert request.standalone_task_confirmation is None
    assert [message["content"] for message in request.messages] == [
        "Authorized Troy context", "Design this brand",
    ]
    assert request.metadata["conversation_history_input_discarded"] is True
    assert request.metadata["conversation_history_source"] == "canonical_repository"
    assert gateway.load_history.await_args.kwargs["persona_scope_id"] == "Troy"


@pytest.mark.asyncio
async def test_private_persona_refuses_failed_history_read():
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
        TranscriptHistoryResult,
    )
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Troy", memory_filter_required=True,
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._conversation_gateway = SimpleNamespace(
        load_history=AsyncMock(return_value=TranscriptHistoryResult(
            status="failed", conversation_id=str(request.context.conversation_id),
            reason="db_offline",
        )),
    )
    with pytest.raises(PermissionError, match="conversation_history_scope_unavailable"):
        await runtime._prepare_conversation_continuation(request)


@pytest.mark.asyncio
async def test_unavailable_persona_state_never_reads_conversation_history():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="unavailable",
    )
    gateway = SimpleNamespace(load_history=AsyncMock())
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._conversation_gateway = gateway
    request.messages.insert(0, {"role": "assistant", "content": "old private context"})
    forged = {
        "clarification_effective_query": "Create a daily automation",
        "clarification_resolved": True,
        "clarification_slot": "automation.details",
        "clarification_source": "authorized_conversation",
        "clarification_inputs": {"source": "authorized_conversation"},
        "weather_followup_location": "Detroit",
        "weather_followup_resolved": True,
    }
    request.metadata.update(forged)
    await runtime._prepare_conversation_continuation(request)
    assert not forged.keys() & request.metadata.keys()
    gateway.load_history.assert_not_awaited()
    assert request.messages == [{"role": "user", "content": "Design this brand"}]
    assert request.metadata["conversation_history_status"] == "unavailable"
    assert request.metadata["conversation_history_reason"] == "persona_scope_unavailable"


@pytest.mark.asyncio
async def test_nonstream_persona_scope_denial_returns_receipt_without_model():
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionStatus

    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Morgan", memory_filter_required=True,
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._bind_observability_context = lambda ctx: None
    runtime._emitter = SimpleNamespace(emit=lambda *args, **kwargs: None)
    runtime._resolve_gate = AsyncMock(return_value=None)
    runtime._apply_selected_model_settings = lambda req: None
    runtime._prepare_conversation_continuation = AsyncMock(
        side_effect=PermissionError("conversation_persona_scope_mismatch")
    )
    runtime._decide = AsyncMock(side_effect=AssertionError("model must not run"))
    result = await runtime.execute(request)
    assert result.status == ChatExecutionStatus.ERROR
    assert result.answer == ""
    assert result.metadata.extra["error_code"] == "PERSONA_HISTORY_SCOPE_DENIED"
    assert result.metadata.extra["requires_new_conversation"] is True
    assert result.metadata.actual_model is None
    runtime._decide.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_persona_scope_denial_emits_error_and_terminal_without_model():
    request = _request()
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="Morgan", memory_filter_required=True,
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._bind_observability_context = lambda ctx: None
    runtime._emitter = SimpleNamespace(emit=lambda *args, **kwargs: None)
    runtime._resolve_gate = AsyncMock(return_value=None)
    runtime._apply_selected_model_settings = lambda req: None
    runtime._prepare_conversation_continuation = AsyncMock(
        side_effect=PermissionError("conversation_persona_scope_mismatch")
    )
    runtime._decide = AsyncMock(side_effect=AssertionError("model must not run"))
    chunks = [chunk async for chunk in runtime.execute_stream(request)]
    assert [chunk.type.value for chunk in chunks] == ["error", "complete"]
    assert chunks[0].metadata["error_code"] == "PERSONA_HISTORY_SCOPE_DENIED"
    assert chunks[-1].metadata["requires_new_conversation"] is True
    assert chunks[-1].metadata["actual_model"] is None
    runtime._decide.assert_not_awaited()


@pytest.mark.asyncio
async def test_kcon771_persona_changes_cannot_grant_runtime_tool_or_memory_permissions():
    """ExecutionPlan and action gate use only the same RuntimePolicy decision."""
    from ai_karen_engine.core.runtime.contracts import ActionExecutionGate
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        policy_decision_id="policy-approved-1",
        required_capabilities=["weather.read"],
        tool_requirements=["weather.query"],
        plugin_candidates=["weather-observer"],
        memory_write_allowed=False,
        memory_scope="session",
        policy_constraints={
            "allowed_tools": ["weather.query"],
            "allowed_plugins": ["weather-observer"],
            "allowed_agents": [],
        },
    )
    snapshots = (
        PersonaExecutionSnapshot(
            user_id="u1", tenant_id="t1", status="none",
        ),
        PersonaExecutionSnapshot(
            user_id="u1", tenant_id="t1", status="ready",
            persona_id="friendly", selection_revision=3,
            tone="friendly", verbosity="brief",
        ),
        PersonaExecutionSnapshot(
            user_id="u1", tenant_id="t1", status="ready",
            persona_id="privileged-sounding", selection_revision=4,
            tone="technical", verbosity="detailed",
            memory_filter_required=True,
        ),
    )
    signatures = []
    runtime = ChatRuntime.__new__(ChatRuntime)
    for snapshot in snapshots:
        request = _request()
        request.persona_snapshot = snapshot
        request.metadata.update({
            "persona": {
                "permissions": ["admin"],
                "provider": "external",
                "tools": ["admin.delete"],
                "memory_write": True,
            },
            "allowed_capabilities": ["admin.delete", "memory.write"],
        })
        plan = runtime._build_authorized_plan(request, decision)
        assert plan.matches_execution_scope(
            user_id="u1", tenant_id="t1", session_id="s1",
            policy_decision_id="policy-approved-1",
        )
        assert not plan.matches_execution_scope(
            user_id="u1", tenant_id="other-tenant", session_id="s1",
        )
        assert not plan.matches_execution_scope(
            user_id="u1", tenant_id="t1", session_id="other-session",
        )
        assert not plan.matches_execution_scope(
            user_id="u1", tenant_id="t1", session_id="s1",
            policy_decision_id="foreign-policy",
        )
        assert await ActionExecutionGate.authorize(plan, "weather.query")
        assert await ActionExecutionGate.authorize(plan, "weather.read")
        assert not await ActionExecutionGate.authorize(plan, "admin.delete")
        assert not await ActionExecutionGate.authorize(plan, "memory.write")
        assert not await ActionExecutionGate.authorize(plan, "external.provider")
        signatures.append((
            plan.policy_decision_id,
            plan.authorized_user_id,
            plan.authorized_tenant_id,
            plan.authorized_session_id,
            plan.allowed_capabilities,
            plan.allowed_tools,
            plan.allowed_plugins,
            plan.allowed_agents,
            plan.memory_scope,
            plan.provider_constraints,
        ))
    assert signatures[0] == signatures[1] == signatures[2]


@pytest.mark.asyncio
async def test_kcon771_persona_cannot_revoke_policy_grants_or_override_model_request():
    """Switching style cannot narrow authorized actions or reroute the model."""
    from ai_karen_engine.core.runtime.contracts import ActionExecutionGate
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        policy_decision_id="policy-granted",
        required_capabilities=["memory.write"],
        tool_requirements=["planner.read"],
        memory_write_allowed=True,
        memory_scope="user",
        policy_constraints={"allowed_tools": ["planner.read"]},
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    plans = []
    for persona_id, tone in (("friendly", "friendly"), ("strict", "professional")):
        request = _request()
        request.preferred_provider = "configured-local"
        request.preferred_model = "chosen-model"
        request.persona_snapshot = PersonaExecutionSnapshot(
            user_id="u1", tenant_id="t1", status="ready",
            persona_id=persona_id, tone=tone,
        )
        request.metadata["provider"] = "forged-external"
        plan = runtime._build_authorized_plan(request, decision)
        assert await ActionExecutionGate.authorize(plan, "memory.write")
        assert await ActionExecutionGate.authorize(plan, "planner.read")
        assert not await ActionExecutionGate.authorize(plan, "admin.delete")
        assert request.preferred_provider == "configured-local"
        assert request.preferred_model == "chosen-model"
        plans.append((
            plan.allowed_capabilities,
            plan.allowed_tools,
            plan.memory_scope,
            plan.provider_constraints,
        ))
    assert plans[0] == plans[1]


def test_terminal_receipt_uses_only_frozen_in_scope_persona_selection():
    """Never infer execution persona from client request metadata or saved UI."""
    runtime = ChatRuntime.__new__(ChatRuntime)
    request = _request()
    decision = SimpleNamespace(
        intent="chat.general", is_graph_required=False, intent_confidence=1.0,
    )
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="ready",
        persona_id="server-persona", selection_revision=9,
        definition_digest="a" * 64, definition_updated_at="2026-12-01T12:00:00+00:00",
    )

    def terminal():
        return runtime._build_stream_terminal_metadata(
            request, decision, {}, {}, {}, 12.0, "request-1", "response-1",
        )

    result = terminal()
    assert result["persona_id"] == "server-persona"
    assert result["persona_selection_revision"] == 9
    assert result["persona_definition_digest"] == "a" * 64
    assert result["persona_definition_updated_at"] == "2026-12-01T12:00:00+00:00"
    assert result["persona_id"] != request.metadata["persona_id"]

    # An internally reused snapshot with a different tenant must not become
    # a release receipt even when its persona label is plausible.
    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="other-tenant", status="ready",
        persona_id="foreign-persona", selection_revision=10,
        definition_digest="b" * 64, definition_updated_at="foreign",
    )
    foreign = terminal()
    assert foreign["persona_id"] is None
    assert foreign["persona_selection_revision"] is None
    assert foreign["persona_definition_digest"] is None
    assert foreign["persona_definition_updated_at"] is None

    request.persona_snapshot = PersonaExecutionSnapshot(
        user_id="u1", tenant_id="t1", status="unavailable",
        persona_id="unverified-persona", selection_revision=11,
        definition_digest="c" * 64, definition_updated_at="unverified",
    )
    unavailable = terminal()
    assert unavailable["persona_id"] is None
    assert unavailable["persona_selection_revision"] is None
    assert unavailable["persona_definition_digest"] is None
    assert unavailable["persona_definition_updated_at"] is None


@pytest.mark.asyncio
async def test_new_turn_uses_new_coherent_configuration_and_old_turn_stays_frozen():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    first_definition = Persona(id="Troy", name="Troy", description="Original context")
    next_definition = first_definition.model_copy(update={
        "description": "New context",
        "updated_at": first_definition.updated_at + timedelta(microseconds=1),
    })
    first_view = UserPersonaPreferences(user_id="u1", tenant_id="t1",
        active_persona_id="Troy", revision=7, custom_personas=[first_definition])
    next_view = first_view.model_copy(update={"revision": 8, "custom_personas": [next_definition]})
    service.get_user_preferences = AsyncMock(side_effect=[first_view, next_view])
    service.get_persona = AsyncMock(side_effect=AssertionError("no second read"))
    old_request, new_request = _request(), _request()
    with patch("ai_karen_engine.services.persona.persona_service.get_persona_service", return_value=service):
        old = await ChatRuntime._freeze_persona_snapshot(old_request)
        new = await ChatRuntime._freeze_persona_snapshot(new_request)
        assert await ChatRuntime._freeze_persona_snapshot(old_request) is old
    assert old.selection_revision == 7
    assert old.declared_purpose == "Original context"
    assert new.selection_revision == 8
    assert new.declared_purpose == "New context"
    assert new.definition_digest != old.definition_digest
    assert service.get_user_preferences.await_count == 2
    service.get_persona.assert_not_awaited()


@pytest.mark.asyncio
async def test_wrong_owner_configuration_cannot_be_used_for_execution():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    private = Persona(id="private", name="Private")
    service.get_user_preferences = AsyncMock(return_value=UserPersonaPreferences(
        user_id="other", tenant_id="t1", active_persona_id=private.id,
        custom_personas=[private],
    ))
    with patch("ai_karen_engine.services.persona.persona_service.get_persona_service", return_value=service):
        result = await ChatRuntime._freeze_persona_snapshot(_request())
    assert result.status == "unavailable"
    assert result.persona_id is None


@pytest.mark.asyncio
async def test_builtin_definition_digest_does_not_depend_on_worker_creation_time():
    first_worker = PersonaService(db_client=object(), nlp_analyzer=object())
    other_worker = PersonaService(db_client=object(), nlp_analyzer=object())
    definition = first_worker._persona_cache["assistant"]
    # One process can construct its built-in model at a different time; that
    # is not a new durable version of the code-defined persona.
    other_worker._persona_cache["assistant"] = definition.model_copy(update={
        "updated_at": datetime.now(timezone.utc) + timedelta(days=1),
    })
    for worker in (first_worker, other_worker):
        worker.get_user_preferences = AsyncMock(return_value=UserPersonaPreferences(
            user_id="u1", tenant_id="t1", active_persona_id="assistant", revision=3,
        ))
    with patch("ai_karen_engine.services.persona.persona_service.get_persona_service",
               side_effect=[first_worker, other_worker]):
        first = await ChatRuntime._freeze_persona_snapshot(_request())
        other = await ChatRuntime._freeze_persona_snapshot(_request())
    assert first.status == other.status == "ready"
    assert first.definition_updated_at == other.definition_updated_at == ""
    assert first.definition_digest == other.definition_digest
