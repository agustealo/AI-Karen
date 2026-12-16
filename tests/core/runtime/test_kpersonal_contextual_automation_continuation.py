"""Regression tests for P0-F003/P0-F004 contextual automation proposal & continuation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.direct_capability_executor import (
    compute_automation_proposal_digest,
)


def test_demo_automation_example_routes_to_runtime_inspect_without_auto_grant() -> None:
    decision = resolve_capability_decision(
        "Give me an example, create a simple automation as a demo"
    )
    assert decision.intent == "runtime.inspect"
    assert decision.capability == "runtime.inspect"


def test_pending_action_proposal_accepts_natural_do_this_for_me_please() -> None:
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    request = SimpleNamespace(
        context=SimpleNamespace(
            user_id="user-1",
            tenant_id="tenant-1",
            conversation_id="conv-1",
        ),
        messages=[
            {"role": "user", "content": "Give me an example, create a simple automation as a demo"},
            {
                "role": "assistant",
                "content": "Here is an example automation proposal...",
                "metadata": {
                    "pending_clarification": {
                        "status": "awaiting_user",
                        "slot": "action_proposal.automation.create",
                        "original_request": "Give me an example, create a simple automation as a demo",
                        "proposal_capability": "automation.create",
                        "canonical_command": "Create a daily task to prepare a morning briefing of relevant news",
                        "suggested_purpose": "prepare a morning briefing of relevant news",
                        "owner_user_id": "user-1",
                        "owner_tenant_id": "tenant-1",
                        "owner_conversation_id": "conv-1",
                        "expires_at": expires,
                    }
                },
            },
            {"role": "user", "content": "do this for me please"},
        ],
        metadata={},
    )
    resolved = ChatRuntime._resolve_typed_pending_clarification(request)
    assert resolved is True
    assert (
        request.metadata["clarification_effective_query"]
        == "Create a daily task to prepare a morning briefing of relevant news"
    )


def test_pending_automation_confirm_accepts_do_this_for_me_please() -> None:
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    canonical_command = "Create a daily task to prepare a morning briefing at 8:00 AM UTC"
    proposed_payload = {
        "purpose": "prepare a morning briefing",
        "primary_agent": "research",
        "hour_local": 8,
        "minute_local": 0,
        "timezone_id": "UTC",
    }
    proposal_id = "prop-1"
    digest = compute_automation_proposal_digest(
        {
            "proposal_id": proposal_id,
            "owner_user_id": "user-1",
            "owner_tenant_id": "tenant-1",
            "owner_conversation_id": "conv-1",
            "purpose": proposed_payload["purpose"],
            "primary_agent": proposed_payload["primary_agent"],
            "hour_local": proposed_payload["hour_local"],
            "minute_local": proposed_payload["minute_local"],
            "timezone_id": proposed_payload["timezone_id"],
            "canonical_command": canonical_command,
        }
    )
    request = SimpleNamespace(
        context=SimpleNamespace(
            user_id="user-1",
            tenant_id="tenant-1",
            conversation_id="conv-1",
        ),
        messages=[
            {"role": "user", "content": canonical_command},
            {
                "role": "assistant",
                "content": "Please confirm creating this daily task.",
                "metadata": {
                    "pending_clarification": {
                        "status": "awaiting_user",
                        "slot": "automation.confirm",
                        "original_request": canonical_command,
                        "proposal_id": proposal_id,
                        "proposal_digest": digest,
                        "canonical_command": canonical_command,
                        "proposed_payload": proposed_payload,
                        "owner_user_id": "user-1",
                        "owner_tenant_id": "tenant-1",
                        "owner_conversation_id": "conv-1",
                        "authorization_granted": False,
                        "expires_at": expires,
                    }
                },
            },
            {"role": "user", "content": "do this for me please"},
        ],
        metadata={},
    )
    resolved = ChatRuntime._resolve_typed_pending_clarification(request)
    assert resolved is True
    assert request.metadata["clarification_effective_query"] == canonical_command
    assert request.metadata["clarification_confirmed_proposal_id"] == proposal_id


@pytest.mark.asyncio
async def test_do_this_for_me_stages_bound_proposal_instead_of_reasking_details(monkeypatch):
    """Continuation must preserve the offered purpose and auto-recommend an
    eligible agent/timezone, staging confirmation rather than demanding the
    user restate purpose or pick an internal agent ID."""
    import uuid

    from ai_karen_engine.core.runtime.chat_runtime_contract import (
        ChatExecutionContext, ChatExecutionRequest,
    )
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        DirectCapabilityExecutor,
    )
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.services.automation import definitions

    monkeypatch.setattr(
        DirectCapabilityExecutor, "_discover_eligible_agents",
        staticmethod(lambda limit=5: _eligible()),
    )
    import ai_karen_engine.core.runtime.direct_capability_executor as executor_module

    monkeypatch.setattr(
        executor_module, "_propose_iana_timezone",
        lambda detail, purpose, request: "America/Detroit",
    )

    async def _eligible():
        return ["researcher", "default_native_agent"]

    def forbidden():
        raise AssertionError("Staging a proposal must not persist a schedule")

    monkeypatch.setattr(
        definitions, "get_automation_definition_service", forbidden,
    )

    user_id, tenant_id = str(uuid.uuid4()), str(uuid.uuid4())
    principal = UserData(user_id=user_id, tenant_id=tenant_id)
    context = ChatExecutionContext(
        user_id=user_id,
        tenant_id=tenant_id,
        session_id="continuation-session",
        request_id="continuation-transport",
        correlation_id="continuation-correlation",
        conversation_id="conv-1",
        authenticated_user=principal,
    )
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    request = ChatExecutionRequest(
        messages=[
            {"role": "user", "content": "Give me an example, create a simple automation as a demo"},
            {
                "role": "assistant",
                "content": "Here is an example automation proposal...",
                "metadata": {
                    "pending_clarification": {
                        "status": "awaiting_user",
                        "slot": "action_proposal.automation.create",
                        "original_request": "Give me an example, create a simple automation as a demo",
                        "proposal_capability": "automation.create",
                        "canonical_command": "Create a daily task to prepare a morning briefing of relevant news",
                        "suggested_purpose": "prepare a morning briefing of relevant news",
                        "owner_user_id": user_id,
                        "owner_tenant_id": tenant_id,
                        "owner_conversation_id": "conv-1",
                        "expires_at": expires,
                    }
                },
            },
            {"role": "user", "content": "do this for me please"},
        ],
        context=context,
        metadata={},
    )
    assert ChatRuntime._resolve_typed_pending_clarification(request) is True
    assert request.metadata["clarification_slot"] == "action_proposal.automation.create"

    class Meter:
        async def consume_tool_call(self):
            return True

    result = await DirectCapabilityExecutor().execute(
        request=request,
        decision=SimpleNamespace(intent="automation.create"),
        plan=SimpleNamespace(allowed_capabilities=["automation.create"]),
        meter=Meter(),
    )
    assert result.handled is True
    assert result.success is True
    assert result.source == "automation_proposal"
    assert result.payload["status"] == "awaiting_confirmation"
    assert result.payload["automation_created"] is False
    proposal = result.payload["automation_proposal"]
    assert proposal["objective"] == "prepare a morning briefing of relevant news"
    assert proposal["agent"] == "researcher"
    assert proposal["timezone_id"] == "America/Detroit"
    assert proposal["persisted"] is False
    assert "specify a registered agent" not in result.text.casefold()
