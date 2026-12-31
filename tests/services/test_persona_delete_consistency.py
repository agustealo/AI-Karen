"""Persona deletion consistency checks."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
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


@pytest.mark.asyncio
async def test_delete_clears_active_selection_and_advances_revision_transactionally():
    service = PersonaService.__new__(PersonaService)
    session = AsyncMock()
    session.execute.side_effect = [SimpleNamespace(), SimpleNamespace(rowcount=1), SimpleNamespace(rowcount=1)]

    @asynccontextmanager
    async def transaction(tenant_id):
        assert tenant_id == "tenant-a"
        yield session

    service._tenant_session = transaction
    assert await service._delete_persona_record("alice", "tenant-a", "troy") == 1

    calls = session.execute.await_args_list
    assert len(calls) == 3
    lock, delete, clear = [" ".join(str(call.args[0]).split()) for call in calls]
    assert "FROM user_persona_preferences" in lock and "FOR UPDATE" in lock
    assert "DELETE FROM custom_personas" in delete
    assert "UPDATE user_persona_preferences" in clear
    assert "active_persona_id = NULL" in clear
    assert "revision = revision + 1" in clear
    assert "AND active_persona_id = :persona_id" in clear
    for call in calls:
        assert call.args[1] == {"tenant_id": "tenant-a", "user_id": "alice", "persona_id": "troy"}


@pytest.mark.asyncio
async def test_missing_delete_never_advances_selection_revision():
    service = PersonaService.__new__(PersonaService)
    session = AsyncMock()
    session.execute.side_effect = [SimpleNamespace(), SimpleNamespace(rowcount=0)]

    @asynccontextmanager
    async def transaction(tenant_id):
        assert tenant_id == "tenant-a"
        yield session

    service._tenant_session = transaction
    assert await service._delete_persona_record("alice", "tenant-a", "troy") == 0
    assert session.execute.await_count == 2
