"""Caller-selected general retrieval outranks plugin-management heuristics."""

from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision


def test_saved_briefing_objective_with_options_routes_to_public_search():
    # The saved-task objective phrasing must not be re-read as a plugin
    # lifecycle command when the caller already chose general retrieval.
    decision = resolve_capability_decision(
        "Update about the latest news in Jamaica", has_search_options=True,
    )
    assert decision.intent == "search.general"
    assert decision.requires_tool is True
    assert decision.requires_live_data is True


def test_plugin_management_wording_without_options_keeps_plugin_route():
    decision = resolve_capability_decision(
        "update the content-intelligence plugin",
    )
    assert decision.intent == "plugin.inspect"


def test_private_resource_update_is_never_public_search_even_with_options():
    decision = resolve_capability_decision(
        "what is the latest status update for my deployment",
        has_search_options=True,
    )
    assert decision.intent != "search.general"


def test_explicit_no_web_request_blocks_option_routing():
    decision = resolve_capability_decision(
        "latest news in Jamaica without searching the web",
        has_search_options=True,
    )
    assert decision.intent != "search.general"
