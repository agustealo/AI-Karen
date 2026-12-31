"""Regression tests for canonical persona preference persistence failures."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.persona.contracts import Persona, UserPersonaPreferences
from ai_karen_engine.services.persona.persona_service import PersonaService


@pytest.mark.asyncio
async def test_missing_preference_storage_is_a_failure():
    service = object.__new__(PersonaService)
    service.db_client = None
    preferences = UserPersonaPreferences(user_id="owner", tenant_id="tenant")

    with pytest.raises(RuntimeError, match="persona_preferences_storage_unavailable"):
        await service._save_user_preferences("owner", "tenant", preferences)



@pytest.mark.asyncio
async def test_persistence_failure_is_visible():
    """KCON-770/08: failed persona write cannot create a saved-state receipt."""
    service = object.__new__(PersonaService)
    service.db_client = object()
    user_id = "11111111-1111-1111-1111-111111111111"
    tenant_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    preferences = UserPersonaPreferences(user_id=user_id, tenant_id=tenant_id)
    service.get_user_preferences = AsyncMock(return_value=preferences)

    @asynccontextmanager
    async def failed_session(scoped_tenant):
        assert scoped_tenant == tenant_id
        session = AsyncMock()
        session.execute.side_effect = OSError("canonical preferences database offline")
        yield session

    service._tenant_session = failed_session
    with pytest.raises(OSError, match="canonical preferences database offline"):
        await service.update_user_preferences(
            user_id, tenant_id, {"show_persona_selector": False},
        )

    # No optimistic revision or alternate tenant/user recovery receipt.
    assert preferences.revision == 0
    assert preferences.show_persona_selector is True
    service.get_user_preferences.assert_awaited_once_with(user_id, tenant_id)


@pytest.mark.asyncio
async def test_preference_write_exception_is_not_reported_as_success():
    service = object.__new__(PersonaService)
    service.db_client = object()
    preferences = UserPersonaPreferences(user_id="owner", tenant_id="tenant")

    @asynccontextmanager
    async def failed_session(tenant_id):
        session = AsyncMock()
        session.execute.side_effect = OSError("database disconnected")
        yield session

    service._tenant_session = failed_session

    with pytest.raises(RuntimeError, match="persona_preferences_write_failed"):
        await service._save_user_preferences("owner", "tenant", preferences)


@pytest.mark.asyncio
async def test_initialization_reads_concurrent_winners_committed_revision():
    service = object.__new__(PersonaService)
    committed = UserPersonaPreferences(
        user_id="owner", tenant_id="tenant", active_persona_id="expert",
        revision=3, default_language="french", show_style_controls=False,
    )
    # A stale miss followed by the actual committed row. An insert that loses
    # the uniqueness race must not return the local revision-zero defaults.
    service._load_user_preferences = AsyncMock(
        side_effect=[None, committed.model_dump(exclude={"custom_personas"})]
    )
    service._save_user_preferences = AsyncMock(return_value=True)
    service._load_custom_personas = AsyncMock(return_value=[])

    result = await service.get_user_preferences("owner", "tenant")

    assert result.model_dump() == committed.model_dump()
    assert service._load_user_preferences.await_count == 2
    service._save_user_preferences.assert_awaited_once()
    assert result.revision == 3


@pytest.mark.asyncio
async def test_initialization_without_durable_readback_does_not_report_success():
    service = object.__new__(PersonaService)
    service._load_user_preferences = AsyncMock(return_value=None)
    service._save_user_preferences = AsyncMock(return_value=True)
    service._load_custom_personas = AsyncMock()

    with pytest.raises(RuntimeError, match="not persisted"):
        await service.get_user_preferences("owner", "tenant")

    assert service._load_user_preferences.await_count == 2
    service._load_custom_personas.assert_not_awaited()


@pytest.mark.asyncio
async def test_initialization_never_upserts_existing_preferences():
    service = object.__new__(PersonaService)
    service.db_client = object()
    session = AsyncMock()

    @asynccontextmanager
    async def scoped_session(tenant_id):
        assert tenant_id == "tenant"
        yield session

    service._tenant_session = scoped_session
    defaults = UserPersonaPreferences(user_id="owner", tenant_id="tenant")
    assert await service._save_user_preferences("owner", "tenant", defaults)
    session.execute.assert_awaited_once()
    statement, payload = session.execute.await_args.args
    sql = " ".join(str(statement).split())
    assert "ON CONFLICT (tenant_id, user_id) DO NOTHING" in sql
    assert "DO UPDATE" not in sql
    assert payload["user_id"] == "owner"
    assert payload["tenant_id"] == "tenant"


@pytest.mark.asyncio
async def test_warm_worker_reads_new_revision_and_does_not_reuse_mutable_result():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    first = UserPersonaPreferences(user_id="owner", tenant_id="tenant", revision=2)
    committed = UserPersonaPreferences(
        user_id="owner", tenant_id="tenant", revision=3,
        active_persona_id="expert", default_language="french",
    )
    service._load_user_preferences = AsyncMock(side_effect=[
        first.model_dump(exclude={"custom_personas"}),
        committed.model_dump(exclude={"custom_personas"}),
        committed.model_dump(exclude={"custom_personas"}),
    ])
    service._load_custom_personas = AsyncMock(return_value=[])
    service._save_user_preferences = AsyncMock()

    observed = await service.get_user_preferences("owner", "tenant")
    assert observed.revision == 2
    updated = await service.get_user_preferences("owner", "tenant")
    assert updated.model_dump() == committed.model_dump()
    updated.active_persona_id = "creative"
    updated.revision = 99
    again = await service.get_user_preferences("owner", "tenant")
    assert again.model_dump() == committed.model_dump()
    assert again is not updated
    assert service._load_user_preferences.await_count == 3
    service._save_user_preferences.assert_not_awaited()


@pytest.mark.asyncio
async def test_warm_worker_reloads_custom_definitions_without_preference_revision_change():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    prefs = UserPersonaPreferences(user_id="owner", tenant_id="tenant", revision=2)
    original = Persona(name="Original", id="private-role")
    edited = Persona(name="Edited", id=original.id)
    service._load_user_preferences = AsyncMock(
        return_value=prefs.model_dump(exclude={"custom_personas"})
    )
    service._load_custom_personas = AsyncMock(side_effect=[[original], [edited], []])
    service._save_user_preferences = AsyncMock()

    assert (await service.get_persona(original.id, "owner", "tenant")).name == "Original"
    assert (await service.get_persona(original.id, "owner", "tenant")).name == "Edited"
    assert await service.get_persona(original.id, "owner", "tenant") is None
    assert service._load_custom_personas.await_count == 3
    service._save_user_preferences.assert_not_awaited()


@pytest.mark.asyncio
async def test_warm_worker_propagates_storage_failure_instead_of_returning_old_preferences():
    service = PersonaService(db_client=object(), nlp_analyzer=object())
    prefs = UserPersonaPreferences(user_id="owner", tenant_id="tenant", revision=2)
    service._load_user_preferences = AsyncMock(side_effect=[
        prefs.model_dump(exclude={"custom_personas"}),
        RuntimeError("Persona preferences could not be loaded"),
    ])
    service._load_custom_personas = AsyncMock(return_value=[])
    service._save_user_preferences = AsyncMock()

    assert (await service.get_user_preferences("owner", "tenant")).revision == 2
    with pytest.raises(RuntimeError, match="could not be loaded"):
        await service.get_user_preferences("owner", "tenant")
    service._save_user_preferences.assert_not_awaited()
    service._load_custom_personas.assert_awaited_once_with("owner", "tenant")
