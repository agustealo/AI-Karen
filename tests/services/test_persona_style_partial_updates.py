"""Style preference writes must not overwrite a concurrent persona selection."""
import pytest
from ai_karen_engine.core.persona.contracts import UserPersonaPreferences
from pydantic import ValidationError
from ai_karen_engine.services.persona.persona_service import PersonaService


@pytest.mark.asyncio
async def test_style_update_only_changes_requested_column():
    class Result:
        rowcount = 1

    class Session:
        async def execute(self, statement, values):
            sql = str(statement)
            assert "default_language = :default_language" in sql
            assert "active_persona_id =" not in sql
            assert "default_tone =" not in sql
            assert values["default_language"] == "french"
            return Result()

    class Context:
        async def __aenter__(self):
            return Session()
        async def __aexit__(self, *args):
            return False

    service = PersonaService.__new__(PersonaService)

    reads = 0

    async def preferences(*args):
        nonlocal reads
        reads += 1
        if reads == 1:
            return UserPersonaPreferences(user_id="user-a", tenant_id="tenant-a")
        return UserPersonaPreferences(
            user_id="user-a", tenant_id="tenant-a", default_language="french", revision=1
        )

    service.get_user_preferences = preferences
    service._tenant_session = lambda tenant_id: Context()
    result = await service.update_user_preferences(
        "user-a", "tenant-a", {"default_language": "french"}
    )
    assert result.user_id == "user-a"
    assert result.default_language == "french"
    assert result.revision == 1

@pytest.mark.asyncio
async def test_invalid_language_rejected_before_sql_write():
    service = PersonaService.__new__(PersonaService)
    async def preferences(*args):
        return UserPersonaPreferences(user_id="user-a", tenant_id="tenant-a")
    service.get_user_preferences = preferences
    with pytest.raises(ValidationError):
        await service.update_user_preferences(
            "user-a", "tenant-a", {"default_language": "fr_FR"}
        )
