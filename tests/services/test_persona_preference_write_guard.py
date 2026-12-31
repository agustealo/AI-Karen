"""Fail-closed persona preference persistence contract."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.services.persona import persona_service as module


@pytest.mark.asyncio
async def test_failed_preference_write_never_acknowledges_or_changes_selection():
    service = module.PersonaService(db_client=object(), nlp_analyzer=object())
    original = module.UserPersonaPreferences(
        user_id="alice", tenant_id="tenant-a", revision=4,
    )
    service._load_user_preferences = AsyncMock(
        return_value=original.model_dump(exclude={"custom_personas"})
    )
    service._load_custom_personas = AsyncMock(return_value=[])
    service._save_user_preferences = AsyncMock()
    session = AsyncMock()
    session.execute.side_effect = [
        SimpleNamespace(fetchone=lambda: (1,)),
        SimpleNamespace(fetchone=lambda: (1,)),
        SimpleNamespace(rowcount=0),
    ]

    @asynccontextmanager
    async def transaction(tenant_id):
        assert tenant_id == "tenant-a"
        yield session

    service._tenant_session = transaction
    with pytest.raises(RuntimeError, match="not persisted"):
        await service.update_user_preferences(
            "alice", "tenant-a", {"active_persona_id": "troy"}
        )

    assert session.execute.await_count == 3
    result = await service.get_user_preferences("alice", "tenant-a")
    assert result.model_dump() == original.model_dump()
    service._save_user_preferences.assert_not_awaited()

    with pytest.raises(ValueError, match="Unsupported"):
        await service.update_user_preferences(
            "alice", "tenant-a", {"is_admin": True}
        )
    assert session.execute.await_count == 3
