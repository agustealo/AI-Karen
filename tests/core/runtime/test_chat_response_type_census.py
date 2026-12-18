"""Census proof for every canonical chat response type.

Locks the complete response-type vocabularies declared in
``chat_runtime_contract`` and proves each type survives every transport
contract:

1. ``ChatStreamChunk`` constructs for every ``ChatStreamEventType`` member
   and rejects unknown types (fail closed at ingress).
2. ``ChatStreamChunk.to_sse_payload`` serializes every type to a JSON-safe
   payload carrying the canonical string value, so SSE, WebSocket and
   CopilotKit keep one normalizer.
3. ``AGUIEventProjection`` maps every well-formed runtime chunk of every
   type to its documented AG-UI event set, and emits nothing for unknown
   types instead of guessing.

The vocabulary-lock tests pin the exact member sets. The per-type sweep
tests parametrize over ``list(ChatStreamEventType)`` so any future member is
automatically exercised; the lock tests fail until every transport contract
is consciously updated. No chat response type can be silently dropped by a
transport layer.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from ai_karen_engine.core.runtime.ag_ui_event_projection import AGUIEventProjection
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionMode,
    ChatExecutionStatus,
    ChatStreamChunk,
    ChatStreamEventType,
)

CANONICAL_EVENT_TYPES = {
    "status",
    "content",
    "agent_step",
    "tool",
    "citation",
    "presentation",
    "approval",
    "warning",
    "error",
    "complete",
}

CANONICAL_TERMINAL_STATUSES = {"ok", "degraded", "error", "gate"}
CANONICAL_EXECUTION_MODES = {
    "normal", "degraded", "maintenance", "emergency", "graph",
}

VALID_PRESENTATION_ENVELOPE = {
    "schema_version": 1,
    "presentation_id": "census-1",
    "component_type": "weather.observation",
    "evidence_ref": "census-1:authorized-weather-tool",
    "correlation_id": "corr-1",
    "data": {"location": "Detroit", "temperature_f": 60.3},
}


def raw_chunk(kind: str, content: str = "", **metadata) -> SimpleNamespace:
    return SimpleNamespace(type=kind, content=content, metadata=metadata)


def representative_chunk(member: ChatStreamEventType) -> SimpleNamespace:
    """Smallest well-formed runtime chunk for each canonical response type."""
    if member is ChatStreamEventType.STATUS:
        return raw_chunk("status", "Working")
    if member is ChatStreamEventType.CONTENT:
        return raw_chunk("content", "Census answer text")
    if member is ChatStreamEventType.AGENT_STEP:
        return raw_chunk(
            "agent_step", "Agent step running.",
            step_id="census-step", agent_id="census-agent",
            status="running", event_type="agent_step_started",
        )
    if member is ChatStreamEventType.TOOL:
        return raw_chunk(
            "tool", tool_call_id="census-call", tool_name="web_search",
            phase="started",
        )
    if member is ChatStreamEventType.CITATION:
        return raw_chunk("citation", citations=[{
            "id": "source-1", "title": "Census source",
            "url": "https://example.org/source-1", "snippet": "observed evidence",
        }])
    if member is ChatStreamEventType.PRESENTATION:
        return raw_chunk(
            "presentation",
            presentation=VALID_PRESENTATION_ENVELOPE,
            presentation_verified=True,
        )
    if member is ChatStreamEventType.APPROVAL:
        return raw_chunk("approval", "Approval required", approval_id="census-a1")
    if member is ChatStreamEventType.WARNING:
        return raw_chunk("warning", "Degraded but continuing")
    if member is ChatStreamEventType.ERROR:
        return raw_chunk("error", "Chat execution failed.", error_code="CENSUS_ERROR")
    assert member is ChatStreamEventType.COMPLETE
    return raw_chunk("complete")


# --- Vocabulary locks -------------------------------------------------------


def test_chat_stream_event_type_vocabulary_is_exactly_the_canonical_ten():
    assert {member.value for member in ChatStreamEventType} == CANONICAL_EVENT_TYPES


def test_terminal_status_vocabulary_is_locked():
    assert {member.value for member in ChatExecutionStatus} == CANONICAL_TERMINAL_STATUSES


def test_execution_mode_vocabulary_is_locked():
    assert {member.value for member in ChatExecutionMode} == CANONICAL_EXECUTION_MODES


# --- Canonical chunk construction (fail closed at ingress) -------------------


@pytest.mark.parametrize("member", list(ChatStreamEventType), ids=lambda m: m.value)
def test_every_response_type_constructs_a_canonical_chunk(member):
    chunk = ChatStreamChunk(
        type=member, content="payload", correlation_id="corr-census",
    )
    assert chunk.type == member
    assert isinstance(chunk.type, ChatStreamEventType)
    assert chunk.content == "payload"
    assert chunk.correlation_id == "corr-census"


def test_unknown_response_type_is_rejected_by_the_canonical_chunk_contract():
    with pytest.raises(ValidationError):
        ChatStreamChunk(type="not_a_canonical_type", correlation_id="corr-census")


# --- SSE / WebSocket / CopilotKit transport census ---------------------------


@pytest.mark.parametrize("member", list(ChatStreamEventType), ids=lambda m: m.value)
def test_every_response_type_serializes_to_a_json_safe_sse_payload(member):
    chunk = ChatStreamChunk(
        type=member,
        content="sse payload",
        correlation_id="corr-census",
        sequence=7,
        request_id="req-1",
        response_id="resp-1",
        conversation_id="conv-1",
    )
    payload = chunk.to_sse_payload()
    assert payload["type"] == member.value
    assert isinstance(payload["type"], str)
    assert payload["content"] == "sse payload"
    assert payload["correlation_id"] == "corr-census"
    assert payload["sequence"] == 7
    assert payload["request_id"] == "req-1"
    assert payload["response_id"] == "resp-1"
    assert payload["conversation_id"] == "conv-1"
    # One normalizer feeds every transport: the payload must stay JSON-safe.
    encoded = json.dumps(payload)
    assert member.value in encoded


# --- AG-UI transport census --------------------------------------------------


EXPECTED_AG_UI_EVENTS = {
    ChatStreamEventType.STATUS: ("karen.status",),
    ChatStreamEventType.CONTENT: ("TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT"),
    ChatStreamEventType.AGENT_STEP: ("ACTIVITY_SNAPSHOT", "karen.agent_step"),
    ChatStreamEventType.TOOL: ("karen.tool_activity", "TOOL_CALL_START"),
    ChatStreamEventType.CITATION: ("karen.citations",),
    ChatStreamEventType.PRESENTATION: ("karen.presentation.v1",),
    ChatStreamEventType.APPROVAL: ("karen.approval_required",),
    ChatStreamEventType.WARNING: ("karen.warning",),
    ChatStreamEventType.ERROR: ("RUN_ERROR",),
    ChatStreamEventType.COMPLETE: ("RUN_FINISHED",),
}


@pytest.mark.parametrize(
    "member", list(ChatStreamEventType), ids=lambda m: m.value,
)
def test_every_response_type_has_a_documented_ag_ui_projection(member):
    projection = AGUIEventProjection(thread_id="census-thread", run_id="census-run")
    projection.begin()
    events = projection.project(representative_chunk(member))
    assert events, f"AG-UI projection dropped canonical type {member.value}"
    emitted_types = [event.get("type") for event in events]
    custom_names = [
        event["name"] for event in events if event.get("type") == "CUSTOM"
    ]
    for expected in EXPECTED_AG_UI_EVENTS[member]:
        assert expected in emitted_types or expected in custom_names, (
            f"AG-UI projection of {member.value} missed {expected}"
        )
    # AG-UI events must remain JSON-safe for the SDK transport.
    assert json.dumps(events)


def test_ag_ui_projection_ignores_unknown_chunk_types_instead_of_guessing():
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    assert projection.project(raw_chunk("not_a_canonical_type", "x")) == []


def test_one_ag_ui_run_projects_the_full_response_type_spectrum():
    """Every non-terminal response type lands in one AG-UI run, in order."""
    projection = AGUIEventProjection(thread_id="census-thread", run_id="census-run")
    assert projection.begin() == {
        "type": "RUN_STARTED", "threadId": "census-thread", "runId": "census-run",
    }
    order = [
        ChatStreamEventType.STATUS,
        ChatStreamEventType.CONTENT,
        ChatStreamEventType.AGENT_STEP,
        ChatStreamEventType.TOOL,
        ChatStreamEventType.CITATION,
        ChatStreamEventType.PRESENTATION,
        ChatStreamEventType.APPROVAL,
        ChatStreamEventType.WARNING,
        ChatStreamEventType.COMPLETE,
    ]
    observed = [
        event.get("type")
        for member in order
        for event in projection.project(representative_chunk(member))
    ]
    assert observed == [
        "CUSTOM",                                  # status -> karen.status
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
        "ACTIVITY_SNAPSHOT", "CUSTOM",             # agent_step
        "CUSTOM", "TOOL_CALL_START",               # tool
        "CUSTOM",                                  # citation -> karen.citations
        "CUSTOM",                                  # presentation
        "CUSTOM",                                  # approval
        "CUSTOM",                                  # warning
        "TEXT_MESSAGE_END", "RUN_FINISHED",        # complete closes the message
    ]
    assert projection.terminal
    assert projection.fail_incomplete() == []
