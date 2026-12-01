"""Regression tests for KCON-INTELLIGENCE-01 consumer intelligence fixes."""
from __future__ import annotations

import pytest

from ai_karen_engine.core.context.contracts import ContextRequirement
from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.core.intelligence.profile_attribute import (
    is_profile_summary_expansion_followup,
    is_profile_summary_request,
)
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
)
from ai_karen_engine.core.runtime.evidence_resolver import RuntimeEvidenceResolver
from ai_karen_engine.core.runtime.presentation_contract import validate_presentation


class TestStopwatchCapabilityRouting:
    @pytest.mark.parametrize(
        "query",
        [
            "Use our stopwatch feature inside our time query plugin. Make it available inside chat or pinned to the side.",
            "Start a stopwatch",
            "Open the stopwatch",
            "Pause the stopwatch",
            "Resume stopwatch",
            "Reset stopwatch",
            "Stopwatch status",
            "Start a stop clock",
        ],
    )
    def test_stopwatch_routes_to_time_query_plugin(self, query: str) -> None:
        decision = resolve_capability_decision(query)
        assert decision is not None
        assert decision.intent == "time.stopwatch"
        assert decision.capability == "time_query"
        assert decision.preferred_plugin == "time-query"
        assert decision.requires_tool is True

    def test_duration_qualified_stop_clock_routes_to_timer_manage(self) -> None:
        decision = resolve_capability_decision("Start a 10 sec stop clock")
        assert decision is not None
        assert decision.intent == "timer.manage"
        assert decision.capability == "timer.schedule"

    @pytest.mark.parametrize(
        "query",
        [
            "What is a stopwatch?",
            "How does a mechanical stopwatch work?",
            "Tell me the history of the stopwatch",
        ],
    )
    def test_conceptual_stopwatch_questions_stay_conversational(self, query: str) -> None:
        decision = resolve_capability_decision(query)
        assert decision is None or decision.intent != "time.stopwatch"


class TestPremiseAssessmentEligibility:
    def _decision(self, **overrides) -> ExecutionDecision:
        base = dict(
            topology=ExecutionTopology.REASONING,
            intent="information_seeking",
            reasoning_modes=["verification"],
            graph_required=False,
            tool_requirements=[],
            plugin_candidates=[],
            memory_recall_required=False,
        )
        base.update(overrides)
        return ExecutionDecision(**base)

    def test_pure_premise_verification_remains_assessed(self) -> None:
        assert ChatRuntime._requires_candidate_assessment(self._decision()) is True

    def test_mixed_modes_or_memory_or_plugins_do_not_trigger_premise_refusal(self) -> None:
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(reasoning_modes=["verification", "metacognition"])
        ) is False
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(memory_recall_required=True)
        ) is False
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(plugin_candidates=["time-query"])
        ) is False
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(tool_requirements=["time_tool"])
        ) is False
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(graph_required=True)
        ) is False
        assert ChatRuntime._requires_candidate_assessment(
            self._decision(intent="search.general")
        ) is False


class TestStopwatchPresentationContract:
    def test_valid_stopwatch_envelope_is_accepted(self) -> None:
        envelope = {
            "schema_version": 1,
            "presentation_id": "stopwatch-req-1",
            "component_type": "time.stopwatch",
            "data": {
                "id": "default",
                "name": "Stopwatch",
                "running": False,
                "paused": False,
                "elapsed_ms": 0,
                "last_updated_at": None,
                "pin_requested": True,
            },
            "evidence_ref": "req-1:time-query",
            "correlation_id": "corr-1",
        }
        validated = validate_presentation(envelope)
        assert validated is not None
        assert validated["component_type"] == "time.stopwatch"
        assert validated["data"]["pin_requested"] is True

    def test_stopwatch_envelope_rejects_invalid_fields(self) -> None:
        bad = {
            "schema_version": 1,
            "presentation_id": "stopwatch-req-1",
            "component_type": "time.stopwatch",
            "data": {
                "running": False,
                "paused": False,
                "elapsed_ms": -5,
            },
            "evidence_ref": "req-1:time-query",
        }
        assert validate_presentation(bad) is None


class TestConversationalReferentAnchor:
    def test_anchors_story_personalization_followup(self) -> None:
        messages = [
            {"role": "user", "content": "Start a stopwatch"},
            {"role": "assistant", "content": "Stopwatch is ready."},
            {"role": "user", "content": "Tell me a story."},
            {"role": "assistant", "content": "Once upon a time in a quiet valley..."},
            {"role": "user", "content": "Something closer to what I'd like."},
        ]
        anchor = ChatRuntime._detect_immediate_followup_anchor(messages)
        assert anchor is not None
        assert "Tell me a story." in anchor
        assert "do not jump back" in anchor

    def test_does_not_anchor_unrelated_new_question(self) -> None:
        messages = [
            {"role": "user", "content": "Tell me a story."},
            {"role": "assistant", "content": "Once upon a time..."},
            {"role": "user", "content": "What is the capital of Jamaica?"},
        ]
        assert ChatRuntime._detect_immediate_followup_anchor(messages) is None


class TestPersonalContextArticulation:
    def test_expansion_followup_recognized_after_who_am_i(self) -> None:
        messages = [
            {"role": "user", "content": "Who am I?"},
            {"role": "assistant", "content": "Your name is Alex and you live in Toronto."},
            {"role": "user", "content": "These are facts. Tell me more about myself."},
        ]
        assert is_profile_summary_expansion_followup(
            "These are facts. Tell me more about myself.", messages
        ) is True
        assert is_profile_summary_expansion_followup(
            "What else do you know about me?", messages
        ) is True

    def test_first_turn_tell_me_more_about_myself_remains_summary(self) -> None:
        messages = [
            {"role": "user", "content": "Tell me more about myself."},
        ]
        assert is_profile_summary_expansion_followup(
            "Tell me more about myself.", messages
        ) is False
        assert is_profile_summary_request("Tell me more about myself.") is True

    def test_evidence_resolver_uses_broader_query_for_expansion_followup(self) -> None:
        messages = [
            {"role": "user", "content": "Who am I?"},
            {"role": "assistant", "content": "Your name is Alex."},
            {"role": "user", "content": "These are facts. Tell me more about myself."},
        ]
        req = ChatExecutionRequest(
            messages=messages,
            context=ChatExecutionContext(
                tenant_id="t1",
                user_id="u1",
                request_id="r1",
                correlation_id="c1",
            ),
        )
        query = RuntimeEvidenceResolver._memory_retrieval_query(
            req, ContextRequirement(source="memory", capability="memory.recall")
        )
        assert query == "what else do you know about me"
