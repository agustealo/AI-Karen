"""Disposable PostgreSQL proof for persona activation and deletion races.

Requires existing migrated schema and a seeded user/tenant. This test does not
create schema or run against production. Run with:
KAREN_TEST_DISPOSABLE_DATABASE=1 KAREN_TEST_PERSONA_POSTGRES=1
KAREN_TEST_PERSONA_USER_ID=... KAREN_TEST_PERSONA_TENANT_ID=... pytest -q
tests/integration/test_persona_activation_postgres.py
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ai_karen_engine.database.client import MultiTenantPostgresClient
from ai_karen_engine.services.persona.persona_service import PersonaService

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") != "1"
        or os.getenv("KAREN_TEST_PERSONA_POSTGRES") != "1",
        reason="Requires opted-in, migrated, disposable PostgreSQL",
    ),
]


async def test_concurrent_switch_delete_and_scoped_denial() -> None:
    user_id = os.getenv("KAREN_TEST_PERSONA_USER_ID")
    tenant_id = os.getenv("KAREN_TEST_PERSONA_TENANT_ID")
    if not user_id or not tenant_id:
        pytest.skip("Seed an authorized disposable user and tenant")

    db = MultiTenantPostgresClient()
    service = PersonaService(db_client=db)
    persona_id = str(uuid4())
    try:
        # Use actual database-backed service methods, not mocked locks.
        await service.create_persona(
            user_id, tenant_id,
            {
                "id": persona_id,
                "name": "Race-proof " + persona_id[:8],
                "system_prompt": "Present design guidance concisely.",
            },
        )
        await service.switch_persona(user_id, tenant_id, persona_id)
        # Keep a second worker alive across the following independent mutations.
        observer = PersonaService(db_client=MultiTenantPostgresClient())
        observed_before = await observer.get_user_preferences(user_id, tenant_id)
        assert observed_before.active_persona_id == persona_id
        observed_definition = await observer.get_persona(persona_id, user_id, tenant_id)
        assert observed_definition is not None
        edited = await service.update_persona(
            user_id, tenant_id, persona_id, {"name": "Edited " + persona_id[:8]},
            expected_definition_updated_at=observed_definition.updated_at,
        )
        persisted_edit = await observer.get_persona(persona_id, user_id, tenant_id)
        assert persisted_edit.name == edited.name
        assert persisted_edit.updated_at == edited.updated_at

        # Force a second worker to hold an actually observed, now-stale
        # definition. Both subsequent writes use the actual database CAS.
        stale = await observer.get_user_preferences(user_id, tenant_id)
        winner = await service.update_persona(
            user_id, tenant_id, persona_id, {"description": "Committed winner"},
            expected_definition_updated_at=persisted_edit.updated_at,
        )
        assert winner.updated_at > persisted_edit.updated_at
        assert (await service.get_user_preferences(user_id, tenant_id)).revision == stale.revision
        stale_worker = PersonaService(db_client=MultiTenantPostgresClient())

        async def stale_read(scoped_user, scoped_tenant):
            assert (scoped_user, scoped_tenant) == (user_id, tenant_id)
            return stale

        stale_worker.get_user_preferences = stale_read
        with pytest.raises(ValueError, match="definition revision conflict"):
            await stale_worker.update_persona(
                user_id, tenant_id, persona_id, {"description": "Stale overwrite"},
                expected_definition_updated_at=persisted_edit.updated_at,
            )
        with pytest.raises(ValueError, match="definition revision conflict"):
            await stale_worker.save_and_activate_existing_persona(
                user_id, tenant_id, persona_id, name=winner.name,
                description="Stale activation", system_prompt="Stale but valid instructions.",
                expected_revision=stale.revision,
                expected_definition_updated_at=persisted_edit.updated_at,
            )
        # A new request with a fresh service read but an old editor token
        # must fail even when the selection revision itself is still current.
        with pytest.raises(ValueError, match="definition revision conflict"):
            await observer.update_persona(
                user_id, tenant_id, persona_id, {"description": "Stale browser"},
                expected_definition_updated_at=persisted_edit.updated_at,
            )
        with pytest.raises(ValueError, match="definition revision conflict"):
            await observer.save_and_activate_existing_persona(
                user_id, tenant_id, persona_id, name=winner.name,
                description="Stale browser", system_prompt="Valid stale instructions.",
                expected_revision=stale.revision,
                expected_definition_updated_at=persisted_edit.updated_at,
            )
        final_definition = await observer.get_persona(persona_id, user_id, tenant_id)
        assert final_definition.model_dump() == winner.model_dump()
        assert (await observer.get_user_preferences(user_id, tenant_id)).revision == stale.revision

        # A fresh atomic save still succeeds and advances both versions.
        fresh_save = await observer.save_and_activate_existing_persona(
            user_id, tenant_id, persona_id, name=winner.name,
            description="Fresh activation", system_prompt="Fresh and valid instructions.",
            expected_revision=stale.revision,
            expected_definition_updated_at=winner.updated_at,
        )
        assert fresh_save.revision == stale.revision + 1
        fresh_definition = await service.get_persona(persona_id, user_id, tenant_id)
        assert fresh_definition.description == "Fresh activation"
        assert fresh_definition.updated_at > winner.updated_at
        assert fresh_save.definition_updated_at == fresh_definition.updated_at

        # Commit a real edit+activation from another worker after the read
        # statement has observed its snapshot, but before the caller receives
        # the result. The old reader must see the old pair, not the old
        # preference revision combined with the newly committed definition.
        before_snapshot = await observer.get_user_preferences(user_id, tenant_id)
        original_session = observer._tenant_session
        interleaved = False

        @asynccontextmanager
        async def interleaved_session(scoped_tenant):
            nonlocal interleaved
            async with original_session(scoped_tenant) as session:
                yield session
                if not interleaved:
                    interleaved = True
                    await service.save_and_activate_existing_persona(
                        user_id, tenant_id, persona_id, name=fresh_definition.name,
                        description="Committed after read", system_prompt="New consistent instructions.",
                        expected_revision=before_snapshot.revision,
                        expected_definition_updated_at=fresh_definition.updated_at,
                    )

        observer._tenant_session = interleaved_session
        try:
            frozen_configuration = await observer.get_user_preferences(user_id, tenant_id)
        finally:
            observer._tenant_session = original_session
        assert interleaved
        assert frozen_configuration.model_dump() == before_snapshot.model_dump()
        new_configuration = await observer.get_user_preferences(user_id, tenant_id)
        assert new_configuration.revision == before_snapshot.revision + 1
        assert new_configuration.active_persona_id == persona_id
        new_definition = next(item for item in new_configuration.custom_personas if item.id == persona_id)
        assert new_definition.description == "Committed after read"
        assert new_definition.updated_at > fresh_definition.updated_at

        # Deny cross-user/tenant use while the custom persona still exists.
        # The fixture user/tenant values are isolated to disposable CI.
        for other_user, other_tenant in (
            ("persona-ci-other-user", tenant_id),
            (user_id, "persona-ci-other-tenant"),
        ):
            with pytest.raises(ValueError, match="unavailable"):
                await service.switch_persona(other_user, other_tenant, persona_id)
        async with db.get_async_session() as session:
            selected = await session.scalar(
                text(
                    "SELECT active_persona_id FROM user_persona_preferences "
                    "WHERE tenant_id=:tenant AND user_id=:user"
                ),
                {"tenant": tenant_id, "user": user_id},
            )
        assert selected == persona_id

        # The database must reject a bypass of PersonaService's authorization
        # checks, not merely rely on the application-side guard.
        with pytest.raises(IntegrityError):
            async with db.get_async_session() as session:
                await session.execute(
                    text(
                        "UPDATE user_persona_preferences "
                        "SET active_persona_id=:candidate "
                        "WHERE tenant_id=:tenant AND user_id=:user"
                    ),
                    {"candidate": str(uuid4()), "tenant": tenant_id, "user": user_id},
                )

        before_delete = await observer.get_user_preferences(user_id, tenant_id)
        assert before_delete.active_persona_id == persona_id
        outcomes = await asyncio.gather(
            service.switch_persona(user_id, tenant_id, persona_id),
            service.delete_persona(user_id, tenant_id, persona_id),
            return_exceptions=True,
        )
        # Either activation precedes deletion, or activation fails after
        # deletion; no committed preference can reference the deleted persona.
        assert outcomes[1] is True
        assert not isinstance(outcomes[0], Exception) or isinstance(outcomes[0], ValueError)
        async with db.get_async_session() as session:
            row = await session.execute(
                text(
                    "SELECT p.active_persona_id, c.id "
                    "FROM user_persona_preferences p "
                    "LEFT JOIN custom_personas c ON c.id=p.active_persona_id "
                    "AND c.tenant_id=p.tenant_id AND c.user_id=p.user_id "
                    "WHERE p.tenant_id=:tenant AND p.user_id=:user"
                ),
                {"tenant": tenant_id, "user": user_id},
            )
            active, existing = row.one()
        assert active is None
        assert existing is None
        # The already-warm observer cannot retain the deleted definition or
        # selection after the database transaction has committed.
        after_delete = await observer.get_user_preferences(user_id, tenant_id)
        assert after_delete.active_persona_id is None
        # Deletion clears one active selection. A successful overlapping switch
        # advances one more revision; a denied switch must not advance it.
        assert after_delete.revision == before_delete.revision + 1 + int(
            not isinstance(outcomes[0], Exception)
        )
        with pytest.raises(ValueError, match="revision conflict"):
            await service.update_user_preferences(
                user_id, tenant_id, {"active_persona_id": "assistant"},
                expected_revision=before_delete.revision,
            )
        assert not await service.delete_persona(user_id, tenant_id, persona_id)
        assert (await observer.get_user_preferences(user_id, tenant_id)).revision == after_delete.revision
        assert await observer.get_persona(persona_id, user_id, tenant_id) is None
        assert persona_id not in {
            item.id for item in await observer.list_available_personas(user_id, tenant_id)
        }

        with pytest.raises(ValueError, match="unavailable"):
            await service.switch_persona(user_id, tenant_id, persona_id)


        # A failed transaction must roll back the preference mutation.
        await service.switch_persona(user_id, tenant_id, "assistant")
        with pytest.raises(RuntimeError, match="force rollback"):
            async with db.get_async_session() as session:
                await session.execute(
                    text(
                        "UPDATE user_persona_preferences "
                        "SET active_persona_id = NULL "
                        "WHERE tenant_id = :tenant AND user_id = :user"
                    ),
                    {"tenant": tenant_id, "user": user_id},
                )
                raise RuntimeError("force rollback")
        async with db.get_async_session() as session:
            persisted = await session.scalar(
                text(
                    "SELECT active_persona_id FROM user_persona_preferences "
                    "WHERE tenant_id = :tenant AND user_id = :user"
                ),
                {"tenant": tenant_id, "user": user_id},
            )
        assert persisted == "assistant"

        # A fresh service instance must observe the committed database value,
        # rather than a process-local cache entry.
        reopened = PersonaService(db_client=MultiTenantPostgresClient())
        fresh = await reopened.get_user_preferences(user_id, tenant_id)
        assert fresh.active_persona_id == "assistant"

        # Overlapping writes to independent settings must both survive.
        await asyncio.gather(
            service.update_user_preferences(
                user_id, tenant_id, {"default_language": "french"}
            ),
            reopened.update_user_preferences(
                user_id, tenant_id, {"show_style_controls": False}
            ),
        )
        async with db.get_async_session() as session:
            persisted_style = await session.execute(
                text(
                    "SELECT active_persona_id, default_language, show_style_controls "
                    "FROM user_persona_preferences "
                    "WHERE tenant_id=:tenant AND user_id=:user"
                ),
                {"tenant": tenant_id, "user": user_id},
            )
            active_id, language, controls = persisted_style.one()
        assert active_id == "assistant"
        assert language == "french"
        assert controls is False

        # Same-setting edits with a shared expected revision cannot both win.
        async with db.get_async_session() as session:
            revision = await session.scalar(
                text(
                    "SELECT revision FROM user_persona_preferences "
                    "WHERE tenant_id=:tenant AND user_id=:user"
                ),
                {"tenant": tenant_id, "user": user_id},
            )
        competing = await asyncio.gather(
            service.update_user_preferences(
                user_id, tenant_id, {"default_language": "english"},
                expected_revision=revision,
            ),
            reopened.update_user_preferences(
                user_id, tenant_id, {"default_language": "german"},
                expected_revision=revision,
            ),
            return_exceptions=True,
        )
        assert sum(not isinstance(item, Exception) for item in competing) == 1
        assert sum(
            isinstance(item, ValueError) and "revision conflict" in str(item)
            for item in competing
        ) == 1

        # Reproduce an initializer whose first read was delayed/stale after
        # another worker has already committed a non-default selection and
        # revision. Only its initial observation is simulated; the initializer
        # insert and both readbacks execute on the actual disposable PostgreSQL.
        current_reader = PersonaService(db_client=MultiTenantPostgresClient())
        committed = await current_reader.get_user_preferences(user_id, tenant_id)
        assert committed.revision > 0
        assert committed.active_persona_id == "assistant"
        assert committed.default_language in {"english", "german"}
        assert committed.show_style_controls is False

        late_initializer = PersonaService(db_client=MultiTenantPostgresClient())
        load_committed = late_initializer._load_user_preferences
        reads = 0

        async def stale_first_read(scoped_user, scoped_tenant):
            nonlocal reads
            assert (scoped_user, scoped_tenant) == (user_id, tenant_id)
            reads += 1
            if reads == 1:
                return None
            return await load_committed(scoped_user, scoped_tenant)

        late_initializer._load_user_preferences = stale_first_read
        observed = await late_initializer.get_user_preferences(user_id, tenant_id)
        assert reads == 2
        assert observed.model_dump() == committed.model_dump()
        durable_reader = PersonaService(db_client=MultiTenantPostgresClient())
        durable = await durable_reader.get_user_preferences(user_id, tenant_id)
        assert durable.model_dump() == committed.model_dump()

        # A different, unselected definition must not advance the selection
        # revision or affect the existing chosen persona.
        unselected = str(uuid4())
        try:
            await service.create_persona(user_id, tenant_id, {
                "id": unselected, "name": "Unselected " + unselected[:8],
                "system_prompt": "Unselected test persona.",
            })
            before_unselected_delete = await observer.get_user_preferences(user_id, tenant_id)
            assert before_unselected_delete.active_persona_id == "assistant"
            assert await service.delete_persona(user_id, tenant_id, unselected)
            after_unselected_delete = await observer.get_user_preferences(user_id, tenant_id)
            assert after_unselected_delete.active_persona_id == before_unselected_delete.active_persona_id
            assert after_unselected_delete.revision == before_unselected_delete.revision
        finally:
            await service._delete_persona_record(user_id, tenant_id, unselected)

        # Same worker that previously read the private persona now sees the
        # latest independently committed preference revision and settings.
        assert (await observer.get_user_preferences(user_id, tenant_id)).model_dump() == committed.model_dump()

    finally:
        await service._delete_persona_record(user_id, tenant_id, persona_id)
