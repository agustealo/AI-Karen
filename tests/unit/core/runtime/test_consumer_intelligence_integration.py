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


class TestOutcomeOrientedCapabilityResolution:
    """KINT-CAP-02/03/04/09 permanent regression matrix."""

    @pytest.mark.parametrize(
        ("prompt", "expected_intent", "expected_capability", "expected_subtype"),
        [
            # Original 3 P0 consumer regressions
            ("I want the latest news about Kenya", "search.general", "web.search", None),
            ("Current events in detroit today", "search.general", "web.search", None),
            (
                "I want you to create a simple task to showcase your ability to create and monitor tasks autonomously",
                "runtime.inspect",
                "runtime.inspect",
                "autonomous_task_demonstration",
            ),
            # Semantic equivalents — live public information
            ("Kenya news today", "search.general", "web.search", None),
            ("What's happening in Kenya right now?", "search.general", "web.search", None),
            ("Any breaking news out of Detroit?", "search.general", "web.search", None),
            ("Give me the latest news about Kenya", "search.general", "web.search", None),
            ("Can you get me the latest news about Kenya?", "search.general", "web.search", None),
            ("What are the current events in Detroit today?", "search.general", "web.search", None),
            ("Recent developments in Kenya", "search.general", "web.search", None),
            ("Show me what's going on in Detroit today", "search.general", "web.search", None),
            # Negative, private, quoted, no-web, and educational/code cases
            ("Explain the history of Kenyan journalism", "general.chat", None, None),
            ("What's the latest with my private project?", "general.chat", None, None),
            (
                "Give me today's news without searching online",
                "general.chat",
                None,
                "no_web_freshness_disclosure",
            ),
            ('He said "I want the latest news about Kenya"', "general.chat", None, None),
            ("Write a Python example of a task manager class", "general.chat", None, None),
            ("Teach me how to create a task in Python", "general.chat", None, None),
            ("Write a Python script to search the web for Kenya news", "general.chat", None, None),
            ("Teach me how to search the web", "general.chat", None, None),
            ("What's the weather in Detroit without searching online?", "general.chat", None, None),
            ("Give me the latest news about Kenya and send email", "general.chat", None, None),
            ("I want the latest news about Kenya and send an email to Alice", "general.chat", None, None),
            ("Current events in Detroit and delete all tasks", "general.chat", None, None),
            (
                "I want you to create a simple task to monitor logs and send an email",
                "general.chat",
                None,
                None,
            ),
            # Distinct task types: personal commitment vs recurring automation vs bounded demo
            ("Create a task to review notes", "planner.create", "planner.create", None),
            ("I want you to create a task to review notes", "planner.create", "planner.create", None),
            ("Can you add a task to buy groceries?", "planner.create", "planner.create", None),
            (
                "I need a task to get the latest news on Jamaica daily",
                "automation.create",
                "automation.create",
                None,
            ),
            (
                "Can you create a simple task to demonstrate autonomous monitoring?",
                "runtime.inspect",
                "runtime.inspect",
                "autonomous_task_demonstration",
            ),
            (
                "Please create and monitor a simple task for me",
                "runtime.inspect",
                "runtime.inspect",
                "autonomous_task_demonstration",
            ),
            (
                "Give me an example of a daily task to showcase your capabilities",
                "runtime.inspect",
                "runtime.inspect",
                None,
            ),
        ],
    )
    def test_outcome_resolution_matrix(
        self,
        prompt: str,
        expected_intent: str,
        expected_capability: str | None,
        expected_subtype: str | None,
    ) -> None:
        decision = resolve_capability_decision(prompt)
        assert decision.intent == expected_intent
        assert decision.capability == expected_capability
        assert decision.subtype == expected_subtype
        if expected_intent != "general.chat":
            assert decision.allow_llm_only is False
            assert decision.requires_live_data is True

    def test_no_web_restriction_records_freshness_disclosure_evidence(self) -> None:
        decision = resolve_capability_decision(
            "Give me today's news without searching online"
        )
        assert decision.intent == "general.chat"
        assert decision.allow_llm_only is True
        assert decision.outcome_evidence is not None
        assert decision.outcome_evidence.no_web_requested is True
        assert decision.outcome_evidence.freshness_required is True
        assert decision.outcome_evidence.execution_required is False

    @pytest.mark.parametrize(
        "fabricated_reply",
        [
            "Kenya's parliament passed a bill today. [Verified URL citation needed]",
            "Breaking news in Detroit [citation needed]",
            "According to local reports [URL needed], the event starts at noon.",
            "Latest update [source placeholder] confirms the schedule.",
        ],
    )
    def test_response_validator_rejects_placeholder_citations(
        self, fabricated_reply: str,
    ) -> None:
        from types import SimpleNamespace
        from ai_karen_engine.services.response.response_validator import ResponseValidator

        result = ResponseValidator().validate(fabricated_reply, SimpleNamespace())
        assert result.valid is False
        assert result.reason == "placeholder_citation_detected"


class TestConversationalActionProposalContinuity:
    """CONT-01/02/03/04/09 multi-turn action proposal continuation & security proofs."""

    @staticmethod
    def _offered_pending(
        *,
        user_id: str = "u-owner",
        tenant_id: str = "t-owner",
        conversation_id: str = "conv-1",
        expires_at: str | None = None,
        capability: str = "automation.create",
    ) -> dict:
        from datetime import datetime, timedelta, timezone

        req = ChatExecutionRequest(
            messages=[{"role": "user", "content": "What are your capabilities?"}],
            context=ChatExecutionContext(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
                request_id="req-inspect-1",
                correlation_id="corr-inspect-1",
            ),
        )
        result = type("Result", (), {
            "payload": {
                "status": "observed",
                "required_capability": "runtime.inspect",
                "action_proposal": {
                    "status": "offered",
                    "proposal_id": "runtime-inspect-automation-req-inspect-1",
                    "capability": capability,
                    "suggested_purpose": "prepare a morning briefing of relevant news",
                    "canonical_command": "Create a daily task to prepare a morning briefing of relevant news",
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "conversation_id": conversation_id,
                    "requires_user_acceptance": True,
                    "authorization_granted": False,
                },
            }
        })()
        pending = ChatRuntime._pending_clarification_from_result(req, result)
        if pending is not None and expires_at is not None:
            pending["expires_at"] = expires_at
        return pending

    @pytest.mark.parametrize(
        "followup",
        [
            "prepare a morning briefing of relevant news",
            "Morning news briefing",
            "Yes",
            "Do it",
            "Go ahead",
            "Set that up",
            "Use the first option",
            "Every morning",
            "Every morning at 7:00 AM America/Detroit",
            "prepare a morning briefing of relevant news at 7:00 AM America/Detroit",
        ],
    )
    def test_accepting_or_refining_offered_briefing_routes_to_automation_create(
        self, followup: str,
    ) -> None:
        pending = self._offered_pending()
        assert pending is not None
        req = ChatExecutionRequest(
            messages=[
                {"role": "user", "content": "What are your capabilities?"},
                {
                    "role": "assistant",
                    "content": "Example daily task: prepare a morning briefing of relevant news.",
                    "metadata": {"pending_clarification": pending},
                },
                {"role": "user", "content": followup},
            ],
            context=ChatExecutionContext(
                tenant_id="t-owner",
                user_id="u-owner",
                conversation_id="conv-1",
                request_id="req-2",
                correlation_id="corr-2",
            ),
            metadata={},
        )
        assert ChatRuntime._resolve_typed_pending_clarification(req) is True
        effective = req.metadata["clarification_effective_query"]
        assert resolve_capability_decision(effective).intent == "automation.create"

    @pytest.mark.parametrize(
        "non_acceptance",
        [
            "cancel",
            "no thanks",
            "never mind",
            '"prepare a morning briefing of relevant news"',
            'He said "prepare a morning briefing of relevant news"',
            "Explain how morning briefings work",
            "Write a Python script to prepare a morning briefing",
            "What is 2 + 2?",
        ],
    )
    def test_cancellation_quote_educational_or_unrelated_does_not_accept_proposal(
        self, non_acceptance: str,
    ) -> None:
        pending = self._offered_pending()
        assert pending is not None
        req = ChatExecutionRequest(
            messages=[
                {"role": "user", "content": "What are your capabilities?"},
                {
                    "role": "assistant",
                    "content": "Example daily task: prepare a morning briefing of relevant news.",
                    "metadata": {"pending_clarification": pending},
                },
                {"role": "user", "content": non_acceptance},
            ],
            context=ChatExecutionContext(
                tenant_id="t-owner",
                user_id="u-owner",
                conversation_id="conv-1",
                request_id="req-2",
                correlation_id="corr-2",
            ),
            metadata={},
        )
        assert ChatRuntime._resolve_typed_pending_clarification(req) is False
        assert "clarification_effective_query" not in req.metadata

    def test_cross_user_cross_conversation_expired_and_forged_proposals_fail_closed(
        self,
    ) -> None:
        from datetime import datetime, timedelta, timezone

        # Forged capability rejected at creation time
        assert self._offered_pending(capability="shell.exec") is None

        # Expired proposal fails closed
        expired = self._offered_pending(
            expires_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        )
        req_expired = ChatExecutionRequest(
            messages=[
                {"role": "user", "content": "What are your capabilities?"},
                {"role": "assistant", "content": "Example", "metadata": {"pending_clarification": expired}},
                {"role": "user", "content": "Yes"},
            ],
            context=ChatExecutionContext(
                tenant_id="t-owner", user_id="u-owner", conversation_id="conv-1",
                request_id="r", correlation_id="c",
            ),
            metadata={},
        )
        assert ChatRuntime._resolve_typed_pending_clarification(req_expired) is False

        # Cross-user acceptance fails closed
        valid = self._offered_pending()
        req_other_user = ChatExecutionRequest(
            messages=[
                {"role": "user", "content": "What are your capabilities?"},
                {"role": "assistant", "content": "Example", "metadata": {"pending_clarification": valid}},
                {"role": "user", "content": "Yes"},
            ],
            context=ChatExecutionContext(
                tenant_id="t-owner", user_id="u-intruder", conversation_id="conv-1",
                request_id="r", correlation_id="c",
            ),
            metadata={},
        )
        assert ChatRuntime._resolve_typed_pending_clarification(req_other_user) is False

        # Cross-conversation acceptance fails closed
        req_other_conv = ChatExecutionRequest(
            messages=[
                {"role": "user", "content": "What are your capabilities?"},
                {"role": "assistant", "content": "Example", "metadata": {"pending_clarification": valid}},
                {"role": "user", "content": "Yes"},
            ],
            context=ChatExecutionContext(
                tenant_id="t-owner", user_id="u-owner", conversation_id="conv-other",
                request_id="r", correlation_id="c",
            ),
            metadata={},
        )
        assert ChatRuntime._resolve_typed_pending_clarification(req_other_conv) is False

    @pytest.mark.asyncio
    async def test_proposal_to_automation_details_handoff_12h_ampm_and_eligible_agents(
        self, monkeypatch,
    ) -> None:
        """Full CONT-01..04 4-turn journey:
        1. runtime.inspect offers action_proposal.automation.create
        2. User replies 'prepare a morning briefing of relevant news' -> automation.details preserves canonical_command + surfaces eligible_agents
        3. User replies 'Every morning at 7:00 AM America/Detroit' -> resolves 12h AM/PM to 07:00 + prompts with eligible_agents
        4. User replies 'default_native_agent' -> commits schedule once and returns grounded receipt.
        """
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from ai_karen_engine.core.runtime.direct_capability_executor import (
            DirectCapabilityExecutor,
        )
        from ai_karen_engine.services.automation import definitions
        import ai_karen_engine.agents as agents_pkg

        eligible_list = [
            SimpleNamespace(agent_id="default_native_agent"),
            SimpleNamespace(agent_id="default_langgraph_agent"),
        ]
        monkeypatch.setattr(
            agents_pkg,
            "get_agent_integration_service",
            lambda: SimpleNamespace(
                get_available_agents=AsyncMock(return_value=eligible_list),
            ),
        )
        from ai_karen_engine.auth.models import UserData

        principal = UserData(
            user_id="u-owner",
            tenant_id="t-owner",
            roles=["user"],
            permissions=["automation.create"],
        )

        class _Meter:
            async def consume_tool_call(self) -> bool:
                return True

        plan = SimpleNamespace(allowed_capabilities=["automation.create"])

        # Turn 2: User accepts offered briefing proposal
        offered = self._offered_pending()
        assert offered is not None
        ctx2 = ChatExecutionContext(
            tenant_id="t-owner", user_id="u-owner", conversation_id="conv-1",
            request_id="req-2", correlation_id="corr-2", authenticated_user=principal,
        )
        msgs2 = [
            {"role": "user", "content": "What are your capabilities?"},
            {"role": "assistant", "content": "Example daily task: prepare a morning briefing of relevant news.", "metadata": {"pending_clarification": offered}},
            {"role": "user", "content": "prepare a morning briefing of relevant news"},
        ]
        req2 = ChatExecutionRequest(messages=msgs2, context=ctx2, metadata={})
        assert ChatRuntime._resolve_typed_pending_clarification(req2) is True

        res2 = await DirectCapabilityExecutor().execute(
            request=req2,
            decision=SimpleNamespace(intent="automation.create"),
            plan=plan,
            meter=_Meter(),
        )
        assert res2.success is False
        assert res2.payload["status"] == "needs_input"
        assert res2.payload["eligible_agents"] == ["default_native_agent", "default_langgraph_agent"]
        assert "default_native_agent" in res2.text

        pending2 = ChatRuntime._pending_clarification_from_result(req2, res2)
        assert pending2 is not None
        assert pending2["slot"] == "automation.details"
        assert pending2["canonical_command"] == "Create a daily task to prepare a morning briefing of relevant news"
        assert pending2["owner_user_id"] == "u-owner"

        # Turn 3: User replies with natural 12h AM/PM time and timezone
        ctx3 = ChatExecutionContext(
            tenant_id="t-owner", user_id="u-owner", conversation_id="conv-1",
            request_id="req-3", correlation_id="corr-3", authenticated_user=principal,
        )
        msgs3 = [
            *msgs2,
            {"role": "assistant", "content": res2.text, "metadata": {"pending_clarification": pending2}},
            {"role": "user", "content": "Every morning at 7:00 AM America/Detroit"},
        ]
        req3 = ChatExecutionRequest(messages=msgs3, context=ctx3, metadata={})
        assert ChatRuntime._resolve_typed_pending_clarification(req3) is True
        assert req3.metadata["clarification_effective_query"] == (
            "Create a daily task to prepare a morning briefing of relevant news "
            "at 07:00 in America/Detroit"
        )

        res3 = await DirectCapabilityExecutor().execute(
            request=req3,
            decision=SimpleNamespace(intent="automation.create"),
            plan=plan,
            meter=_Meter(),
        )
        assert res3.success is False
        assert res3.payload["missing_fields"] == ["registered_agent"]
        assert "default_native_agent" in res3.text
        pending3 = ChatRuntime._pending_clarification_from_result(req3, res3)
        assert pending3 is not None
        assert pending3["canonical_command"] == "Create a daily task to prepare a morning briefing of relevant news"
        assert pending3["fragments"] == ["Every morning at 7:00 AM America/Detroit"]

        # Turn 4: User replies with verified agent ID -> commits once
        writer = AsyncMock(return_value={
            "task": {
                "id": "task-morning-1",
                "primaryAgent": "default_native_agent",
                "created_by": "u-owner",
                "tenant_id": "t-owner",
            },
            "cron": {
                "id": "cron-morning-1",
                "targetId": "task-morning-1",
                "schedule": "0 7 * * *",
                "timezone_id": "America/Detroit",
                "local_time": "07:00:00",
                "enabled": True,
                "nextRun": "2026-12-02T12:00:00+00:00",
                "timestamp_utc": "2026-12-02T12:00:00+00:00",
                "local_datetime": "2026-12-02T07:00:00-05:00",
                "created_by": "u-owner",
                "tenant_id": "t-owner",
            },
            "replayed": False,
        })
        monkeypatch.setattr(
            definitions,
            "get_automation_definition_service",
            lambda: SimpleNamespace(create_chat_recurring_task=writer),
        )
        ctx4 = ChatExecutionContext(
            tenant_id="t-owner", user_id="u-owner", conversation_id="conv-1",
            request_id="req-4", correlation_id="corr-4", authenticated_user=principal,
        )
        msgs4 = [
            *msgs3,
            {"role": "assistant", "content": res3.text, "metadata": {"pending_clarification": pending3}},
            {"role": "user", "content": "default_native_agent"},
        ]
        req4 = ChatExecutionRequest(messages=msgs4, context=ctx4, metadata={})
        assert ChatRuntime._resolve_typed_pending_clarification(req4) is True
        res4 = await DirectCapabilityExecutor().execute(
            request=req4,
            decision=SimpleNamespace(intent="automation.create"),
            plan=plan,
            meter=_Meter(),
        )
        assert res4.success is True
        assert res4.payload["automation_created"] is True
        writer.assert_awaited_once()
        kwargs = writer.await_args.kwargs
        assert kwargs["purpose"] == "prepare a morning briefing of relevant news"
        assert kwargs["primary_agent"] == "default_native_agent"
        assert kwargs["hour_local"] == 7
        assert kwargs["minute_local"] == 0
        assert kwargs["timezone_id"] == "America/Detroit"

    @pytest.mark.parametrize(
        "bad_time",
        [
            "0:00 AM America/Detroit",
            "13:00 PM America/Detroit",
            "7:99 AM America/Detroit",
            "Every morning at 7:00 AM",
        ],
    )
    def test_automation_clarification_rejects_invalid_12h_or_missing_timezone(
        self, bad_time: str,
    ) -> None:
        assert ChatRuntime._automation_clarification_fragment(bad_time) is None
