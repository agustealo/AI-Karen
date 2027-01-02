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
        "alice", "tenant-a", original.id, {"name": "Troy Design"},
        expected_definition_updated_at=original.updated_at,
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
                return SimpleNamespace(scalar_one_or_none=lambda: None)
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
            expected_revision=3, expected_definition_updated_at=original.updated_at,
        )
    assert len(seen) == 3



@pytest.mark.asyncio
async def test_definition_conflict_is_http_409_for_both_edit_routes(monkeypatch):
    from fastapi import HTTPException
    from ai_karen_engine.api_routes.users import persona as routes

    class Service:
        async def update_persona(self, **kwargs):
            assert (kwargs["user_id"], kwargs["tenant_id"]) == ("alice", "tenant-a")
            assert kwargs["expected_definition_updated_at"].microsecond == 123456
            raise ValueError("Persona definition revision conflict")

        async def save_and_activate_existing_persona(self, **kwargs):
            assert (kwargs["user_id"], kwargs["tenant_id"]) == ("alice", "tenant-a")
            assert kwargs["expected_definition_updated_at"].microsecond == 123456
            raise ValueError("Persona definition revision conflict")

    monkeypatch.setattr(routes, "get_persona_service", lambda: Service())
    principal = {"user_id": "alice", "tenant_id": "tenant-a"}
    with pytest.raises(HTTPException) as edit_error:
        await routes.update_persona(
            "troy", routes.UpdatePersonaRequest(name="Troy revised", expected_definition_updated_at="2027-01-01T11:00:00.123456"), principal,
        )
    assert edit_error.value.status_code == 409
    with pytest.raises(HTTPException) as atomic_error:
        await routes.save_and_activate_existing_persona(
            "troy", routes.SaveAndActivateExistingPersonaRequest(
                name="Troy", system_prompt="Revised instructions.", expected_revision=3,
                expected_definition_updated_at="2027-01-01T11:00:00.123456",
            ), principal,
        )
    assert atomic_error.value.status_code == 409


@pytest.mark.asyncio
async def test_fresh_server_read_cannot_refresh_stale_editor_token():
    service = PersonaService.__new__(PersonaService)
    original = Persona(name="Troy", system_prompt="Original instructions")
    current = original.model_copy(update={
        "updated_at": original.updated_at + timedelta(microseconds=1),
        "system_prompt": "Committed elsewhere",
    })
    prefs = UserPersonaPreferences(user_id="alice", tenant_id="tenant-a", revision=3,
                                   custom_personas=[current])

    async def get_preferences(user_id, tenant_id):
        return prefs

    async def forbidden(*args, **kwargs):
        raise AssertionError("A stale editor must never reach a write")

    service.get_user_preferences = get_preferences
    service._update_persona_record = forbidden
    service._tenant_session = forbidden
    with pytest.raises(ValueError, match="definition revision conflict"):
        await service.update_persona("alice", "tenant-a", original.id,
                                     {"system_prompt": "Stale draft"},
                                     expected_definition_updated_at=original.updated_at)
    with pytest.raises(ValueError, match="definition revision conflict"):
        await service.save_and_activate_existing_persona(
            "alice", "tenant-a", original.id, name="Troy", description="Stale draft",
            system_prompt="Stale editor instructions", expected_revision=3,
            expected_definition_updated_at=original.updated_at,
        )


def test_edit_requests_require_precise_definition_token():
    from pydantic import ValidationError
    from ai_karen_engine.api_routes.users import persona as routes

    for model, payload in [
        (routes.UpdatePersonaRequest, {"name": "Troy"}),
        (routes.SaveAndActivateExistingPersonaRequest, {
            "name": "Troy", "system_prompt": "Valid instructions", "expected_revision": 3,
        }),
    ]:
        with pytest.raises(ValidationError):
            model(**payload)
        for invalid in (None, 1730000000, "2027-01-01", "2027-01-01T11:00:00.1234567"):
            with pytest.raises(ValidationError):
                model(**payload, expected_definition_updated_at=invalid)
        assert model(**payload, expected_definition_updated_at="2027-01-01T11:00:00.123456").expected_definition_updated_at.microsecond == 123456


@pytest.mark.asyncio
async def test_atomic_save_receipt_keeps_its_own_committed_versions():
    service = PersonaService.__new__(PersonaService)
    original = Persona(name="Troy", system_prompt="Original instructions")
    prefs = UserPersonaPreferences(user_id="alice", tenant_id="tenant-a", revision=3,
                                   custom_personas=[original])
    new_version = service._db_timestamp(original.updated_at) + timedelta(microseconds=1)
    row = SimpleNamespace(**prefs.model_dump())
    row.active_persona_id = original.id
    row.revision = 4
    row.updated_at = new_version
    reads = 0

    async def get_preferences(user_id, tenant_id):
        nonlocal reads
        reads += 1
        assert reads == 1, "Post-commit read could adopt a different worker's version"
        return prefs

    class Session:
        async def execute(self, sql, params):
            statement = str(sql)
            if "SELECT revision" in statement:
                return SimpleNamespace(fetchone=lambda: SimpleNamespace(revision=3))
            if "SELECT 1" in statement:
                return SimpleNamespace(fetchone=lambda: None)
            if "UPDATE custom_personas SET" in statement:
                assert "RETURNING updated_at" in statement
                return SimpleNamespace(scalar_one_or_none=lambda: new_version)
            if "UPDATE user_persona_preferences SET" in statement:
                assert "RETURNING *" in statement
                return SimpleNamespace(fetchone=lambda: row)
            raise AssertionError(statement)

    @asynccontextmanager
    async def tenant_session(tenant_id):
        yield Session()

    service.get_user_preferences = get_preferences
    service._tenant_session = tenant_session
    receipt = await service.save_and_activate_existing_persona(
        "alice", "tenant-a", original.id, name="Troy", description="Edited",
        system_prompt="Valid edited instructions", expected_revision=3,
        expected_definition_updated_at=original.updated_at,
    )
    assert receipt.revision == 4
    assert receipt.active_persona_id == original.id
    assert receipt.definition_updated_at == new_version
    assert reads == 1


@pytest.mark.asyncio
async def test_opt_in_catalog_uses_one_scoped_preference_observation(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    import ai_karen_engine.api_routes.users.persona as routes
    from ai_karen_engine.core.persona.contracts import Persona, UserPersonaPreferences
    from ai_karen_engine.services.persona.persona_service import PersonaService

    service = PersonaService(db_client=object(), nlp_analyzer=object())
    record = Persona(id="owned-custom", name="Owned custom")
    disabled = Persona(id="disabled-custom", name="Disabled custom", is_active=False)
    service.get_user_preferences = AsyncMock(return_value=UserPersonaPreferences(
        user_id="u", tenant_id="t", revision=7, active_persona_id=record.id,
        custom_personas=[record, disabled],
    ))
    service.list_available_personas = AsyncMock(side_effect=AssertionError("second read"))
    monkeypatch.setattr(routes, "get_persona_service", lambda: service)
    result = await routes.get_my_preferences(
        current_user={"user_id": "u", "tenant_id": "t"}, include_personas=True,
    )
    assert result.revision == 7 and result.active_persona_id == record.id
    assert result.available_personas is not None
    ids = {persona.id for persona in result.available_personas}
    assert {"assistant", record.id} <= ids
    assert disabled.id not in ids
    selected = next(persona for persona in result.available_personas if persona.id == record.id)
    assert selected.updated_at == record.updated_at
    service.get_user_preferences.assert_awaited_once_with(user_id="u", tenant_id="t")
    service.list_available_personas.assert_not_awaited()

    plain = await routes.get_my_preferences(current_user={"user_id": "u", "tenant_id": "t"})
    assert plain.available_personas is None
    assert plain.revision == result.revision


@pytest.mark.asyncio
async def test_configuration_rejects_wrong_owner(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    import ai_karen_engine.api_routes.users.persona as routes
    from ai_karen_engine.core.persona.contracts import UserPersonaPreferences
    from ai_karen_engine.services.persona.persona_service import PersonaService

    service = PersonaService(db_client=object(), nlp_analyzer=object())
    service.get_user_preferences = AsyncMock(return_value=UserPersonaPreferences(
        user_id="another-user", tenant_id="t", revision=7,
    ))
    monkeypatch.setattr(routes, "get_persona_service", lambda: service)
    with pytest.raises(HTTPException) as error:
        await routes.get_my_preferences(
            current_user={"user_id": "u", "tenant_id": "t"}, include_personas=True,
        )
    assert error.value.status_code == 500



@pytest.mark.asyncio
async def test_configuration_requires_authenticated_tenant(monkeypatch):
    from fastapi import HTTPException
    import ai_karen_engine.api_routes.users.persona as routes

    def forbidden():
        raise AssertionError("Missing tenant must not reach persona storage")

    monkeypatch.setattr(routes, "get_persona_service", forbidden)
    with pytest.raises(HTTPException) as error:
        await routes.get_my_preferences(
            current_user={"user_id": "u"}, include_personas=True,
        )
    assert error.value.status_code == 401
