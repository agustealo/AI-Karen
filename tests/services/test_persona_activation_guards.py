"""Persona activation and first-write failure regression tests."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from ai_karen_engine.services.persona import persona_service as module


@pytest.mark.asyncio
async def test_initial_preferences_failure_does_not_confirm():
    service = module.PersonaService.__new__(module.PersonaService)
    service._load_user_preferences = AsyncMock(return_value=None)
    service._save_user_preferences = AsyncMock(return_value=False)
    service._load_custom_personas = AsyncMock()
    with pytest.raises(RuntimeError, match="not persisted"):
        await service.get_user_preferences("alice", "tenant-a")
    service._load_user_preferences.assert_awaited_once_with("alice", "tenant-a")
    service._save_user_preferences.assert_awaited_once()
    service._load_custom_personas.assert_not_awaited()


@pytest.mark.asyncio
async def test_cannot_activate_inactive_persona():
    service = module.PersonaService.__new__(module.PersonaService)
    service.get_user_preferences = AsyncMock(return_value=module.UserPersonaPreferences(
        user_id="alice", tenant_id="tenant-a",
    ))

    db = AsyncMock()
    # Lock the preference row, then deny the custom persona's active/owner
    # predicate in the actual transaction path.
    db.execute.side_effect = [
        SimpleNamespace(fetchone=lambda: (1,)),
        SimpleNamespace(fetchone=lambda: None),
    ]

    @asynccontextmanager
    async def session(tenant):
        assert tenant == "tenant-a"
        yield db

    service._tenant_session = session
    with pytest.raises(ValueError, match="unavailable"):
        await service.switch_persona("alice", "tenant-a", "troy")
    assert db.execute.await_count == 2
    statement, values = db.execute.await_args.args
    assert "is_active = TRUE" in str(statement)
    assert values["persona_id"] == "troy"
    assert values["user_id"] == "alice"
    assert values["tenant_id"] == "tenant-a"
