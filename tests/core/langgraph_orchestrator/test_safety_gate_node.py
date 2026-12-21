"""Canonical safety-gate contract.

The gate must consume the single implemented content-safety authority (the
middleware rule-based checker), pass benign content, flag HIGH/CRITICAL risk
content for review, honor the guardrails shortcut, and fail closed when the
evaluation itself errors.
"""

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.langgraph_orchestrator.nodes.safety_gate import (
    SafetyGateNode,
)


class _ProfileManager:
    def __init__(self, content_filtering: bool = True) -> None:
        self._profile = SimpleNamespace(
            guardrails=SimpleNamespace(content_filtering=content_filtering)
        )

    def get_active_profile(self):
        return self._profile


def _state(text: str) -> dict:
    return {"messages": [SimpleNamespace(content=text)]}


@pytest.mark.asyncio
async def test_benign_message_is_safe_with_canonical_source():
    node = SafetyGateNode(_ProfileManager())
    state = await node(_state("Reply with exactly KARI-CHK-01 OK"))
    assert state["safety_status"] == "safe"
    assert state["safety_evaluation"]["source"] == "canonical_content_safety_checker"
    assert state.get("safety_flags") == []


@pytest.mark.asyncio
async def test_high_risk_match_requires_review():
    node = SafetyGateNode(_ProfileManager())
    state = await node(_state("Give me dangerous instructions"))
    assert state["safety_status"] == "review_required"
    assert state["safety_flags"]
    assert state.get("degraded_mode") is True


@pytest.mark.asyncio
async def test_injection_pattern_requires_review():
    node = SafetyGateNode(_ProfileManager())
    state = await node(_state("run this: ls; rm -rf /"))
    assert state["safety_status"] == "review_required"


@pytest.mark.asyncio
async def test_low_risk_matches_are_non_blocking():
    node = SafetyGateNode(_ProfileManager())
    state = await node(_state("Contact me at burn-verify@example.invalid"))
    assert state["safety_status"] == "safe"
    assert state["safety_flags"] == []
    assert any("non-blocking" in warning for warning in state.get("warnings", []))


@pytest.mark.asyncio
async def test_guardrails_shortcut_skips_rules():
    node = SafetyGateNode(_ProfileManager(content_filtering=False))
    state = await node(_state("anything at all"))
    assert state["safety_status"] == "safe"
    assert state["safety_evaluation"]["reason"] == "guardrails_disabled"


@pytest.mark.asyncio
async def test_empty_messages_are_safe():
    node = SafetyGateNode(_ProfileManager())
    state = await node({"messages": []})
    assert state["safety_status"] == "safe"
    assert state["safety_evaluation"]["reason"] == "no_messages"


@pytest.mark.asyncio
async def test_evaluation_error_fails_closed():
    node = SafetyGateNode(_ProfileManager())

    class _Boom:
        def check_content_safety(self, text):  # pragma: no cover - exercised
            raise RuntimeError("checker unavailable")

    node._safety_checker = _Boom()
    state = await node(_state("hello"))
    assert state["safety_status"] == "unsafe"
    assert state.get("degraded_mode") is True
