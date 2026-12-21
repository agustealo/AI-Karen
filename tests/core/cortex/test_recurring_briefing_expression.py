import unittest

from ai_karen_engine.core.cortex.routing_intents import (
    parse_recurring_briefing_request,
    resolve_capability_decision,
)


class RecurringBriefingExpressionTests(unittest.TestCase):
    def test_recurring_deliverables_select_governed_proposal(self):
        for query, purpose in (
            ("I want a daily update about the latest news in Jamaica", "Update about the latest news in Jamaica"),
            ("Send me a briefing on markets every morning", "Briefing about markets"),
            ("Send me a briefing on the weather in Kingston every morning", "Briefing about the weather in Kingston"),
            ("I'd like a digest of science daily", "Digest about science"),
            ("Give me a daily summary of my appointments", "Summary about my appointments"),
        ):
            with self.subTest(query=query):
                self.assertEqual(parse_recurring_briefing_request(query).purpose, purpose)
                decision = resolve_capability_decision(query)
                self.assertEqual(decision.capability, "automation.create")
                self.assertTrue(decision.outcome_evidence.mutation_requested)
                self.assertFalse(decision.allow_llm_only)

    def test_non_requests_do_not_select_recurring_action(self):
        for query in (
            "Give me an update about Jamaica",
            "I don't want a daily update about Jamaica",
            "Explain how to send me a daily briefing about Jamaica",
            '"I want a daily update about Jamaica"',
            "I want a daily update about Jamaica and delete my tasks",
            "I want a daily update about Jamaica; send it to someone else",
        ):
            with self.subTest(query=query):
                self.assertIsNone(parse_recurring_briefing_request(query))
                self.assertNotEqual(resolve_capability_decision(query).capability, "automation.create")

    def test_immediate_search_remains_distinct(self):
        self.assertEqual(resolve_capability_decision("What is the latest news in Jamaica?").intent, "search.general")
