"""Persona deletion consistency checks."""
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.services.persona.persona_service import PersonaService


@pytest.mark.asyncio
async def test_delete_uses_only_transactional_owner():
    service = PersonaService.__new__(PersonaService)
    service._delete_persona_record = AsyncMock(return_value=1)
    service._save_user_preferences = AsyncMock(side_effect=AssertionError(
        "Preference writes must remain in deletion transaction"
    ))

    assert await service.delete_persona("alice", "tenant-a", "troy")
    service._delete_persona_record.assert_awaited_once_with("alice", "tenant-a", "troy")
    service._save_user_preferences.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_delete_reports_no_mutation():
    service = PersonaService.__new__(PersonaService)
    service._delete_persona_record = AsyncMock(return_value=0)
    service._save_user_preferences = AsyncMock(side_effect=AssertionError(
        "Missing deletion must not mutate preferences"
    ))

    assert not await service.delete_persona("alice", "tenant-a", "troy")
    service._delete_persona_record.assert_awaited_once_with("alice", "tenant-a", "troy")
    service._save_user_preferences.assert_not_awaited()
