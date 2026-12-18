"""Census proof for the terminal (non-streaming) chat response contracts.

The stream-event census (``test_chat_response_type_census.py``) locks the
event vocabulary across transports. This file completes the response-type
census for the terminal contracts declared in ``chat_runtime_contract`` and
the HTTP ingress envelope in ``api_routes/chat/runtime``:

1. ``ChatExecutionResult`` — every ``ChatExecutionStatus`` member is
   representable; ``GATE`` carries the control-plane ``gate_response``.
2. ``ChatRuntimeMetadata.to_dict`` — the single user-facing metadata schema
   renders exactly the canonical keys, merges ``extra``, and keeps the typed
   learning extension out of ordinary responses (a key appears only when its
   value is observed, never as a null property).
3. ``CanonicalChatResponse`` — JSON round-trips for every terminal status;
   required fields fail closed.
4. HTTP ``ChatResponse`` envelope — required fields fail closed; rich
   payload collections default empty; JSON round-trip preserves everything
   including the timestamp.

No chat response kind can silently lose its serialization contract: the
sweeps parametrize over the live enums, so a future member is automatically
exercised everywhere.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ai_karen_engine.api_routes.chat.runtime import ChatResponse
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    CanonicalChatResponse,
    ChatExecutionResult,
    ChatExecutionStatus,
    ChatRuntimeMetadata,
)

CANONICAL_METADATA_KEYS = {
    "correlation_id", "latency_ms",
    "requested_provider", "requested_model", "requested_target",
    "actual_provider", "actual_model", "actual_target",
    "runtime_engine", "protocol", "locality", "response_source",
    "fallback_level", "fallback_reason", "degraded_mode", "degradation_reason",
    "mode", "used_fallback", "context_used",
    "response_id", "conversation_id", "assistant_message_id",
}

LEARNING_SAMPLE_VALUES = {
    "model_calls_observed": 2,
    "model_selection_source": "canonical_registry",
    "learning_signal_status": "ready",
    "learning_signal_version": "model_operational_outcome_v1",
    "learned_context_status": "resolved",
    "learned_memory_refs_included": 3,
}


# --- ChatExecutionResult: every terminal status is representable ------------


@pytest.mark.parametrize("status", list(ChatExecutionStatus), ids=lambda s: s.value)
def test_every_terminal_status_constructs_a_canonical_result(status):
    result = ChatExecutionResult(
        answer="census answer",
        metadata=ChatRuntimeMetadata(correlation_id="corr-census"),
        status=status,
    )
    assert result.status == status
    assert result.answer == "census answer"
    assert result.structured_content == {}
    assert result.actions == []
    assert result.citations == []
    assert result.sources == []
    assert result.attachments == []
    assert result.artifacts == []
    assert result.gate_response is None


def test_gate_status_carries_the_control_plane_decision():
    decision = {"mode": "maintenance", "message": "Chat is under maintenance."}
    result = ChatExecutionResult(
        answer="",
        metadata=ChatRuntimeMetadata(correlation_id="corr-census"),
        status=ChatExecutionStatus.GATE,
        gate_response=decision,
    )
    assert result.status is ChatExecutionStatus.GATE
    assert result.gate_response == decision


# --- ChatRuntimeMetadata.to_dict: one schema, one place ---------------------


def test_metadata_renders_exactly_the_canonical_schema():
    rendered = ChatRuntimeMetadata(correlation_id="corr-census").to_dict()
    assert set(rendered) == CANONICAL_METADATA_KEYS


def test_metadata_extras_merge_into_the_canonical_schema():
    rendered = ChatRuntimeMetadata(
        correlation_id="corr-census", extra={"custom_field": "value"},
    ).to_dict()
    assert set(rendered) == CANONICAL_METADATA_KEYS | {"custom_field"}
    assert rendered["custom_field"] == "value"


def test_ordinary_direct_response_omits_the_whole_learning_extension():
    """Backwards compatible: no six extra null properties on direct chat."""
    rendered = ChatRuntimeMetadata(correlation_id="corr-census").to_dict()
    for field in LEARNING_SAMPLE_VALUES:
        assert field not in rendered


@pytest.mark.parametrize("field", list(LEARNING_SAMPLE_VALUES))
def test_observed_learning_field_appears_alone_and_never_as_null(field):
    rendered = ChatRuntimeMetadata(
        correlation_id="corr-census", **{field: LEARNING_SAMPLE_VALUES[field]},
    ).to_dict()
    assert rendered[field] == LEARNING_SAMPLE_VALUES[field]
    for other in LEARNING_SAMPLE_VALUES:
        if other != field:
            assert other not in rendered


def test_fully_observed_metadata_renders_every_field_and_stays_json_safe():
    kwargs = {
        "correlation_id": "corr-census", "latency_ms": 12.5,
        "requested_provider": "ollama", "requested_model": "qwen3:4b-instruct",
        "requested_target": "provider:ollama", "actual_provider": "vllm",
        "actual_model": "fallback-model", "actual_target": "provider:vllm",
        "runtime_engine": "vllm", "protocol": "openai", "locality": "local",
        "response_source": "model", "fallback_level": 1,
        "fallback_reason": "requested_unavailable", "degraded_mode": True,
        "degradation_reason": "requested_unavailable", "mode": "degraded",
        "used_fallback": True, "context_used": True,
        "response_id": "resp-1", "conversation_id": "conv-1",
        "assistant_message_id": "msg-1", **LEARNING_SAMPLE_VALUES,
    }
    rendered = ChatRuntimeMetadata(**kwargs).to_dict()
    assert set(rendered) == CANONICAL_METADATA_KEYS | set(LEARNING_SAMPLE_VALUES)
    assert rendered["degraded_mode"] is True
    assert rendered["used_fallback"] is True
    # One schema feeds every transport: JSON-safe.
    assert json.dumps(rendered)


# --- CanonicalChatResponse: terminal orchestration output -------------------


@pytest.mark.parametrize("status", list(ChatExecutionStatus), ids=lambda s: s.value)
def test_canonical_response_round_trips_every_terminal_status(status):
    response = CanonicalChatResponse(
        response="census answer", correlation_id="corr-census",
        processing_time=1.5, status=status,
    )
    payload = json.loads(response.model_dump_json())
    assert payload["status"] == status.value
    restored = CanonicalChatResponse.model_validate_json(response.model_dump_json())
    assert restored.status == status
    assert restored.response == "census answer"
    assert restored.correlation_id == "corr-census"
    assert restored.processing_time == 1.5
    assert restored.used_fallback is False
    assert restored.context_used is False
    assert restored.structured_content == {}
    assert restored.actions == []
    assert restored.metadata == {}
    assert restored.telemetry == {}


@pytest.mark.parametrize(
    "missing", ["response", "correlation_id", "processing_time", "status"],
)
def test_canonical_response_required_fields_fail_closed(missing):
    payload = {
        "response": "answer", "correlation_id": "corr-1",
        "processing_time": 1.0, "status": "ok",
    }
    del payload[missing]
    with pytest.raises(ValidationError):
        CanonicalChatResponse(**payload)


# --- HTTP ChatResponse envelope ---------------------------------------------


def _http_envelope_payload():
    return {
        "response_id": "resp-1",
        "content": "census answer",
        "model": "local-model",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "metadata": {"correlation_id": "corr-census"},
        "timestamp": "2026-12-18T12:00:00Z",
    }


def test_http_envelope_defaults_rich_collections_to_empty():
    response = ChatResponse(**_http_envelope_payload())
    assert response.structured_content == {}
    assert response.actions == []
    assert response.citations == []
    assert response.sources == []
    assert response.attachments == []
    assert response.artifacts == []


def test_http_envelope_round_trips_the_full_rich_payload():
    payload = _http_envelope_payload()
    payload.update({
        "structured_content": {"presentation_id": "p-1"},
        "actions": [{"kind": "open_settings"}],
        "citations": [{"id": "source-1", "url": "https://example.org"}],
        "sources": [{"id": "source-1"}],
        "attachments": [{"source_id": "doc-1"}],
        "artifacts": [{"artifact_id": "art-1"}],
    })
    response = ChatResponse(**payload)
    restored = ChatResponse.model_validate_json(response.model_dump_json())
    assert restored.content == "census answer"
    assert restored.model == "local-model"
    assert restored.usage == {"prompt_tokens": 10, "completion_tokens": 5}
    assert restored.structured_content == {"presentation_id": "p-1"}
    assert restored.citations[0]["id"] == "source-1"
    assert restored.attachments[0]["source_id"] == "doc-1"
    assert restored.timestamp == response.timestamp


@pytest.mark.parametrize(
    "required", ["response_id", "content", "model", "usage", "metadata", "timestamp"],
)
def test_http_envelope_required_fields_fail_closed(required):
    payload = _http_envelope_payload()
    del payload[required]
    with pytest.raises(ValidationError):
        ChatResponse(**payload)
