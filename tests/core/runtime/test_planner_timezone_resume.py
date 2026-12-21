"""Planner timezone clarification resume contract.

The attended user's reply to the exact planner-timezone question is the only
recognized provenance; the resume rewrites the turn into the canonical daily
read and binds ``user_selected`` timezone metadata for that request.
"""

from __future__ import annotations

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)

QUESTION = "What are we doing today, do I have anything planned?"
CLARIFICATION = "What timezone should I use to check today's planner?"


def _request(messages):
    return ChatExecutionRequest(
        messages=messages,
        context=ChatExecutionContext(
            user_id="user-a", tenant_id="tenant-a",
            request_id="r1", correlation_id="c1",
        ),
    )


def _three_turns(reply: str):
    return _request([
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": CLARIFICATION},
        {"role": "user", "content": reply},
    ])


def test_valid_timezone_reply_resumes_the_daily_read():
    request = _three_turns("America/New_York")
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert request.metadata["timezone"] == "America/New_York"
    assert request.metadata["timezone_source"] == "user_selected"
    assert request.messages[-1]["content"] == QUESTION
    assert request.messages[-2]["content"] == CLARIFICATION  # untouched


def test_utc_reply_resumes():
    request = _three_turns("UTC")
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert request.metadata["timezone"] == "UTC"


def test_unknown_zone_is_not_treated_as_clarification():
    request = _three_turns("Not/AZone")
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert "timezone" not in (request.metadata or {})
    assert request.messages[-1]["content"] == "Not/AZone"


def test_sentence_with_extra_words_is_not_accepted():
    request = _three_turns("America/New_York please")
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert "timezone" not in (request.metadata or {})


def test_no_resume_when_previous_turn_is_not_the_clarification():
    request = _three_turns("America/New_York")
    request.messages[-2]["content"] = "Which city should I check?"
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert "timezone" not in (request.metadata or {})


def test_no_resume_when_preceding_user_turn_was_not_a_planner_read():
    request = _request([
        {"role": "user", "content": "Tell me a joke about servers."},
        {"role": "assistant", "content": CLARIFICATION},
        {"role": "user", "content": "America/New_York"},
    ])
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert "timezone" not in (request.metadata or {})


def test_no_resume_with_fewer_than_three_turns():
    request = _request([
        {"role": "assistant", "content": CLARIFICATION},
        {"role": "user", "content": "America/New_York"},
    ])
    ChatRuntime._resolve_pending_planner_timezone_followup(request)
    assert "timezone" not in (request.metadata or {})
