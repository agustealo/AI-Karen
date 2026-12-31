"""Persona preferences must reflect committed persistence, never failed writes."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.persona.contracts import UserPersonaPreferences
from ai_karen_engine.services.persona.persona_service import PersonaService


@pytest.mark.asyncio
async def test_failed_persona_preference_write_preserves_committed_selection():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    previous = UserPersonaPreferences(
        user_id="user-a", tenant_id="tenant-a", revision=4, active_persona_id="expert",
    )
    service._load_user_preferences = AsyncMock(
        return_value=previous.model_dump(exclude={"custom_personas"})
    )
    service._load_custom_personas = AsyncMock(return_value=[])
    service._save_user_preferences = AsyncMock()

    @asynccontextmanager
    async def failed_session(tenant_id):
        assert tenant_id == "tenant-a"
        session = AsyncMock()
        session.execute.side_effect = RuntimeError("write rejected")
        yield session

    service._tenant_session = failed_session
    with pytest.raises(RuntimeError, match="write rejected"):
        await service.update_user_preferences(
            "user-a", "tenant-a", {"show_persona_selector": False},
        )

    observed = await service.get_user_preferences("user-a", "tenant-a")
    assert observed.model_dump() == previous.model_dump()
    service._load_user_preferences.assert_awaited()
    service._save_user_preferences.assert_not_awaited()
