"""Regression proof for AG-UI projections over canonical chat events."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.ag_ui_event_projection import AGUIEventProjection


def chunk(kind: str, content: str = "", **metadata):
    return SimpleNamespace(type=kind, content=content, metadata=metadata)


def test_stream_lifecycle_preserves_text_and_requires_real_completion():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-1")
    assert p.begin() == {
        "type": "RUN_STARTED", "threadId": "tenant-thread", "runId": "run-1"
    }
    first = p.project(chunk("content", "Hello "))
    second = p.project(chunk("content", "world"))
    completed = p.project(chunk("complete"))
    assert [event["type"] for event in first] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT"
    ]
    assert first[1]["delta"] == "Hello "
    assert [event["type"] for event in second] == ["TEXT_MESSAGE_CONTENT"]
    assert second[0]["delta"] == "world"
    assert [event["type"] for event in completed] == [
        "TEXT_MESSAGE_END", "RUN_FINISHED"
    ]
    assert p.terminal
    assert p.fail_incomplete() == []
    assert p.project(chunk("complete")) == []


def test_incomplete_stream_fails_closed_and_never_fabricates_success():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    p.project(chunk("content", "partial"))
    terminal = p.fail_incomplete()
    assert [e["type"] for e in terminal] == ["TEXT_MESSAGE_END", "RUN_ERROR"]
    assert terminal[1]["code"] == "CHAT_SSE_MISSING_TERMINAL"
    assert p.project(chunk("complete")) == []


def test_runtime_errors_have_safe_provenance_and_no_internal_metadata_leak():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    error = p.project(chunk(
        "error", "Service unavailable", error_code="PROVIDER_OFFLINE",
        secret="never-expose", model_config={"api_key": "secret"}
    ))
    assert error == [{
        "type": "RUN_ERROR", "message": "Service unavailable",
        "code": "PROVIDER_OFFLINE"
    }]
    assert "never-expose" not in str(error)
    assert "api_key" not in str(error)



@pytest.mark.parametrize(
    "invalid_status",
    [[], {}, ["ready"], {"status": "ready"}, 100, True],
)
def test_malformed_learning_metadata_preserves_content_without_inventing_receipt(
    invalid_status,
):
    """Plugin/provider metadata cannot abort an otherwise valid text stream."""
    projection = AGUIEventProjection(thread_id="tenant-thread", run_id="run-typed")
    projection.begin()
    text_events = projection.project(chunk(
        "content", "Verified model text",
        execution_engine="deepagents",
        learning_signal_status=invalid_status,
        model_selection_source="canonical_registry",
        secret={"api_key": "never-expose"},
    ))
    assert [event["type"] for event in text_events] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
    ]
    assert text_events[1]["delta"] == "Verified model text"
    assert "karen.learning_decision" not in str(text_events)
    assert "never-expose" not in str(text_events)

    terminal = projection.project(chunk(
        "complete", transcript_persistence_status="persisted",
    ))
    assert [event["type"] for event in terminal] == [
        "TEXT_MESSAGE_END", "RUN_FINISHED",
    ]
    assert projection.terminal is True


@pytest.mark.parametrize(
    "invalid_source",
    [[], {}, ["authorized_memory_evidence"], {"source": "authorized_memory_evidence"},
     101, True],
)
def test_malformed_recall_source_finishes_without_forged_grounding(
    invalid_source,
):
    """Non-string metadata is not evidence and never crashes finality."""
    projection = AGUIEventProjection(thread_id="tenant-thread", run_id="recall-run")
    projection.begin()
    events = projection.project(chunk(
        "complete",
        transcript_persistence_status="already_persisted",
        cortex_intent="memory.recall",
        response_source=invalid_source,
        actual_provider="vllm",
        actual_model="local-model",
        secret="never-expose",
    ))
    assert [event["type"] for event in events] == ["CUSTOM", "RUN_FINISHED"]
    assert events[0]["name"] == "karen.response_integrity.v1"
    assert events[0]["value"] == {
        "output_truncated": False,
        "cortex_intent": "memory.recall",
        "personal_recall_grounded": False,
    }
    assert "karen.execution_receipt.v1" not in str(events)
    assert "never-expose" not in str(events)
    assert projection.terminal is True


@pytest.mark.parametrize(
    "attested_source",
    ["authorized_memory_evidence", "authorized_conversation_evidence"],
)
def test_valid_authorized_recall_source_retains_grounded_receipt(attested_source):
    projection = AGUIEventProjection(thread_id="tenant-thread", run_id="recall-run")
    projection.begin()
    events = projection.project(chunk(
        "complete",
        transcript_persistence_status="persisted",
        cortex_intent="memory.recall",
        response_source=attested_source,
    ))
    assert [event["type"] for event in events] == ["CUSTOM", "RUN_FINISHED"]
    assert events[0]["value"] == {
        "output_truncated": False,
        "cortex_intent": "memory.recall",
        "personal_recall_grounded": True,
        "evidence_source": attested_source,
    }



def test_agent_activity_does_not_fabricate_langgraph_progress():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "agent_step", "Research", step_id="s1",
        event_type="agent_step_completed", status="completed",
        agent_id="researcher", secret="internal"
    ))
    assert [event["type"] for event in events] == [
        "ACTIVITY_SNAPSHOT", "CUSTOM",
    ]
    assert events[0]["messageId"] == "activity-3:run-10:researcher-s1"
    assert events[0]["activityType"] == "KAREN_AGENT_STEP"
    assert events[0]["content"]["status"] == "completed"
    assert events[0]["content"]["runId"] == "run"
    assert "eventId" not in events[0]["content"]  # No fabricated persisted-event identity.
    assert events[1]["name"] == "karen.agent_step"
    assert events[1]["value"]["status"] == "completed"
    assert "secret" not in str(events)
    assert p.project(chunk("status", "Waiting"))[0]["name"] == "karen.status"


def test_agent_activity_id_is_unique_per_agent_even_when_step_id_matches():
    projector = AGUIEventProjection(thread_id="thread", run_id="run-1")
    projector.begin()
    first = projector.project(chunk(
        "agent_step", "First agent working",
        step_id="shared-step", agent_id="researcher",
        status="running", event_type="agent_step_started",
    ))
    second = projector.project(chunk(
        "agent_step", "Second agent working",
        step_id="shared-step", agent_id="writer",
        status="running", event_type="agent_step_started",
    ))
    finished = projector.project(chunk(
        "agent_step", "First agent finished",
        step_id="shared-step", agent_id="researcher",
        status="completed", event_type="agent_step_completed",
    ))
    assert first[0]["messageId"] != second[0]["messageId"]
    assert first[0]["messageId"] == finished[0]["messageId"]
    assert first[0]["content"]["agentId"] == "researcher"
    assert second[0]["content"]["agentId"] == "writer"


def test_agent_activity_ids_do_not_collide_on_delimiter_boundaries():
    projector = AGUIEventProjection(thread_id="thread", run_id="run")
    projector.begin()
    one = projector.project(chunk(
        "agent_step", step_id="c", agent_id="a-b", status="running",
    ))
    two = projector.project(chunk(
        "agent_step", step_id="b-c", agent_id="a", status="running",
    ))
    assert one[0]["messageId"] != two[0]["messageId"]


def test_tool_projection_never_exposes_args_or_invents_unseen_start():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    assert p.project(chunk(
        "tool", step_id="tool-1", tool_name="search", phase="completed",
        arguments={"token": "secret"}
    )) == []  # A step ID is not a tool-call ID.
    out_of_order = p.project(chunk(
        "tool", tool_call_id="tool-1", tool_name="search", phase="completed",
        arguments={"token": "secret"}
    ))
    assert [event["type"] for event in out_of_order] == ["CUSTOM"]
    started = p.project(chunk(
        "tool", tool_call_id="tool-2", tool_name="search", phase="started",
        arguments={"token": "secret"}
    ))
    finished = p.project(chunk(
        "tool", tool_call_id="tool-2", tool_name="search", phase="completed",
        result={"token": "secret"}
    ))
    assert [event["type"] for event in started] == ["CUSTOM", "TOOL_CALL_START"]
    assert [event["type"] for event in finished] == ["CUSTOM", "TOOL_CALL_END"]
    assert "secret" not in str(started + finished)


def test_citation_and_approval_custom_events_are_allowlisted():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    citations = p.project(chunk("citation", citations=[{
        "id": "source-1", "title": "Title",
        "url": "https://example.org", "secret": "private"
    }]))
    assert citations[0]["name"] == "karen.citations"
    assert "private" not in str(citations)
    approval = p.project(chunk(
        "approval", "User approval required", approval_id="a1", token="private"
    ))
    assert approval[0]["value"]["approval_id"] == "a1"
    assert "private" not in str(approval)
    assert not p.terminal


def test_projection_rejects_invalid_state_transitions():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    with pytest.raises(RuntimeError, match="begin"):
        p.project(chunk("content", "no run"))
    p.begin()
    with pytest.raises(RuntimeError, match="already started"):
        p.begin()
    with pytest.raises(ValueError):
        AGUIEventProjection(thread_id="", run_id="run")


def test_deepagents_step_updates_reuse_one_activity_message():
    p = AGUIEventProjection(thread_id="tenant-scoped-thread", run_id="agent-run")
    p.begin()
    started = p.project(chunk(
        "agent_step", "Agent step running.",
        event_type="agent_step_started", step_id="step-7", agent_id="researcher",
        status="running", execution_engine="deepagents",
    ))
    completed = p.project(chunk(
        "agent_step", "Agent step completed.",
        event_type="agent_step_completed", step_id="step-7", agent_id="researcher",
        status="completed", execution_engine="deepagents",
    ))
    assert started[0]["type"] == "ACTIVITY_SNAPSHOT"
    assert started[0]["messageId"] == completed[0]["messageId"]
    assert started[0]["content"]["status"] == "running"
    assert completed[0]["content"]["status"] == "completed"
    assert not any(e["type"] == "TEXT_MESSAGE_CONTENT" for e in started + completed)


def test_deepagents_tool_failure_does_not_fabricate_result_or_tool_args():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    started = p.project(chunk(
        "tool", tool_name="web_search", tool_call_id="real-call-1",
        step_id="step-7", phase="started", arguments={"secret": "hidden"},
    ))
    failed = p.project(chunk(
        "tool", tool_name="web_search", tool_call_id="real-call-1",
        step_id="step-7", phase="failed", result={"secret": "hidden"},
    ))
    assert [e["type"] for e in started] == ["CUSTOM", "TOOL_CALL_START"]
    assert [e["type"] for e in failed] == ["CUSTOM", "TOOL_CALL_END"]
    assert started[1]["toolCallId"] == failed[1]["toolCallId"]
    assert failed[0]["value"]["phase"] == "failed"
    assert "TOOL_CALL_RESULT" not in str(started + failed)
    assert "secret" not in str(started + failed)
    assert p.project(chunk(
        "tool", tool_name="web_search", tool_call_id="real-call-1",
        phase="completed",
    )) == [p._custom("karen.tool_activity", {
        "tool_call_id": "real-call-1", "name": "web_search", "phase": "completed",
    })]


def test_deepagents_events_do_not_cross_run_or_reuse_message_identity():
    def project(run_id):
        p = AGUIEventProjection(thread_id="thread", run_id=run_id)
        p.begin()
        return p.project(chunk(
            "agent_step", status="running",
            step_id="step-1", agent_id="researcher",
        ))[0]["messageId"]
    assert project("run-1") != project("run-2")


def test_missing_agent_identity_never_creates_activity():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    assert p.project(chunk("agent_step", status="running", step_id="step-1")) == []
    assert p.project(chunk("agent_step", status="complete",
                           step_id="step-1", agent_id="researcher")) == []


def test_deepagents_opt_in_plan_emits_real_activity_snapshots_only():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-7")
    p.begin()
    start = p.project(chunk(
        "agent_step",
        content="Deep Agents plan running.",
        step_id="deepagents-todo-123",
        agent_id="researcher",
        status="running",
        event_type="deepagents_plan_running",
        source="deepagents",
        activity_kind="plan",
    ))
    complete = p.project(chunk(
        "agent_step",
        content="Deep Agents plan completed.",
        step_id="deepagents-todo-123",
        agent_id="researcher",
        status="completed",
        event_type="deepagents_plan_completed",
        source="deepagents",
        activity_kind="plan",
    ))
    assert start[0]["type"] == "ACTIVITY_SNAPSHOT"
    assert start[0]["activityType"] == "KAREN_DEEPAGENTS_PLAN"
    assert start[0]["messageId"] == complete[0]["messageId"]
    assert start[0]["content"]["status"] == "running"
    assert complete[0]["content"]["status"] == "completed"
    assert not any(e["type"].startswith("SUBAGENT") for e in start + complete)


def test_deepagents_real_task_callback_emits_native_subagent_lifecycle():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-7")
    p.begin()

    def stage(status, callback_id="actual-task-123"):
        return p.project(chunk(
            "agent_step",
            content=f"Deep Agents subagent {status}.",
            step_id=f"deepagents-{callback_id}",
            agent_id="researcher",
            status=status,
            event_type=f"deepagents_subagent_{status}",
            source="deepagents",
            activity_kind="subagent",
            subagent_run_id=callback_id,
            internal_args={"private": "never-reveal"},
        ))

    start = stage("running")
    assert [e["type"] for e in start] == [
        "ACTIVITY_SNAPSHOT", "CUSTOM", "SUBAGENT_STARTED",
    ]
    assert start[0]["activityType"] == "KAREN_DEEPAGENTS_SUBAGENT"
    assert start[2]["subagentRunId"] == "actual-task-123"
    assert start[2]["name"] == "task"
    assert [e["type"] for e in stage("running")] == [
        "ACTIVITY_SNAPSHOT", "CUSTOM",
    ]
    finish = stage("completed")
    assert finish[-1]["type"] == "SUBAGENT_FINISHED"
    assert finish[-1]["subagentRunId"] == start[-1]["subagentRunId"]
    assert "SUBAGENT_FINISHED" not in [e["type"] for e in stage("completed")]
    assert "never-reveal" not in str(start + finish)


def test_deepagents_subagent_failure_is_explicit_but_never_exposes_error():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-8")
    p.begin()
    p.project(chunk(
        "agent_step", "Delegation running",
        step_id="deepagents-task-1", agent_id="researcher",
        status="running", event_type="deepagents_subagent_running",
        source="deepagents", activity_kind="subagent",
        subagent_run_id="actual-task-1",
    ))
    failed = p.project(chunk(
        "agent_step", "Secret provider exception",
        step_id="deepagents-task-1", agent_id="researcher",
        status="failed", event_type="deepagents_subagent_failed",
        source="deepagents", activity_kind="subagent",
        subagent_run_id="actual-task-1", exception="credentials leaked",
    ))
    assert failed[-1] == {
        "type": "SUBAGENT_ERROR", "subagentRunId": "actual-task-1",
        "message": "Delegated task failed.",
    }
    assert "credentials leaked" not in str(failed)
    assert "Secret provider exception" not in str(failed)
    assert failed[0]["content"]["description"] == "Deep Agents subagent failed."


def test_unobserved_subagent_completion_cannot_invent_start_or_finish():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    received = p.project(chunk(
        "agent_step", "Task completed",
        step_id="deepagents-not-started",
        agent_id="researcher",
        status="completed", event_type="deepagents_subagent_completed",
        source="deepagents", activity_kind="subagent",
        subagent_run_id="not-started",
    ))
    assert [e["type"] for e in received] == ["ACTIVITY_SNAPSHOT", "CUSTOM"]


def test_checkpoint_status_requires_acknowledged_persistence_and_never_implies_resume():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-1")
    p.begin()
    events = p.project(chunk(
        "status",
        "Agent state checkpoint persisted. Automatic resume is not enabled.",
        source="deepagents", step_id="step-1",
        checkpoint_verified=True, resumable=False,
        checkpoint_bytes={"password": "must-not-leak"},
    ))
    assert events == [{
        "type": "CUSTOM", "name": "karen.checkpoint",
        "value": {
            "step_id": "step-1",
            "checkpoint_verified": True,
            "resumable": False,
            "message": "Agent checkpoint persisted. Resume is not available.",
        },
    }]
    assert "must-not-leak" not in str(events)


def test_checkpoint_without_verifiable_saved_state_is_only_an_ordinary_status():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "status", "Checkpoint requested",
        source="deepagents", step_id="step-1",
        checkpoint_verified=False, resumable=True,
    ))
    assert not any(e.get("name") == "karen.checkpoint" for e in events)
    assert not any(e.get("value", {}).get("resumable") is True for e in events)


def test_deepagents_content_discloses_learning_provenance_without_private_memory():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-1")
    p.begin()
    events = p.project(chunk(
        "content", "Finished research.",
        execution_engine="deepagents",
        model_selection_source="learning_operational_reliability_v1",
        learning_signal_status="ready",
        learning_signal_version="model_operational_outcome_v1",
        learned_context_status="resolved",
        learned_memory_refs_included=2,
        raw_memory={"secret": "must-not-appear"},
        learned_model_scores={"unverified_quality": 100},
    ))
    assert [e["type"] for e in events] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "CUSTOM",
    ]
    assert events[2]["name"] == "karen.learning_decision"
    assert events[2]["value"] == {
        "selection_source": "learning_operational_reliability_v1",
        "learning_signal_status": "ready",
        "learning_signal_version": "model_operational_outcome_v1",
        "learned_context_status": "resolved",
        "included_memory_refs": 2,
        "claim": "operational_evidence_only",
    }
    assert "must-not-appear" not in str(events)
    assert "unverified_quality" not in str(events)


def test_agui_does_not_fabricate_learning_on_unobserved_activity():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "content", "Answer",
        execution_engine="deepagents",
        model_selection_source="the_model_is_genius",
        learning_signal_status="ready",
        learned_memory_refs_included=-15,
    ))
    assert [e["type"] for e in events] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
    ]


def test_agui_cannot_repeat_learning_badge_on_incremental_chunks():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    args = {
        "execution_engine": "deepagents",
        "model_selection_source": "baseline_insufficient_evidence",
        "learning_signal_status": "cold_start",
    }
    first = p.project(chunk("content", "Part A", **args))
    second = p.project(chunk("content", "Part B", **args))
    assert len([event for event in first + second
                if event.get("name") == "karen.learning_decision"]) == 1


def test_agui_reports_shadow_learning_without_claiming_an_active_model_switch():
    p = AGUIEventProjection(thread_id="tenant-thread", run_id="run-shadow")
    p.begin()
    events = p.project(chunk(
        "content", "Research result",
        execution_engine="deepagents",
        model_selection_source="shadow_operational_recommendation",
        learning_signal_status="ready",
        learning_signal_version="model_operational_outcome_v1",
        learned_context_status="resolved",
        learned_memory_refs_included=2,
        recommended_model="unpromoted-model-b",
        raw_memory={"secret": "private"},
    ))
    provenance = next(
        e for e in events if e.get("name") == "karen.learning_decision"
    )["value"]
    assert provenance["selection_source"] == "shadow_operational_recommendation"
    assert provenance["claim"] == "operational_evidence_only"
    assert "unpromoted-model-b" not in str(events)
    assert "private" not in str(events)


def test_presentation_requires_verified_bounded_runtime_evidence():
    envelope = {
        "schema_version": 1,
        "presentation_id": "p-1",
        "component_type": "weather.observation",
        "data": {"location": "Detroit", "temperature_f": 60.3},
        "evidence_ref": "tool-receipt-1",
    }
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    assert projection.project(chunk("presentation", presentation=envelope)) == []
    assert projection.project(chunk(
        "presentation", presentation=envelope, presentation_verified=False
    )) == []
    events = projection.project(chunk(
        "presentation", presentation=envelope, presentation_verified=True
    ))
    assert events == [{
        "type": "CUSTOM", "name": "karen.presentation.v1", "value": envelope,
    }]
    invalid = [
        {**envelope, "component_type": "javascript"},
        {**envelope, "evidence_ref": ""},
        {**envelope, "data": {"text": "x" * 40000}},
        {**envelope, "schema_version": True},
        {**envelope, "data": {"value": float("nan")}},
        {**envelope, "unexpected": "ignored"},
    ]
    for bad in invalid:
        assert projection.project(chunk(
            "presentation", presentation=bad, presentation_verified=True
        )) == []


def test_presentation_rejects_verified_flag_when_weather_evidence_is_invalid():
    base = {
        "schema_version": 1,
        "presentation_id": "weather-1",
        "component_type": "weather.observation",
        "evidence_ref": "receipt-1",
    }
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    for bad in (
        {"location": "Detroit"},
        {"location": "Detroit", "temperature_f": "60%"},
        {"location": "Detroit", "temperature_f": 60, "temperatureF": 85},
        {"location": "Detroit", "temperature_f": float("inf")},
        {"location": "", "temperature_f": 60},
    ):
        assert p.project(chunk("presentation", presentation={
            **base, "data": bad,
        }, presentation_verified=True)) == []
    valid = {**base, "data": {"location": "Detroit", "temperature_f": 60.3}}
    assert p.project(chunk(
        "presentation", presentation=valid, presentation_verified=True
    ))[0]["name"] == "karen.presentation.v1"


def test_canonical_presentation_stream_event_projects_through_same_ag_ui_path():
    from ai_karen_engine.core.runtime.chat_runtime_contract import (
        ChatStreamChunk, ChatStreamEventType,
    )

    payload = {
        "schema_version": 1,
        "presentation_id": "weather-request-1",
        "component_type": "weather.observation",
        "evidence_ref": "request-1:authorized-weather-tool",
        "correlation_id": "corr-1",
        "data": {"location": "Detroit", "temperature_f": 60.3},
    }
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    event = ChatStreamChunk(
        type=ChatStreamEventType.PRESENTATION,
        content="",
        correlation_id="corr-1",
        metadata={"presentation_verified": True, "presentation": payload},
    )
    assert projection.project(event) == [{
        "type": "CUSTOM",
        "name": "karen.presentation.v1",
        "value": payload,
    }]


def test_presentation_projection_redacts_unrelated_tool_result_fields():
    envelope = {
        "schema_version": 1,
        "presentation_id": "weather-1",
        "component_type": "weather.observation",
        "evidence_ref": "receipt-1",
        "data": {
            "location": "Detroit", "temperature_f": 60.3,
            "humidity": 70, "api_key": "never-expose",
            "tool_arguments": {"secret": "not-public"},
            "debug": "internal reasoning",
        },
    }
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    events = projection.project(chunk(
        "presentation", presentation=envelope, presentation_verified=True,
    ))
    assert len(events) == 1
    assert events[0]["value"]["data"] == {
        "location": "Detroit", "temperature_f": 60.3, "humidity": 70,
    }
    assert "never-expose" not in str(events)
    assert "not-public" not in str(events)
    assert "internal reasoning" not in str(events)


def test_authorized_planner_presentation_is_emitted_as_read_only_ag_ui_data():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.chat_runtime_contract import (
        ChatStreamChunk, ChatStreamEventType,
    )
    from types import SimpleNamespace

    envelope = {
        "schema_version": 1,
        "presentation_id": "planner-request-1",
        "component_type": "planner.task_list",
        "evidence_ref": "planner-owned-read:request-1",
        "correlation_id": "request-1",
        "data": {"tasks": [
            {"id": "task-1", "title": "Review build", "status": "todo"},
            {"id": "task-2", "title": "Ship release", "status": "in_progress"},
        ]},
    }
    decision = SimpleNamespace(intent="planner.read")
    plan = SimpleNamespace(allowed_capabilities=["planner.read"])
    result = SimpleNamespace(
        success=True, degraded=False, source="planner", source_id="planner.read",
        payload={"presentation": envelope},
    )
    verified = ChatRuntime._verified_planner_presentation(decision, plan, result)
    assert verified == envelope

    projector = AGUIEventProjection(thread_id="owned-thread", run_id="run-1")
    projector.begin()
    event = ChatStreamChunk(
        type=ChatStreamEventType.PRESENTATION,
        content="", correlation_id="request-1",
        metadata={"presentation_verified": True, "presentation": verified},
    )
    assert projector.project(event) == [{
        "type": "CUSTOM", "name": "karen.presentation.v1", "value": envelope,
    }]
    assert ChatRuntime._verified_planner_presentation(
        decision, SimpleNamespace(allowed_capabilities=[]), result,
    ) is None
    assert projector.project(ChatStreamChunk(
        type=ChatStreamEventType.PRESENTATION,
        content="", correlation_id="request-1",
        metadata={"presentation": envelope, "presentation_verified": False},
    )) == []


def test_complete_emits_allowlisted_execution_receipt_before_terminal():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "complete",
        requested_provider="ollama",
        requested_model="local-model",
        actual_provider="vllm",
        actual_model="fallback-model",
        response_source="provider",
        runtime_engine="vllm",
        fallback_level=1,
        degraded_mode=True,
        degradation_reason="requested_unavailable",
        persona_id="persona-verified",
        persona_selection_revision=12,
        secret="never-expose",
        provider_attempts=[{"api_key": "never-expose"}],
    ))
    assert [e["type"] for e in events] == ["CUSTOM", "RUN_FINISHED"]
    assert events[0]["name"] == "karen.execution_receipt.v1"
    receipt = events[0]["value"]
    assert receipt["requested_model"] == "local-model"
    assert receipt["actual_model"] == "fallback-model"
    assert receipt["fallback_level"] == 1
    assert receipt["degraded_mode"] is True
    assert receipt["persona_id"] == "persona-verified"
    assert receipt["persona_selection_revision"] == 12
    assert "never-expose" not in str(events)


@pytest.mark.parametrize(
    "persistence_status", ["failed", "rejected", "skipped", "unknown_write_status", 0],
)
def test_unsaved_transcript_is_run_error_not_success_or_model_receipt(
    persistence_status: str,
) -> None:
    """Canonical transcript failure must win over generated model text."""
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    projection.project(chunk("content", "Generated but unsaved answer"))
    events = projection.project(chunk(
        "complete",
        status="degraded",
        transcript_persistence_status=persistence_status,
        transcript_persistence_reason="private-db-error-never-expose",
        actual_provider="local",
        actual_model="verified-model",
        response_source="model",
        assistant_message_id="never-confirm-unsaved-id",
        secret={"api_key": "never-expose"},
    ))
    assert [event["type"] for event in events] == ["TEXT_MESSAGE_END", "RUN_ERROR"]
    assert events[-1] == {
        "type": "RUN_ERROR",
        "message": (
            "The response could not be saved. Check verified "
            "conversation history before retrying."
        ),
        "code": "CHAT_TRANSCRIPT_PERSISTENCE_FAILED",
    }
    assert "private-db-error-never-expose" not in str(events)
    assert "never-confirm-unsaved-id" not in str(events)
    assert "never-expose" not in str(events)
    assert "karen.execution_receipt.v1" not in str(events)
    assert projection.terminal is True
    assert projection.project(chunk("complete", transcript_persistence_status="persisted")) == []
    assert projection.fail_incomplete() == []


@pytest.mark.parametrize("persistence_status", ["persisted", "already_persisted"])
def test_confirmed_transcript_is_allowed_to_complete_without_fabricated_receipt(
    persistence_status: str,
) -> None:
    """Only the canonical owner's confirmed statuses establish a durable turn."""
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    events = projection.project(chunk(
        "complete", transcript_persistence_status=persistence_status,
        actual_provider=None, actual_model=None, response_source="direct_capability",
    ))
    assert events == [{"type": "RUN_FINISHED", "threadId": "thread", "runId": "run"}]
    assert projection.terminal is True
    assert projection.fail_incomplete() == []


def test_degraded_memory_with_durable_transcript_remains_a_finished_run() -> None:
    """A memory-only failure must not be mistaken for a failed chat write."""
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    events = projection.project(chunk(
        "complete",
        status="degraded",
        degraded_mode=True,
        memory_persistence_status="failed",
        transcript_persistence_status="persisted",
        actual_provider="local",
        actual_model="verified-model",
        response_source="model",
    ))
    assert [event["type"] for event in events] == ["CUSTOM", "RUN_FINISHED"]
    assert events[0]["name"] == "karen.execution_receipt.v1"


def test_complete_without_verified_execution_identity_does_not_invent_receipt():
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "complete", requested_provider="ollama", requested_model="missing",
        actual_provider="", secret="never-expose",
    ))
    assert [e["type"] for e in events] == ["RUN_FINISHED"]
    assert "karen.execution_receipt.v1" not in str(events)


def test_time_capability_projects_attested_card_without_inventing_model_receipt():
    """An observed clock is a real capability execution, not a model run."""
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        DirectCapabilityResult,
    )

    observed = DirectCapabilityResult(
        handled=True, success=True, source="plugin", source_id="time-query",
        text="It's 10:42 PM.", payload={
            "formatted": "10:42 PM", "timezone": "America/Detroit",
        },
    )
    metadata = observed.normalized_metadata()
    assert metadata["runtime_engine"] == "direct_capability"
    assert metadata["actual_provider"] is None
    assert metadata["actual_model"] is None

    envelope = {
        "schema_version": 1,
        "presentation_id": "time-req-1",
        "component_type": "time.observation",
        "evidence_ref": "req-1:time-query",
        "correlation_id": "corr-1",
        "data": {"formatted": "10:42 PM", "timezone": "America/Detroit"},
    }
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    events = projection.project(chunk(
        "presentation", presentation_verified=True, presentation=envelope,
    ))
    assert events == [{
        "type": "CUSTOM",
        "name": "karen.presentation.v1",
        "value": envelope,
    }]
    completed = projection.project(chunk("complete", **metadata))
    assert completed == [{"type": "RUN_FINISHED", "threadId": "thread", "runId": "run"}]
    assert "karen.execution_receipt.v1" not in str(events + completed)


@pytest.mark.parametrize(
    ("persona_id", "revision"),
    [
        ("", 2),
        (" ", 2),
        ("\t", 2),
        ("p" * 129, 2),
        ("valid", -1),
        ("valid", True),
        ("valid", "2"),
        ("valid", 2**53),
        ({"client": "forgery"}, 2),
    ],
)
def test_persona_execution_receipt_rejects_unbounded_or_untyped_identity(
    persona_id, revision,
):
    p = AGUIEventProjection(thread_id="thread", run_id="run")
    p.begin()
    events = p.project(chunk(
        "complete",
        actual_provider="vllm",
        actual_model="observed-model",
        response_source="model",
        persona_id=persona_id,
        persona_selection_revision=revision,
        secret="never-expose",
    ))
    receipt = events[0]["value"]
    assert "persona_id" not in receipt
    assert "persona_selection_revision" not in receipt
    assert "never-expose" not in str(events)


@pytest.mark.parametrize("request_id", ["actual-request_1", None, "", "x" * 129, "bad/request", "bad\nrequest", 123])
def test_execution_receipt_runtime_identity_comes_only_from_typed_envelope(request_id):
    projector = AGUIEventProjection(thread_id="thread", run_id="transport-only")
    projector.begin()
    event = chunk(
        "complete", actual_provider="local", actual_model="model",
        response_source="local_inference", runtime_request_id="untrusted",
        request_id="untrusted-metadata", transcript_persistence_status="persisted",
    )
    event.request_id = request_id
    events = projector.project(event)
    receipt = events[0]["value"]
    assert events[0]["name"] == "karen.execution_receipt.v1"
    if request_id == "actual-request_1":
        assert receipt["runtime_request_id"] == request_id
    else:
        assert "runtime_request_id" not in receipt
    assert "untrusted" not in str(receipt)
    assert "transport-only" not in str(receipt)


def test_agui_projects_validated_automation_proposal_and_receipt_custom_events():
    proposal_payload = {
        "proposal_id": "prop_1234",
        "title": "Daily Detroit news curation",
        "objective": "Daily Detroit news curation",
        "schedule_label": "Daily at 07:00 (America/Detroit)",
        "schedule": "0 7 * * *",
        "timezone_id": "America/Detroit",
        "local_time": "07:00:00",
        "agent": "researcher",
        "required_capabilities": ["automation.create", "agent:researcher", "web.search"],
        "web_search_required": True,
        "web_search_available": False,
        "status": "awaiting_confirmation",
        "confirmed": False,
        "persisted": False,
    }
    p1 = AGUIEventProjection(thread_id="thread", run_id="run-prop")
    p1.begin()
    events1 = p1.project(chunk(
        "complete",
        response_source="automation_proposal",
        capability_executor="automation.create",
        structured_content={"automation_proposal": proposal_payload},
        transcript_persistence_status="persisted",
    ))
    assert events1[0]["name"] == "karen.automation_proposal.v1"
    assert events1[0]["value"] == proposal_payload

    receipt_payload = {
        "task_id": "task_1234",
        "cron_id": "cron_1234",
        "task_name": "Daily Detroit news curation",
        "schedule": "0 7 * * *",
        "next_run": "2026-12-03T12:00:00+00:00",
        "timestamp_utc": "2026-12-03T12:00:00+00:00",
        "timezone_id": "America/Detroit",
        "local_time": "07:00:00",
        "local_datetime": "2026-12-03T07:00:00-05:00",
        "agent": "researcher",
        "status": "scheduled",
        "replayed": False,
        "web_search_available": False,
    }
    p2 = AGUIEventProjection(thread_id="thread", run_id="run-rcpt")
    p2.begin()
    events2 = p2.project(chunk(
        "complete",
        response_source="postgresql_automation_schedule",
        capability_executor="automation.create",
        structured_content={"automation_receipt": receipt_payload},
        transcript_persistence_status="persisted",
    ))
    assert events2[0]["name"] == "karen.automation_receipt.v1"
    assert events2[0]["value"] == receipt_payload

    # Tampered proposal/receipt must be silently dropped, never forged.
    p3 = AGUIEventProjection(thread_id="thread", run_id="run-bad")
    p3.begin()
    events3 = p3.project(chunk(
        "complete",
        response_source="automation_proposal",
        capability_executor="automation.create",
        structured_content={"automation_proposal": {**proposal_payload, "persisted": True}},
        transcript_persistence_status="persisted",
    ))
    assert [ev["type"] for ev in events3] == ["RUN_FINISHED"]



@pytest.fixture
def standalone_save_receipt():
    return {
        "task_id": "task_" + "a" * 32,
        "task_name": "Inspect registered research tools",
        "agent": "research",
        "persisted_at": "2026-12-02T18:00:00-05:00",
        "status": "saved",
        "replayed": False,
    }


@pytest.mark.parametrize("replayed", [False, True])
def test_standalone_save_receipt_preserves_original_persistence_evidence(
    standalone_save_receipt, replayed,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_standalone_task_save_receipt,
    )

    raw = {**standalone_save_receipt, "replayed": replayed}
    result = validate_standalone_task_save_receipt(raw)
    assert result == {**raw, "persisted_at": "2026-12-02T23:00:00+00:00"}
    assert result is not raw
    assert "execution_id" not in result
    assert "cron_id" not in result


@pytest.mark.parametrize(("key", "value"), [
    ("task_id", "task_short"),
    ("task_id", "task_" + "G" * 32),
    ("task_name", "x" * 121),
    ("task_name", ""),
    ("agent", "research/foreign"),
    ("agent", ["research"]),
    ("persisted_at", "2026-12-02T23:00:00"),
    ("persisted_at", "2026-02-30T23:00:00Z"),
    ("persisted_at", "2026-12-02T23:00:00+00:60"),
    ("persisted_at", "2026-12-02T23:00:00+24:00"),
    ("persisted_at", "0001-01-01T00:00:00+01:00"),
    ("persisted_at", 0),
    ("status", "scheduled"),
    ("status", "running"),
    ("status", "Pending"),
    ("replayed", 1),
    ("replayed", "false"),
    ("cron_id", "cron_forged"),
    ("execution_id", "run_forged"),
    ("next_run", "tomorrow"),
    ("tenant_id", "foreign"),
    ("persisted", True),
])
def test_standalone_save_receipt_rejects_invalid_or_unrelated_evidence(
    standalone_save_receipt, key, value,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_standalone_task_save_receipt,
    )

    assert validate_standalone_task_save_receipt(
        {**standalone_save_receipt, key: value}
    ) is None


def test_standalone_save_receipt_cannot_be_promoted_to_scheduled_event(
    standalone_save_receipt,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_automation_receipt,
        validate_standalone_task_save_receipt,
    )

    assert validate_automation_receipt(standalone_save_receipt) is None
    for key in standalone_save_receipt:
        assert validate_standalone_task_save_receipt({
            k: v for k, v in standalone_save_receipt.items() if k != key
        }) is None
    projection = AGUIEventProjection(thread_id="thread", run_id="run")
    projection.begin()
    events = projection.project(chunk(
        "complete",
        response_source="postgresql_automation_schedule",
        capability_executor="automation.create",
        structured_content={"automation_receipt": standalone_save_receipt},
        transcript_persistence_status="persisted",
    ))
    assert [event["type"] for event in events] == ["RUN_FINISHED"]


@pytest.fixture
def standalone_proposal_fixture():
    from datetime import datetime, timezone
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        build_standalone_task_proposal_binding,
    )

    scope = {
        "owner_user_id": "user-1",
        "owner_tenant_id": "tenant-1",
        "owner_conversation_id": "conversation-1",
        "original_request": "Save an agent task to inspect available tools",
        "now": datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc),
    }
    payload = {
        "purpose": "Inspect available tools",
        "primary_agent": "research",
        "acceptance_criteria": "Return observed tools only",
    }
    return scope, payload, build_standalone_task_proposal_binding(**scope, **payload)


def test_standalone_proposal_identity_is_new_per_offer_stable_on_readback(
    standalone_proposal_fixture,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        build_standalone_task_proposal_binding,
        validate_standalone_task_proposal_binding,
        validate_automation_proposal,
    )

    scope, payload, binding = standalone_proposal_fixture
    second = build_standalone_task_proposal_binding(**scope, **payload)
    assert second["commitment_id"] != binding["commitment_id"]
    for _ in range(2):
        assert validate_standalone_task_proposal_binding(binding, **scope) == binding
    assert binding["authorization_granted"] is False
    assert validate_automation_proposal(binding) is None
    assert scope["original_request"] not in binding.values()


@pytest.mark.parametrize(("key", "replacement"), [
    ("kind", "recurring_schedule.v1"),
    ("commitment_id", "commit_" + "a" * 32),
    ("owner_user_id", "user-2"),
    ("owner_tenant_id", "tenant-2"),
    ("owner_conversation_id", "conversation-2"),
    ("original_request_digest", "a" * 64),
    ("purpose", "Changed objective"),
    ("primary_agent", "another-agent"),
    ("acceptance_criteria", "Changed acceptance criteria"),
    ("expires_at", "2026-12-03T09:20:00+00:00"),
    ("authorization_granted", True),
    ("proposal_digest", "0" * 64),
    ("cron_id", "cron_forged"),
    ("execution_id", "run_forged"),
])
def test_standalone_proposal_rejects_changed_bound_fields(
    standalone_proposal_fixture, key, replacement,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_standalone_task_proposal_binding,
    )

    scope, _, binding = standalone_proposal_fixture
    assert validate_standalone_task_proposal_binding(
        {**binding, key: replacement}, **scope,
    ) is None


@pytest.mark.parametrize(("key", "replacement"), [
    ("owner_user_id", "user-2"),
    ("owner_tenant_id", "tenant-2"),
    ("owner_conversation_id", "conversation-2"),
    ("original_request", "A different task"),
])
def test_standalone_proposal_rejects_mismatched_trusted_scope(
    standalone_proposal_fixture, key, replacement,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_standalone_task_proposal_binding,
    )

    scope, _, binding = standalone_proposal_fixture
    assert validate_standalone_task_proposal_binding(
        binding, **{**scope, key: replacement},
    ) is None


def test_standalone_proposal_expiry_and_required_fields(standalone_proposal_fixture):
    from datetime import timedelta
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        validate_standalone_task_proposal_binding,
    )

    scope, _, binding = standalone_proposal_fixture
    for delta in (timedelta(minutes=30), timedelta(minutes=-1)):
        assert validate_standalone_task_proposal_binding(
            binding, **{**scope, "now": scope["now"] + delta},
        ) is None
    for key in binding:
        assert validate_standalone_task_proposal_binding(
            {k: v for k, v in binding.items() if k != key}, **scope,
        ) is None


@pytest.mark.parametrize(("key", "replacement"), [
    ("purpose", ""),
    ("purpose", "x" * 501),
    ("primary_agent", "agent/foreign"),
    ("acceptance_criteria", "x" * 4001),
    ("owner_conversation_id", ""),
    ("original_request", ""),
])
def test_standalone_proposal_rejects_invalid_creation(
    standalone_proposal_fixture, key, replacement,
):
    from ai_karen_engine.core.runtime.automation_receipt_contract import (
        build_standalone_task_proposal_binding,
    )

    scope, payload, _ = standalone_proposal_fixture
    with pytest.raises(ValueError):
        build_standalone_task_proposal_binding(**{**scope, **payload, key: replacement})


@pytest.mark.parametrize("save", [False, True])
def test_standalone_display_event_is_bounded_and_source_specific(save):
    key = "standalone_task_save_receipt" if save else "standalone_task_proposal"
    source = "standalone_task_save" if save else key
    capability = "automation.task.save" if save else "automation.task.propose"
    status = "saved" if save else "awaiting_confirmation"
    stamp = "2026-12-03T12:00:00+00:00"
    value = (
        {"task_id": "task_" + "a" * 32, "task_name": "Inspect tools",
         "agent": "researcher", "persisted_at": stamp, "status": status, "replayed": False}
        if save else {"purpose": "Inspect tools", "primary_agent": "researcher",
                      "acceptance_criteria": "", "expires_at": stamp, "status": status, "persisted": False}
    )
    meta = dict(response_source=source, capability_executor=capability,
                runtime_engine="direct_capability", transcript_persistence_status="persisted",
                structured_content={"status": status, "required_capability": capability, key: value})

    def events(**overrides):
        p = AGUIEventProjection(thread_id="thread", run_id="run")
        p.begin()
        return p.project(chunk("complete", **{**meta, **overrides}))

    assert events()[0]["name"] == f"karen.{key}.v1"
    assert events()[0]["value"] == value
    for overrides in (
        {"response_source": "local_inference"}, {"capability_executor": "automation.create"},
        {"degraded_mode": True}, {"actual_model": "fabricated"},
        {"structured_content": {**meta["structured_content"], "proposal_binding": {"private": True}}},
        {"structured_content": {**meta["structured_content"], key: {**value, "cron_id": "fake"}}},
    ):
        assert not any(e.get("name") == f"karen.{key}.v1" for e in events(**overrides))
    assert events(transcript_persistence_status="unverified")[-1]["type"] == "RUN_ERROR"
