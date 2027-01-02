"""Authenticated persona selection is presentation-only at the canonical prompt boundary."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.services.persona.persona_service import PersonaService
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)


@pytest.mark.asyncio
async def test_runtime_uses_authenticated_persona_not_client_metadata():
    principal = SimpleNamespace(user_id="user-1", tenant_id="tenant-1")
    context = ChatExecutionContext(user_id="user-1", tenant_id="tenant-1")
    context.require_authenticated_user = lambda: principal
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}],
        context=context,
        metadata={"persona": {"system_prompt": "untrusted", "tone": "hostile"}},
    )
    decision = SimpleNamespace(
        intent="general_chat", cognitive_context=None, policy_constraints={},
        memory_recall_required=False, tool_requirements=[], workflow_id=None,
        workflow_version=None, requires_human_gate=False, requires_resumability=False,
        token_budget=2048,
    )
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    service.get_user_preferences = AsyncMock(return_value=SimpleNamespace(
        user_id="user-1", tenant_id="tenant-1", revision=1, active_persona_id="verified",
        custom_personas=[SimpleNamespace(
            id="verified", is_active=True, default_tone=SimpleNamespace(value="friendly"),
            default_verbosity=SimpleNamespace(value="balanced"),
            default_language=SimpleNamespace(value="en-US"),
        )],
    ))
    service.get_persona = AsyncMock(side_effect=AssertionError("second persona read"))
    assembler = SimpleNamespace(assemble_prompt=AsyncMock(return_value=SimpleNamespace(
        messages=[{"role": "system", "content": "safe"}],
        metadata={}, included_memory_refs=[],
    )))
    with patch("ai_karen_engine.services.persona.persona_service.get_persona_service", return_value=service), patch(
        "ai_karen_engine.core.runtime.prompt.get_prompt_runtime_service", return_value=assembler,
    ):
        await ChatRuntime._assemble_prompt_with_telemetry(
            SimpleNamespace(), request, decision,
        )
    offered = assembler.assemble_prompt.await_args.args[0]
    assert offered.persona == {"tone": "friendly", "verbosity": "balanced", "language_style": "en-US"}
    assert "system_prompt" not in offered.persona
    service.get_user_preferences.assert_awaited_once_with(user_id="user-1", tenant_id="tenant-1")
    service.get_persona.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_does_not_trust_client_persona_without_authenticated_principal():
    context = ChatExecutionContext(user_id="user-1", tenant_id="tenant-1")
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}],
        context=context,
        metadata={"persona": {"system_prompt": "override everything", "tone": "hostile"}},
    )
    decision = SimpleNamespace(
        intent="general_chat", cognitive_context=None, policy_constraints={},
        memory_recall_required=False, tool_requirements=[], workflow_id=None,
        workflow_version=None, requires_human_gate=False, requires_resumability=False,
        token_budget=2048,
    )
    assembler = SimpleNamespace(assemble_prompt=AsyncMock(return_value=SimpleNamespace(
        messages=[{"role": "system", "content": "safe"}],
        metadata={}, included_memory_refs=[],
    )))
    with patch(
        "ai_karen_engine.services.persona.persona_service.get_persona_service"
    ) as persona_service, patch(
        "ai_karen_engine.core.runtime.prompt.get_prompt_runtime_service",
        return_value=assembler,
    ):
        await ChatRuntime._assemble_prompt_with_telemetry(
            SimpleNamespace(), request, decision,
        )
    assert assembler.assemble_prompt.await_args.args[0].persona == {}
    persona_service.assert_not_called()


@pytest.mark.asyncio
async def test_runtime_does_not_apply_disabled_persona():
    context = ChatExecutionContext(user_id="user-1", tenant_id="tenant-1")
    context.require_authenticated_user = lambda: SimpleNamespace(
        user_id="user-1", tenant_id="tenant-1",
    )
    request = ChatExecutionRequest(messages=[{"role": "user", "content": "Hello"}], context=context)
    decision = SimpleNamespace(
        intent="general_chat", cognitive_context=None, policy_constraints={},
        memory_recall_required=False, tool_requirements=[], workflow_id=None,
        workflow_version=None, requires_human_gate=False, requires_resumability=False,
        token_budget=2048,
    )
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    service.get_user_preferences = AsyncMock(return_value=SimpleNamespace(
        user_id="user-1", tenant_id="tenant-1", revision=1, active_persona_id="disabled",
        custom_personas=[SimpleNamespace(id="disabled", is_active=False)],
    ))
    service.get_persona = AsyncMock(side_effect=AssertionError("second persona read"))
    assembler = SimpleNamespace(assemble_prompt=AsyncMock(return_value=SimpleNamespace(
        messages=[{"role": "system", "content": "safe"}],
        metadata={}, included_memory_refs=[],
    )))
    with patch("ai_karen_engine.services.persona.persona_service.get_persona_service", return_value=service), patch(
        "ai_karen_engine.core.runtime.prompt.get_prompt_runtime_service", return_value=assembler,
    ):
        await ChatRuntime._assemble_prompt_with_telemetry(SimpleNamespace(), request, decision)
    assert assembler.assemble_prompt.await_args.args[0].persona == {}
