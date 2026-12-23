"""Agent resolution uses Agent Medusa as the canonical authority."""

import pytest

from ai_karen_engine.agents.authority import resolve_agent


@pytest.mark.asyncio
async def test_builtin_medusa_agent_is_resolved_canonically():
    resolved = await resolve_agent("researcher")
    assert resolved is not None
    assert resolved["authority"] == "agent_medusa"
    assert resolved["health"]["lifecycle_state"] == "active"


@pytest.mark.asyncio
async def test_unknown_agent_is_not_invented():
    assert await resolve_agent("definitely-not-an-agent") is None
    assert await resolve_agent("") is None
