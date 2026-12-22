import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai_karen_engine.core.cortex.executive import CortexExecutionDecider
from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.core.intelligence.contracts import IntelligenceAnalysisResult


class BriefingHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_cortex_carries_the_briefing_to_execution(self):
        class Intelligence:
            async def analyze(self, *args, **kwargs):
                return IntelligenceAnalysisResult()

        decider = CortexExecutionDecider(force_graph=False)
        decider._intelligence = Intelligence()
        request = SimpleNamespace(
            messages=[{"role": "user", "content": "I want a daily update about the latest news in Jamaica"}],
            metadata={},
            attachment_references=[],
            search_retrieval_options=None,
            research_continuation_question=None,
            context=SimpleNamespace(user_id="user", tenant_id="tenant", session_id="session"),
        )
        with patch(
            "ai_karen_engine.core.cortex.executive.resolve_capability_decision",
            wraps=resolve_capability_decision,
        ) as resolve:
            decision = await decider.decide(request)
        self.assertEqual(resolve.call_count, 1)
        self.assertEqual(decision.intent, "automation.create")
        self.assertEqual(decision.recurring_briefing.purpose, "Update about the latest news in Jamaica")
        self.assertEqual(decision.recurring_briefing.frequency, "daily")
        self.assertFalse(decision.is_graph_required)

    async def test_briefing_survives_intelligence_failure(self):
        class UnavailableIntelligence:
            async def analyze(self, *args, **kwargs):
                raise RuntimeError("unavailable")

        decider = CortexExecutionDecider(force_graph=False)
        decider._intelligence = UnavailableIntelligence()
        request = SimpleNamespace(
            messages=[{"role": "user", "content": "Send me a briefing on weather in Kingston every morning"}],
            metadata={},
            attachment_references=[],
            search_retrieval_options=None,
            research_continuation_question=None,
            context=SimpleNamespace(user_id="user", tenant_id="tenant", session_id="session"),
        )
        with patch(
            "ai_karen_engine.core.cortex.executive.resolve_capability_decision",
            wraps=resolve_capability_decision,
        ) as resolve:
            decision = await decider.decide(request)
        self.assertEqual(resolve.call_count, 1)
        self.assertEqual(decision.intent, "automation.create")
        self.assertEqual(decision.recurring_briefing.purpose, "Briefing about weather in Kingston")
