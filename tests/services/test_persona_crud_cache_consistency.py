"""Persona definition writes must not duplicate preference persistence."""

from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.persona.contracts import Persona, UserPersonaPreferences
from ai_karen_engine.services.persona.persona_service import PersonaService


@pytest.mark.asyncio
async def test_create_persona_without_writing_preferences() -> None:
    service = PersonaService.__new__(PersonaService)
    preferences = UserPersonaPreferences(user_id="alice", tenant_id="tenant-a")
    writes = []

    async def get_preferences(user_id, tenant_id):
        return preferences

    async def insert(user_id, tenant_id, persona):
        writes.append(("insert", persona.name))

    async def forbidden_preferences_write(*args):
        raise AssertionError("Persona definition must not rewrite user preferences")

    service.get_user_preferences = get_preferences
    service._insert_persona = insert
    service._save_user_preferences = forbidden_preferences_write

    created = await service.create_persona(
        "alice", "tenant-a", {"name": "Troy", "system_prompt": "Design collaborator"}
    )

    assert created.name == "Troy"
    assert writes == [("insert", "Troy")]
    assert preferences.custom_personas == []


@pytest.mark.asyncio
async def test_update_persona_without_rewriting_preferences() -> None:
    service = PersonaService.__new__(PersonaService)
    original = Persona(name="Troy", system_prompt="Design collaborator")
    preferences = UserPersonaPreferences(
        user_id="alice", tenant_id="tenant-a", custom_personas=[original]
    )
    writes = []

    async def get_preferences(user_id, tenant_id):
        return preferences

    committed_version = original.updated_at + timedelta(microseconds=1)

    async def update(user_id, tenant_id, persona, *, expected_updated_at):
        assert expected_updated_at == original.updated_at
        writes.append(("update", persona.name))
        return committed_version

    async def forbidden_preferences_write(*args):
        raise AssertionError("Persona definition must not rewrite user preferences")

    service.get_user_preferences = get_preferences
    service._update_persona_record = update
    service._save_user_preferences = forbidden_preferences_write

    result = await service.update_persona(
        "alice", "tenant-a", original.id, {"name": "Troy Design"}
    )

    assert result.name == "Troy Design"
    assert result.updated_at == committed_version
    assert writes == [("update", "Troy Design")]
    assert preferences.custom_personas[0].name == "Troy"


@pytest.mark.asyncio
async def test_definition_write_requires_scoped_version_and_committed_readback():
    service = PersonaService.__new__(PersonaService)
    original = Persona(name="Troy", system_prompt="Design collaborator")
    old_version = service._db_timestamp(original.updated_at)
    committed = old_version + timedelta(microseconds=1)
    results = [committed, None]
    seen = []

    class Session:
        async def execute(self, sql, params):
            seen.append((str(sql), params))
            return SimpleNamespace(scalar_one_or_none=lambda: results.pop(0))

    @asynccontextmanager
    async def tenant_session(tenant_id):
        assert tenant_id == "tenant-a"
        yield Session()

    service._tenant_session = tenant_session
    assert await service._update_persona_record(
        "alice", "tenant-a", original, expected_updated_at=original.updated_at,
    ) == committed
    with pytest.raises(ValueError, match="definition revision conflict"):
        await service._update_persona_record(
            "alice", "tenant-a", original, expected_updated_at=original.updated_at,
        )
    for sql, params in seen:
        assert "AND updated_at = :expected_updated_at" in sql
        assert "RETURNING updated_at" in sql
        assert "GREATEST(updated_at + INTERVAL '1 microsecond'" in sql
        assert "tenant_id = :tenant_id AND user_id = :user_id" in sql
        assert params["expected_updated_at"] == old_version
        assert (params["tenant_id"], params["user_id"], params["id"]) == (
            "tenant-a", "alice", original.id,
        )


@pytest.mark.asyncio
async def test_atomic_save_definition_conflict_does_not_mutate_selection():
    service = PersonaService.__new__(PersonaService)
    original = Persona(name="Troy", system_prompt="Design collaborator")
    prefs = UserPersonaPreferences(
        user_id="alice", tenant_id="tenant-a", custom_personas=[original], revision=3,
    )
    seen = []

    async def get_preferences(user_id, tenant_id):
        assert (user_id, tenant_id) == ("alice", "tenant-a")
        return prefs

    class Session:
        async def execute(self, sql, params):
            statement = str(sql)
            seen.append(statement)
            if "SELECT revision" in statement:
                return SimpleNamespace(fetchone=lambda: SimpleNamespace(revision=3))
            if "SELECT 1" in statement:
                return SimpleNamespace(fetchone=lambda: None)
            if "UPDATE custom_personas SET" in statement:
                assert "AND updated_at = :expected_updated_at" in statement
                assert "GREATEST(updated_at + INTERVAL '1 microsecond'" in statement
                assert params["expected_updated_at"] == service._db_timestamp(original.updated_at)
                return SimpleNamespace(rowcount=0)
            raise AssertionError("Selection must not mutate after a definition conflict")

    @asynccontextmanager
    async def tenant_session(tenant_id):
        assert tenant_id == "tenant-a"
        yield Session()

    service.get_user_preferences = get_preferences
    service._tenant_session = tenant_session
    with pytest.raises(ValueError, match="definition revision conflict"):
        await service.save_and_activate_existing_persona(
            "alice", "tenant-a", original.id, name="Troy",
            description="Edited", system_prompt="Updated guidance for Troy.",
            expected_revision=3,
        )
    assert len(seen) == 3



@pytest.mark.asyncio
async def test_definition_conflict_is_http_409_for_both_edit_routes(monkeypatch):
    from fastapi import HTTPException
    from ai_karen_engine.api_routes.users import persona as routes

    class Service:
        async def update_persona(self, **kwargs):
            assert (kwargs["user_id"], kwargs["tenant_id"]) == ("alice", "tenant-a")
            raise ValueError("Persona definition revision conflict")

        async def save_and_activate_existing_persona(self, **kwargs):
            assert (kwargs["user_id"], kwargs["tenant_id"]) == ("alice", "tenant-a")
            raise ValueError("Persona definition revision conflict")

    monkeypatch.setattr(routes, "get_persona_service", lambda: Service())
    principal = {"user_id": "alice", "tenant_id": "tenant-a"}
    with pytest.raises(HTTPException) as edit_error:
        await routes.update_persona(
            "troy", routes.UpdatePersonaRequest(name="Troy revised"), principal,
        )
    assert edit_error.value.status_code == 409
    with pytest.raises(HTTPException) as atomic_error:
        await routes.save_and_activate_existing_persona(
            "troy", routes.SaveAndActivateExistingPersonaRequest(
                name="Troy", system_prompt="Revised instructions.", expected_revision=3,
            ), principal,
        )
    assert atomic_error.value.status_code == 409
