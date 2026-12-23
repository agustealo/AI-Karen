"""Canonical agent resolution for task/job authoring.

Agent Medusa is the canonical registry. The legacy AgentIntegrationService is
only consulted as a compatibility fallback for agents that exist only there;
it does not become a second authority and never overrides Medusa.
"""

from __future__ import annotations

from typing import Any, Optional


async def resolve_agent(agent_id: str) -> Optional[dict[str, Any]]:
    """Return canonical agent evidence, or compatibility evidence, or None."""
    identifier = str(agent_id or "").strip()
    if not identifier:
        return None
    from ai_karen_engine.agent_medusa.registry import get_medusa_registry

    registry = get_medusa_registry()
    await registry.initialize()
    health = await registry.get_agent_health(identifier)
    if health.get("exists") is True and health.get("healthy") is True:
        return {
            "agent_id": identifier,
            "authority": "agent_medusa",
            "health": health,
        }

    from ai_karen_engine.agents import get_agent_integration_service

    try:
        info = await get_agent_integration_service().get_agent_info(identifier)
    except Exception:
        info = None
    if info is not None:
        return {
            "agent_id": identifier,
            "authority": "legacy_compatibility",
            "info": info,
        }
    return None


__all__ = ["resolve_agent"]
