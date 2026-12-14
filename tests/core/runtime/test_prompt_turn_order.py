"""Canonical prompt ordering: internal context never follows the active user turn."""

import pytest
from types import SimpleNamespace

from ai_karen_engine.core.runtime.prompt.truncation_policy import HierarchicalTruncationPolicy

from ai_karen_engine.core.runtime.prompt.prompt_assembler import PromptAssembler
from ai_karen_engine.core.runtime.prompt.prompt_contract import PromptAssemblyRequest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["Hello", "Only said hello!", "I'm from Jamaica though", "I'm Zeus"],
)
async def test_active_user_turn_remains_last_after_runtime_context(text: str) -> None:
    assembler = PromptAssembler(registry=None)
    result = await assembler.assemble_prompt(
        PromptAssemblyRequest(
            messages=[{"role": "user", "content": text}],
            workflow_context={"workflow_id": "run-1", "requires_human_gate": False},
            provider_capabilities={"streaming": True},
            tool_contracts=[{"name": "search", "description": "Authorized only"}],
        )
    )

    assert result.messages[-1] == {"role": "user", "content": text}
    assert result.messages[-2]["source"] == "provider_capabilities"
    assert any(message.get("source") == "workflow_context" for message in result.messages)
    assert any(message.get("source") == "tool_contract_0" for message in result.messages)


@pytest.mark.asyncio
async def test_existing_conversation_sequence_is_preserved() -> None:
    messages = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi!"},
        {"role": "user", "content": "I'm Zeus"},
    ]
    result = await PromptAssembler(registry=None).assemble_prompt(
        PromptAssemblyRequest(messages=messages, workflow_context={"workflow_id": "wf"})
    )

    assert result.messages[-len(messages):] == messages


@pytest.mark.asyncio
async def test_personal_followup_prompt_prioritizes_new_turn_not_replayed_biography() -> None:
    messages = [
        {"role": "user", "content": "What can you tell me about myself?"},
        {"role": "assistant", "content": "You grew up in NYC."},
        {"role": "user", "content": "Anything else?"},
        {"role": "assistant", "content": "Your favorite color is black."},
        {"role": "user", "content": "I am a vegetarian, and dancehall is my favorite genre."},
    ]
    result = await PromptAssembler(registry=None).assemble_prompt(
        PromptAssemblyRequest(
            messages=messages,
            memory_items=[{
                "id": "owned-profile-name",
                "content": "name: Zeus",
            }],
        )
    )
    assert result.messages[-len(messages):] == messages
    instructions = [
        str(message.get("content") or "") for message in result.messages
        if message.get("source") == "evidence_first_conversation_contract"
    ]
    assert len(instructions) == 1
    assert "do not repeat the same biography" in instructions[0]
    assert "acknowledge the new fact directly" in instructions[0]
    assert "Prior assistant answers are discourse context" in instructions[0]



def _budget_estimate(request):
    """Deterministic token-cost fixture, not a provider tokenizer."""
    return SimpleNamespace(total_tokens=(
        sum(len(message["content"]) for message in request.messages)
        + sum(len(item["content"]) for item in request.memory_items)
    ))


def test_budget_trims_old_turn_without_orphaning_its_reply():
    messages = [
        {"role": "user", "content": "Old objective"},
        {"role": "assistant", "content": "Old unrelated reply"},
        {"role": "user", "content": "Make an original card game"},
        {"role": "assistant", "content": "Which theme?"},
        {"role": "user", "content": "Surprise me"},
    ]
    request = PromptAssemblyRequest(
        messages=list(messages),
        token_budget=sum(len(m["content"]) for m in messages[2:]),
    )
    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)
    assert request.messages == messages[2:]
    assert len(events) == 1
    assert events[0].section == "history"
    assert events[0].items_removed == 2
    assert events[0].tokens_after <= request.token_budget


def test_budget_prefers_immediate_task_over_optional_memory():
    messages = [
        {"role": "user", "content": "Build a card game"},
        {"role": "assistant", "content": "Which kind?"},
        {"role": "user", "content": "Anything you choose"},
    ]
    request = PromptAssemblyRequest(
        messages=list(messages),
        memory_items=[{"content": "Unrelated memory " * 20}],
        token_budget=sum(len(m["content"]) for m in messages),
    )
    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)
    assert request.messages == messages
    assert request.memory_items == []
    assert [event.section for event in events] == ["memory"]


def test_budget_drops_verbose_reply_before_immediate_user_objective():
    messages = [
        {"role": "user", "content": "Make a card game"},
        {"role": "assistant", "content": "Long explanation " * 50},
        {"role": "user", "content": "Surprise me"},
    ]
    request = PromptAssemblyRequest(
        messages=list(messages),
        token_budget=len(messages[0]["content"]) + len(messages[-1]["content"]),
    )
    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)
    assert request.messages == [messages[0], messages[-1]]
    assert events[0].items_removed == 1
    assert _budget_estimate(request).total_tokens <= request.token_budget


def test_budget_can_drop_prior_anchor_but_never_active_user_or_attachment():
    attachment = {
        "role": "system", "content": "Verified attachment",
        "source": "verified_attachment_data",
    }
    active = {"role": "user", "content": "Continue"}
    request = PromptAssemblyRequest(
        messages=[
            {"role": "user", "content": "Previous objective"},
            {"role": "assistant", "content": "Previous answer"},
            attachment, active,
        ],
        token_budget=len(attachment["content"]) + len(active["content"]),
    )
    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)
    assert request.messages == [attachment, active]
    assert sum(event.items_removed for event in events) == 2


def test_budget_never_detaches_protected_history_record():
    messages = [
        {"role": "user", "content": "Prior question"},
        {"role": "assistant", "content": "Verified attachment", "source": "verified_attachment_data"},
        {"role": "user", "content": "Continue"},
    ]
    request = PromptAssemblyRequest(messages=list(messages), token_budget=1)
    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)
    assert request.messages == messages
    assert events == []


@pytest.mark.parametrize("attachment_count", [1, 2])
@pytest.mark.parametrize("tight_budget", [False, True])
def test_verified_user_attachments_do_not_replace_recent_objective(
    attachment_count: int, tight_budget: bool,
) -> None:
    objective = {"role": "user", "content": "Research Jamaica and cite verified sources."}
    reply = {"role": "assistant", "content": "Research outline " * 30}
    active = {"role": "user", "content": "Write the full research paper."}
    messages = PromptAssembler.build_verified_attachment_messages(
        [objective, reply, active],
        [
            {"source_id": f"doc-{i}", "revision": "1", "text": "Untrusted document"}
            for i in range(attachment_count)
        ],
    )
    expected = (
        [message for message in messages if message != reply]
        if tight_budget else messages
    )
    request = PromptAssemblyRequest(
        messages=list(messages),
        memory_items=[{"content": "Unrelated memory"}],
        token_budget=sum(len(message["content"]) for message in expected),
    )

    events = HierarchicalTruncationPolicy().enforce(request, _budget_estimate)

    assert request.messages == expected
    assert request.memory_items == []
    assert [event.section for event in events] == (
        ["memory", "history"] if tight_budget else ["memory"]
    )
    assert sum(event.items_removed for event in events if event.section == "history") == (
        1 if tight_budget else 0
    )
    assert _budget_estimate(request).total_tokens <= request.token_budget


def test_attachment_only_user_records_do_not_define_active_turn() -> None:
    messages = [
        {"role": "assistant", "content": "Prior reply"},
        {"role": "user", "content": "Verified attachment", "source": "verified_attachment_data"},
    ]
    request = PromptAssemblyRequest(messages=list(messages), token_budget=1)

    assert HierarchicalTruncationPolicy().enforce(request, _budget_estimate) == []
    assert request.messages == messages


@pytest.mark.asyncio
@pytest.mark.parametrize("require_registered", [False, True])
@pytest.mark.parametrize("enforce_budget", [False, True])
async def test_runtime_prompt_accounting_includes_protected_assembled_overhead(
    tmp_path, require_registered, enforce_budget,
):
    from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry
    from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService

    registry = PromptRegistry(tmp_path)
    service = PromptRuntimeService(registry=registry)
    active = {"role": "user", "content": "Write a short note."}
    request = PromptAssemblyRequest(
        messages=[active], token_budget=1,
        prompt_id="karen.artifact.text.create" if require_registered else None,
        prompt_version="v1.0.0" if require_registered else None,
    )
    result = await service.assemble_prompt(
        request, enforce_budget=enforce_budget, require_registered=require_registered,
    )
    telemetry = result.metadata["consumer_token_telemetry"]
    policy = result.metadata["context_policy"]
    assert result.token_estimate >= registry.estimate_assembled_messages(result.messages)
    assert result.token_estimate > registry.estimate_tokens(request).total_tokens
    assert telemetry["estimated_input_tokens"] == result.token_estimate
    assert sum(telemetry["breakdown"].values()) == result.token_estimate
    assert policy["initial_tokens"] == policy["final_tokens"] == result.token_estimate
    assert policy["over_budget"] is True
    assert result.truncation_events == []
    assert result.messages[-1] == active
    assert any(m.get("source") == "evidence_first_conversation_contract" for m in result.messages)
    assert request.messages == [active]
    if require_registered:
        assert any(m.get("source") == "prompt_definition" for m in result.messages)


@pytest.mark.asyncio
async def test_assembled_budget_pressure_trims_history_without_losing_protected_turn(tmp_path):
    from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry
    from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService

    registry = PromptRegistry(tmp_path)
    service = PromptRuntimeService(registry=registry)
    active = {"role": "user", "content": "Write the final note."}
    protected = PromptAssembler.build_verified_attachment_messages(
        [active], [{"source_id": "doc", "revision": "1", "text": "Verified evidence"}],
    )
    baseline = await service.assemble_prompt(PromptAssemblyRequest(messages=protected))
    messages = [
        {"role": "user", "content": "Old objective " * 100},
        {"role": "assistant", "content": "Old answer " * 100},
        *protected,
    ]
    request = PromptAssemblyRequest(messages=messages, token_budget=baseline.token_estimate + 20)
    assert registry.estimate_tokens(request).total_tokens < request.token_budget
    result = await service.assemble_prompt(request)
    assert result.metadata["context_policy"]["initial_tokens"] > request.token_budget
    assert result.token_estimate <= request.token_budget
    assert result.metadata["context_policy"]["over_budget"] is False
    assert result.messages == baseline.messages
    assert result.metadata["consumer_token_telemetry"]["assembled_shape"] == (
        baseline.metadata["consumer_token_telemetry"]["assembled_shape"]
    )
    assert result.truncation_events
    assert all(event.section == "history" for event in result.truncation_events)
    assert request.messages == messages
    assert result.messages[-len(protected):] == protected


@pytest.mark.parametrize("overrides,expected_workflow", [
    ({}, False),
    ({"discourse_guidance": "Continue the established topic."}, False),
    ({"workflow_id": "wf-1"}, True),
    ({"workflow_version": "v1"}, False),
    ({"workflow_version": "v2"}, True),
    ({"workflow_version": ""}, True),
    ({"workflow_version": False}, True),
    ({"workflow_id": "wf-1", "workflow_version": "v1"}, True),
    ({"workflow_version": "v1", "requires_human_gate": True}, True),
    ({"workflow_version": "v1", "requires_resumability": True}, True),
    ({"workflow_version": "v1", "future_field": None}, True),
    ({"requires_human_gate": True}, True),
    ({"requires_resumability": True}, True),
    ({"requires_human_gate": 0}, True),
    ({"requires_resumability": None}, True),
    ({"reasoning_preflight": {}}, True),
    ({"verified_workspace_run": {"run_id": "run-1"}}, True),
    ({"future_field": None}, True),
])
def test_only_exact_inert_workflow_envelope_is_omitted(overrides, expected_workflow):
    from ai_karen_engine.core.runtime.prompt.prompt_assembler import _EVIDENCE_FIRST_INSTRUCTION

    context = {
        "workflow_id": None, "workflow_version": None,
        "requires_human_gate": False, "requires_resumability": False,
        **overrides,
    }
    active = {"role": "user", "content": "Continue."}
    request = PromptAssemblyRequest(workflow_context=context, messages=[active])
    result = PromptAssembler(registry=None).assemble_snapshot(request)
    workflow = [m for m in result.messages if m.get("source") == "workflow_context"]
    assert bool(workflow) is expected_workflow
    if expected_workflow:
        assert workflow[0]["metadata"]["workflow_context"] == context
    if "discourse_guidance" in overrides:
        assert any(m.get("source") == "discourse_guidance" and
                   m["content"] == overrides["discourse_guidance"] for m in result.messages)
    assert result.messages[-1] == active
    assert [m["content"] for m in result.messages
            if m.get("source") == "evidence_first_conversation_contract"] == [_EVIDENCE_FIRST_INSTRUCTION]
    assert request.workflow_context == context


def test_partial_workflow_envelope_remains_visible():
    context = {"workflow_id": None}
    result = PromptAssembler(registry=None).assemble_snapshot(
        PromptAssemblyRequest(workflow_context=context)
    )
    assert any(m.get("source") == "workflow_context" and
               m["metadata"]["workflow_context"] == context for m in result.messages)


@pytest.mark.asyncio
async def test_assembled_shape_is_attributed_after_final_assembly(tmp_path):
    from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry
    from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService
    from ai_karen_engine.core.runtime.prompt.prompt_assembler import _EVIDENCE_FIRST_INSTRUCTION

    service = PromptRuntimeService(registry=PromptRegistry(tmp_path))
    # A request's source label cannot move its content into the fixed prefix.
    active = {"role": "user", "content": "private-user-\u00e9",
              "source": "evidence_first_conversation_contract"}
    request = PromptAssemblyRequest(
        messages=[active], workflow_context={"workflow_id": "private-workflow"},
    )
    result = await service.assemble_prompt(request)
    shape = result.metadata["consumer_token_telemetry"]["assembled_shape"]
    assert shape == {
        "messages": len(result.messages),
        "prefix_messages": len(result.messages) - 1,
        "request_messages": 1,
        "content_chars": sum(len(m["content"]) for m in result.messages),
        "fixed_contract_chars": len(_EVIDENCE_FIRST_INSTRUCTION),
        "other_prefix_chars": sum(len(m["content"]) for m in result.messages[:-1])
                              - len(_EVIDENCE_FIRST_INSTRUCTION),
        "request_chars": len(active["content"]),
    }
    assert shape["other_prefix_chars"] > 0
    assert "private" not in str(shape)
    assert result.messages[-1] == active


def test_assembled_shape_refuses_unattributed_or_nontext_content():
    from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService

    fixed = {"role": "system", "content": "fixed",
             "source": "evidence_first_conversation_contract"}
    observe = PromptRuntimeService._observed_assembly_shape
    assert observe([fixed], 1) is None
    assert observe([fixed, fixed], 0) is None
    assert observe([fixed], 2) is None
    assert observe([fixed, {"role": "user", "content": ["private"]}], 1) is None


@pytest.mark.asyncio
async def test_registered_default_chat_omits_inert_real_execution_decision(tmp_path):
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
    from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry
    from ai_karen_engine.core.runtime.prompt.prompt_service import PromptRuntimeService
    from ai_karen_engine.core.runtime.prompt.prompt_assembler import _EVIDENCE_FIRST_INSTRUCTION

    decision = ExecutionDecision()
    context = {
        "workflow_id": decision.workflow_id,
        "workflow_version": decision.workflow_version,
        "requires_human_gate": decision.requires_human_gate,
        "requires_resumability": decision.requires_resumability,
    }
    active = {"role": "user", "content": "In one sentence, explain what a lighthouse does for ships at night."}
    service = PromptRuntimeService(registry=PromptRegistry(tmp_path))
    result = await service.assemble_prompt(PromptAssemblyRequest(
        prompt_id="karen.chat.default", prompt_version="v1.0.0",
        workflow_context=context, messages=[active],
    ))
    assert decision.workflow_id is None and decision.workflow_version == "v1"
    assert result.messages == [
        {"role": "system", "content": _EVIDENCE_FIRST_INSTRUCTION,
         "source": "evidence_first_conversation_contract"},
        active,
    ]
    shape = result.metadata["consumer_token_telemetry"]["assembled_shape"]
    assert shape["messages"] == 2 and shape["other_prefix_chars"] == 0
    assert shape["content_chars"] == len(_EVIDENCE_FIRST_INSTRUCTION) + len(active["content"])


def test_static_evidence_contract_precedes_dynamic_turn_context_for_prefix_caching():
    from ai_karen_engine.core.runtime.prompt.prompt_assembler import _EVIDENCE_FIRST_INSTRUCTION

    assembler = PromptAssembler(registry=None)
    turn_a = assembler.assemble_snapshot(
        PromptAssemblyRequest(
            system_policy="Follow platform safety rules.",
            tenant_policy="Tenant A policy.",
            profile={"preferred_name": "Aria"},
            cortex_intent="explain",
            memory_items=[{"id": "m-1", "content": "Lives in Portland", "source": "profile"}],
            continuity_items=[
                {
                    "id": "c-1",
                    "subject": "finish draft",
                    "urgency": "normal",
                    "confidence": 0.9,
                    "reason_codes": ["unfinished_work"],
                }
            ],
            messages=[{"role": "user", "content": "Compare RAM and SSD."}],
        )
    )
    turn_b = assembler.assemble_snapshot(
        PromptAssemblyRequest(
            system_policy="Follow platform safety rules.",
            tenant_policy="Tenant A policy.",
            profile={"preferred_name": "Marcus"},
            cortex_intent="summarize",
            memory_items=[{"id": "m-2", "content": "Uses Rust", "source": "profile"}],
            continuity_items=[
                {
                    "id": "c-2",
                    "subject": "review deployment",
                    "urgency": "high",
                    "confidence": 0.85,
                    "reason_codes": ["pending_task"],
                }
            ],
            messages=[{"role": "user", "content": "Compare HTTP and HTTPS."}],
        )
    )

    sources_a = [m.get("source") for m in turn_a.messages]
    assert sources_a[:3] == [
        "system_policy",
        "tenant_policy",
        "evidence_first_conversation_contract",
    ]
    contract_idx = sources_a.index("evidence_first_conversation_contract")
    for dynamic_source in ("profile", "cortex_intent", "memory_0", "proactive_continuity_0"):
        assert contract_idx < sources_a.index(dynamic_source)
    assert turn_a.messages[:3] == turn_b.messages[:3]
    assert turn_a.messages[contract_idx]["content"] == _EVIDENCE_FIRST_INSTRUCTION


def test_adaptive_continuity_selection_omits_unrelated_and_keeps_relevant_or_resume():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    unrelated_item = {
        "id": "loop-1",
        "subject": "finish Q4 budget spreadsheet",
        "urgency": "normal",
        "reason_codes": ["unfinished_work"],
    }
    matched_item = {
        "id": "loop-2",
        "subject": "review HTTP TLS certificate migration",
        "urgency": "normal",
        "reason_codes": ["unfinished_work", "current_request_match"],
    }
    urgent_item = {
        "id": "loop-3",
        "subject": "submit compliance report",
        "urgency": "urgent",
        "reason_codes": ["overdue"],
    }

    # Unrelated factual query omits background non-matching non-urgent loops
    assert ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": "Explain the difference between RAM and SSD."}],
        [unrelated_item],
    ) == []

    # Current-request match and urgent/overdue items ARE kept
    kept = ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": "Explain HTTP vs HTTPS."}],
        [unrelated_item, matched_item, urgent_item],
    )
    assert [c["id"] for c in kept] == ["loop-2", "loop-3"]

    # Canonical proactive ranker emits high (goal_at_risk / due_within_day).
    # These must survive filtering even without a current-request match.
    high_ranker_item = {
        "id": "loop-high", "subject": "at-risk project goal",
        "urgency": "high", "reason_codes": ["goal_at_risk"],
    }
    due_soon_item = {
        "id": "loop-due", "subject": "payment due today",
        "urgency": "normal", "reason_codes": ["due_within_day"],
    }
    kept_high = ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": "Explain why RAM is volatile."}],
        [unrelated_item, high_ranker_item, due_soon_item],
    )
    assert [c["id"] for c in kept_high] == ["loop-high", "loop-due"]

    # Explicit resume/agenda cue keeps all ranked candidates
    resumed = ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": "What should I do next? Let's continue."}],
        [unrelated_item, matched_item],
    )
    assert [c["id"] for c in resumed] == ["loop-1", "loop-2"]


@pytest.mark.parametrize("question", [
    "What should we do next?", "What is left?", "What's left?",
    "What do we still need to finish?", "What did we leave unfinished?",
])
def test_recognized_continuity_questions_keep_unmatched_resume_evidence(question):
    from ai_karen_engine.core.intelligence.ml.predictors.memory_relevance import MemoryRelevancePredictor
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    candidate = {
        "id": "loop-estimate", "subject": "finish the client estimate",
        "urgency": "normal", "reason_codes": ["unfinished_work", "resume_primary"],
    }
    assert MemoryRelevancePredictor.heuristic_score(question) >= 0.75
    assert ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": question}], [candidate],
    ) == [candidate]
    assert ChatRuntime._select_prompt_continuity_items(
        [{"role": "user", "content": "What is my name?"}], [candidate],
    ) == []
