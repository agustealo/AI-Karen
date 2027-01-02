"""
Persona Service
Business logic for managing personas, style controls, and NLP-driven adaptation.
"""

import json
import logging
from dataclasses import asdict, is_dataclass
from inspect import isawaitable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from ai_karen_engine.database.client import MultiTenantPostgresClient
from ai_karen_engine.core.persona.contracts import (
    SYSTEM_PERSONAS,
    ChatStyleContext,
    Persona,
    PersonaMemoryEntry,
    PersonaStyleOverride,
    SavedPersonaPreferences,
    ToneEnum,
    UserPersonaPreferences,
    VerbosityEnum,
)

logger = logging.getLogger(__name__)


class PersonaService:
    """Service for managing personas and style controls."""

    def __init__(self, db_client: Optional[MultiTenantPostgresClient] = None, nlp_analyzer=None):
        self.db_client = db_client or MultiTenantPostgresClient()
        self.nlp_analyzer = nlp_analyzer or self._create_default_nlp_analyzer()

        self._persona_cache: Dict[str, Persona] = {}  # System personas only; never cache tenant-owned personas globally.

        for persona in SYSTEM_PERSONAS:
            self._persona_cache[persona.id] = persona

    def _create_default_nlp_analyzer(self):
        """Create a default NLP analyzer for style detection."""
        try:
            from ai_karen_engine.services.formatting.nlp_style_analyzer import NLPStyleAnalyzer

            return NLPStyleAnalyzer()
        except ImportError:
            logger.warning("Persona style analyzer unavailable; adaptation disabled")
            return None

    @asynccontextmanager
    async def _tenant_session(self, tenant_id: str):
        """Apply canonical transaction-local RLS scope using the injected DB client."""
        tenant = str(tenant_id).strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        async with self.db_client.get_async_session() as session:
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                {"tenant": tenant},
            )
            yield session

    @staticmethod
    def _normalize_tenant_id(tenant_id: Optional[str]) -> str:
        normalized = str(tenant_id or "default").strip()
        return normalized or "default"

    @staticmethod
    def _db_timestamp(value: datetime) -> datetime:
        """Store UTC wall time in legacy TIMESTAMP WITHOUT TIME ZONE columns."""
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    @staticmethod
    def _persona_payload(persona: Persona) -> Dict[str, Any]:
        return {
            "id": persona.id,
            "name": persona.name,
            "description": persona.description,
            "system_prompt": persona.system_prompt,
            "default_tone": persona.default_tone.value,
            "default_verbosity": persona.default_verbosity.value,
            "default_language": persona.default_language.value,
            "memory_weight": persona.memory_weight.value,
            "context_window_size": persona.context_window_size,
            "domain_knowledge": json.dumps(persona.domain_knowledge),
            "specialized_instructions": persona.specialized_instructions,
            "use_emoji": persona.use_emoji,
            "formality_level": persona.formality_level,
            "creativity_level": persona.creativity_level,
            "is_active": persona.is_active,
            "created_at": PersonaService._db_timestamp(persona.created_at),
            "updated_at": PersonaService._db_timestamp(persona.updated_at),
        }

    @staticmethod
    def _persona_embedding_text(persona: Persona) -> str:
        domain_text = " ".join(persona.domain_knowledge)
        return " ".join(
            part
            for part in [
                persona.name,
                persona.description or "",
                persona.system_prompt,
                persona.specialized_instructions or "",
                domain_text,
            ]
            if part
        )

    @staticmethod
    def _persona_embedding_metadata(persona: Persona, tenant_id: str, persona_type: str) -> Dict[str, Any]:
        return {
            "persona_id": persona.id,
            "persona_name": persona.name,
            "tenant_id": tenant_id,
            "persona_type": persona_type,
            "default_tone": persona.default_tone.value,
            "default_verbosity": persona.default_verbosity.value,
            "default_language": persona.default_language.value,
            "domain_knowledge": persona.domain_knowledge,
            "specialized_instructions": persona.specialized_instructions,
            "use_emoji": persona.use_emoji,
            "formality_level": persona.formality_level,
            "creativity_level": persona.creativity_level,
            "is_system_persona": persona.is_system_persona,
        }

    @staticmethod
    def _persona_from_row(row: Any) -> Persona:
        domain_knowledge = row.domain_knowledge
        if isinstance(domain_knowledge, str):
            try:
                domain_knowledge = json.loads(domain_knowledge)
            except json.JSONDecodeError:
                domain_knowledge = []
        return Persona(
            id=row.id,
            name=row.name,
            description=row.description,
            system_prompt=row.system_prompt,
            default_tone=row.default_tone,
            default_verbosity=row.default_verbosity,
            default_language=row.default_language,
            memory_weight=row.memory_weight,
            context_window_size=row.context_window_size,
            domain_knowledge=domain_knowledge or [],
            specialized_instructions=row.specialized_instructions,
            use_emoji=row.use_emoji,
            formality_level=row.formality_level,
            creativity_level=row.creativity_level,
            created_at=row.created_at,
            updated_at=row.updated_at,
            is_active=row.is_active,
            is_system_persona=False,
        )

    @staticmethod
    def _preferences_from_row(
        row: Any,
        *,
        user_id: str,
        tenant_id: str,
    ) -> UserPersonaPreferences:
        if row is None:
            return UserPersonaPreferences(user_id=user_id, tenant_id=tenant_id)
        return UserPersonaPreferences(
            user_id=row.user_id,
            tenant_id=row.tenant_id,
            active_persona_id=row.active_persona_id,
            default_tone=row.default_tone,
            default_verbosity=row.default_verbosity,
            default_language=row.default_language,
            enable_style_adaptation=row.enable_style_adaptation,
            adaptation_sensitivity=row.adaptation_sensitivity,
            enable_persona_memory_filtering=row.enable_persona_memory_filtering,
            cross_persona_memory_sharing=row.cross_persona_memory_sharing,
            show_persona_selector=row.show_persona_selector,
            show_style_controls=row.show_style_controls,
            enable_quick_style_adjustments=row.enable_quick_style_adjustments,
            updated_at=row.updated_at,
            revision=row.revision,
        )

    async def _insert_persona(self, user_id: str, tenant_id: str, persona: Persona) -> None:
        query = text(
            """
            INSERT INTO custom_personas (
                id,
                tenant_id,
                user_id,
                name,
                description,
                system_prompt,
                default_tone,
                default_verbosity,
                default_language,
                memory_weight,
                context_window_size,
                domain_knowledge,
                specialized_instructions,
                use_emoji,
                formality_level,
                creativity_level,
                is_active,
                created_at,
                updated_at
            ) VALUES (
                :id,
                :tenant_id,
                :user_id,
                :name,
                :description,
                :system_prompt,
                :default_tone,
                :default_verbosity,
                :default_language,
                :memory_weight,
                :context_window_size,
                :domain_knowledge,
                :specialized_instructions,
                :use_emoji,
                :formality_level,
                :creativity_level,
                :is_active,
                :created_at,
                :updated_at
            )
            """
        )
        payload = self._persona_payload(persona)
        payload["tenant_id"] = tenant_id
        payload["user_id"] = user_id
        async with self._tenant_session(tenant_id) as session:
            await session.execute(query, payload)

    async def _update_persona_record(
        self, user_id: str, tenant_id: str, persona: Persona, *, expected_updated_at: datetime,
    ) -> datetime:
        """Compare the observed definition version and return the committed version."""
        query = text(
            """
            UPDATE custom_personas
            SET
                name = :name,
                description = :description,
                system_prompt = :system_prompt,
                default_tone = :default_tone,
                default_verbosity = :default_verbosity,
                default_language = :default_language,
                memory_weight = :memory_weight,
                context_window_size = :context_window_size,
                domain_knowledge = :domain_knowledge,
                specialized_instructions = :specialized_instructions,
                use_emoji = :use_emoji,
                formality_level = :formality_level,
                creativity_level = :creativity_level,
                is_active = :is_active,
                updated_at = GREATEST(updated_at + INTERVAL '1 microsecond',
                                      clock_timestamp() AT TIME ZONE 'UTC')
            WHERE id = :id AND tenant_id = :tenant_id AND user_id = :user_id
              AND updated_at = :expected_updated_at
            RETURNING updated_at
            """
        )
        payload = self._persona_payload(persona)
        payload["tenant_id"] = tenant_id
        payload["user_id"] = user_id
        payload["expected_updated_at"] = self._db_timestamp(expected_updated_at)
        async with self._tenant_session(tenant_id) as session:
            result = await session.execute(query, payload)
            updated_at = result.scalar_one_or_none()
            if updated_at is None:
                raise ValueError("Persona definition revision conflict")
        return updated_at

    async def _delete_persona_record(self, user_id: str, tenant_id: str, persona_id: str) -> int:
        params = {
            "persona_id": persona_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
        }
        async with self._tenant_session(tenant_id) as session:
            # Match activation's lock order (preferences, then persona) so
            # concurrent switch/delete cannot deadlock by inverted locks.
            await session.execute(
                text(
                    "SELECT 1 FROM user_persona_preferences "
                    "WHERE tenant_id = :tenant_id AND user_id = :user_id FOR UPDATE"
                ),
                params,
            )
            result = await session.execute(
                text(
                    """
                    DELETE FROM custom_personas
                    WHERE id = :persona_id AND tenant_id = :tenant_id AND user_id = :user_id
                    """
                ),
                params,
            )
            deleted = int(result.rowcount or 0)
            if deleted:
                # Clear selection and advance its revision in the same database
                # transaction. A stale selection edit must not survive deletion.
                # Deleting an unselected persona leaves selection revision intact.
                await session.execute(
                    text(
                        """
                        UPDATE user_persona_preferences
                        SET active_persona_id = NULL, revision = revision + 1,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE tenant_id = :tenant_id AND user_id = :user_id
                          AND active_persona_id = :persona_id
                        """
                    ),
                    params,
                )
        return deleted

    async def create_persona(
        self,
        user_id: str,
        tenant_id: str,
        persona_data: Dict[str, Any],
    ) -> Persona:
        """Create a new custom persona for a user."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        persona = Persona(**persona_data)
        persona.is_system_persona = False

        preferences = await self.get_user_preferences(user_id, tenant_id)
        existing_names = {p.name.lower() for p in preferences.custom_personas}
        if persona.name.lower() in existing_names:
            raise ValueError(f"Persona name '{persona.name}' already exists")

        await self._insert_persona(user_id, tenant_id, persona)
        # The custom_personas table is authoritative for definitions. Do not
        # write a second, unrelated preferences record.
        logger.info("Created persona '%s' for user %s", persona.name, user_id)
        return persona

    async def update_persona(
        self,
        user_id: str,
        tenant_id: str,
        persona_id: str,
        updates: Dict[str, Any],
        *,
        expected_definition_updated_at: datetime,
    ) -> Persona:
        """Update an existing persona."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        if persona_id in {p.id for p in SYSTEM_PERSONAS}:
            raise ValueError("System personas cannot be modified")

        preferences = await self.get_user_preferences(user_id, tenant_id)
        persona_index = next(
            (index for index, persona in enumerate(preferences.custom_personas) if persona.id == persona_id),
            None,
        )
        if persona_index is None:
            raise ValueError(f"Persona {persona_id} not found")

        original = preferences.custom_personas[persona_index]
        if self._db_timestamp(original.updated_at) != self._db_timestamp(expected_definition_updated_at):
            raise ValueError("Persona definition revision conflict")
        candidate_name = str(updates.get("name", original.name)).strip().lower()
        for existing in preferences.custom_personas:
            if existing.id != persona_id and existing.name.lower() == candidate_name:
                raise ValueError(f"Persona name '{updates.get('name')}' already exists")

        persona_dict = original.dict()
        persona_dict.update(updates)
        updated_persona = Persona(**persona_dict)

        updated_persona.updated_at = await self._update_persona_record(
            user_id, tenant_id, updated_persona, expected_updated_at=expected_definition_updated_at,
        )
        logger.info("Updated persona '%s' for user %s", updated_persona.name, user_id)
        return updated_persona

    async def create_and_activate_persona(
        self,
        user_id: str,
        tenant_id: str,
        persona_data: Dict[str, Any],
        *,
        expected_revision: int,
    ) -> tuple[Persona, UserPersonaPreferences]:
        """Atomically insert an owned persona and select it.

        The existing tenant-scoped database session owns both writes. Stale
        preferences and duplicate names fail before the insert, and SQL
        failures roll back the insert together with the activation.
        """
        tenant_id = self._normalize_tenant_id(tenant_id)
        if not user_id or expected_revision < 0:
            raise ValueError("Valid user and expected_revision are required")
        persona = Persona(**persona_data)
        persona.is_system_persona = False
        if not 10 <= len(persona.system_prompt.strip()) <= 2000:
            raise ValueError("Invalid persona instructions")

        await self.get_user_preferences(user_id, tenant_id)
        async with self._tenant_session(tenant_id) as session:
            locked_result = await session.execute(
                text("SELECT revision FROM user_persona_preferences "
                     "WHERE tenant_id = :tenant_id AND user_id = :user_id FOR UPDATE"),
                {"tenant_id": tenant_id, "user_id": user_id},
            )
            locked = locked_result.fetchone()
            if locked is None or int(locked.revision) != expected_revision:
                raise ValueError("Persona preference revision conflict")

            duplicate = await session.execute(
                text("SELECT 1 FROM custom_personas WHERE tenant_id = :tenant_id "
                     "AND user_id = :user_id AND lower(name) = lower(:name) LIMIT 1"),
                {"tenant_id": tenant_id, "user_id": user_id, "name": persona.name},
            )
            if duplicate.fetchone():
                raise ValueError("Persona name already exists")

            payload = self._persona_payload(persona)
            payload.update({"tenant_id": tenant_id, "user_id": user_id})
            await session.execute(
                text(
                    "INSERT INTO custom_personas ("
                    "id, tenant_id, user_id, name, description, system_prompt, "
                    "default_tone, default_verbosity, default_language, memory_weight, "
                    "context_window_size, domain_knowledge, specialized_instructions, "
                    "use_emoji, formality_level, creativity_level, is_active, "
                    "created_at, updated_at"
                    ") VALUES ("
                    ":id, :tenant_id, :user_id, :name, :description, :system_prompt, "
                    ":default_tone, :default_verbosity, :default_language, :memory_weight, "
                    ":context_window_size, :domain_knowledge, :specialized_instructions, "
                    ":use_emoji, :formality_level, :creativity_level, :is_active, "
                    ":created_at, :updated_at)"
                ),
                payload,
            )
            result = await session.execute(
                text("UPDATE user_persona_preferences SET active_persona_id = :persona_id, "
                     "revision = revision + 1, updated_at = CURRENT_TIMESTAMP "
                     "WHERE tenant_id = :tenant_id AND user_id = :user_id "
                     "AND revision = :expected_revision"),
                {"persona_id": persona.id, "tenant_id": tenant_id,
                 "user_id": user_id, "expected_revision": expected_revision},
            )
            if result.rowcount != 1:
                raise ValueError("Persona preference revision conflict")

        return persona, await self.get_user_preferences(user_id, tenant_id)

    async def save_and_activate_existing_persona(
        self,
        user_id: str,
        tenant_id: str,
        persona_id: str,
        *,
        name: str,
        description: str,
        system_prompt: str,
        expected_revision: int,
        expected_definition_updated_at: datetime,
    ) -> SavedPersonaPreferences:
        """Persist an owned persona edit and active selection in one transaction.

        A failed authorization, stale revision, duplicate name or SQL mutation
        rolls back both operations. The endpoint does not create personas.
        """
        tenant_id = self._normalize_tenant_id(tenant_id)
        if not user_id or not persona_id or persona_id in {p.id for p in SYSTEM_PERSONAS}:
            raise ValueError("Only an owned custom persona may be edited")
        if expected_revision < 0:
            raise ValueError("expected_revision must be nonnegative")
        if not name.strip() or len(name) > 100 or not 10 <= len(system_prompt.strip()) <= 2000:
            raise ValueError("Invalid persona name or instructions")
        if len(description) > 500:
            raise ValueError("Persona description is too long")

        # Observe the owned definition before locking; preference revision alone
        # cannot detect an independent definition edit.
        preferences = await self.get_user_preferences(user_id, tenant_id)
        original = next(
            (persona for persona in preferences.custom_personas
             if persona.id == persona_id and persona.is_active),
            None,
        )
        if original is None:
            raise ValueError("Selected persona is unavailable")
        if self._db_timestamp(original.updated_at) != self._db_timestamp(expected_definition_updated_at):
            raise ValueError("Persona definition revision conflict")
        async with self._tenant_session(tenant_id) as session:
            revision = await session.execute(
                text("SELECT revision FROM user_persona_preferences "
                     "WHERE tenant_id = :tenant_id AND user_id = :user_id FOR UPDATE"),
                {"tenant_id": tenant_id, "user_id": user_id},
            )
            locked = revision.fetchone()
            if locked is None or int(locked.revision) != expected_revision:
                raise ValueError("Persona preference revision conflict")

            duplicate = await session.execute(
                text("SELECT 1 FROM custom_personas WHERE tenant_id = :tenant_id "
                     "AND user_id = :user_id AND lower(name) = lower(:name) "
                     "AND id <> :persona_id LIMIT 1"),
                {"tenant_id": tenant_id, "user_id": user_id,
                 "name": name.strip(), "persona_id": persona_id},
            )
            if duplicate.fetchone():
                raise ValueError("Persona name already exists")

            changed = await session.execute(
                text("UPDATE custom_personas SET name = :name, "
                     "description = :description, system_prompt = :system_prompt, "
                     "updated_at = GREATEST(updated_at + INTERVAL '1 microsecond', "
                     "clock_timestamp() AT TIME ZONE 'UTC') "
                     "WHERE id = :persona_id AND tenant_id = :tenant_id "
                     "AND user_id = :user_id AND is_active = TRUE "
                     "AND updated_at = :expected_updated_at RETURNING updated_at"),
                {"name": name.strip(), "description": description,
                 "system_prompt": system_prompt.strip(),
                 "persona_id": persona_id, "tenant_id": tenant_id, "user_id": user_id,
                 "expected_updated_at": self._db_timestamp(expected_definition_updated_at)},
            )
            committed_definition = changed.scalar_one_or_none()
            if committed_definition is None:
                raise ValueError("Persona definition revision conflict")

            activated = await session.execute(
                text("UPDATE user_persona_preferences SET active_persona_id = :persona_id, "
                     "revision = revision + 1, updated_at = CURRENT_TIMESTAMP "
                     "WHERE tenant_id = :tenant_id AND user_id = :user_id "
                     "AND revision = :expected_revision RETURNING *"),
                {"persona_id": persona_id, "tenant_id": tenant_id,
                 "user_id": user_id, "expected_revision": expected_revision},
            )
            committed_row = activated.fetchone()
            if committed_row is None:
                raise ValueError("Persona preference revision conflict")
            committed = self._preferences_from_row(
                committed_row, user_id=user_id, tenant_id=tenant_id,
            )
            receipt = SavedPersonaPreferences(
                **committed.model_dump(), definition_updated_at=committed_definition,
            )

        # A later concurrent edit must not replace the token of this write.
        return receipt

    async def delete_persona(self, user_id: str, tenant_id: str, persona_id: str) -> bool:
        """Delete a custom persona."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        if persona_id in {p.id for p in SYSTEM_PERSONAS}:
            raise ValueError("System personas cannot be deleted")

        deleted = await self._delete_persona_record(user_id, tenant_id, persona_id)
        if deleted == 0:
            return False

        logger.info("Deleted persona %s for user %s", persona_id, user_id)
        return True

    async def get_persona(
        self,
        persona_id: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> Optional[Persona]:
        """Get a persona by ID."""
        # Only immutable system definitions can be looked up without a user
        # context. Custom personas must be resolved within the authenticated
        # user and tenant's preference scope on every lookup.
        if persona_id in self._persona_cache:
            return self._persona_cache[persona_id]

        if not user_id or not tenant_id:
            return None

        preferences = await self.get_user_preferences(
            user_id, self._normalize_tenant_id(tenant_id)
        )
        return self.resolve_persona_from_preferences(persona_id, preferences)

    def resolve_persona_from_preferences(
        self, persona_id: str, preferences: UserPersonaPreferences,
    ) -> Optional[Persona]:
        """Resolve a definition from an already-scoped view without a database reread."""
        system = self._persona_cache.get(persona_id)
        if system is not None:
            return system
        return next(
            (persona for persona in preferences.custom_personas if persona.id == persona_id),
            None,
        )

    async def list_available_personas(self, user_id: str, tenant_id: str) -> List[Persona]:
        """List all personas available to a user (system + custom)."""
        preferences = await self.get_user_preferences(user_id, self._normalize_tenant_id(tenant_id))
        return self.available_personas_from_preferences(preferences)

    @staticmethod
    def available_personas_from_preferences(preferences: UserPersonaPreferences) -> List[Persona]:
        """Project the existing catalog from one already scoped preference read."""
        personas = list(SYSTEM_PERSONAS)
        personas.extend(preferences.custom_personas)
        return [persona for persona in personas if persona.is_active]

    async def get_user_preferences(self, user_id: str, tenant_id: str) -> UserPersonaPreferences:
        """Read current scoped preferences and definitions from PostgreSQL.

        Do not retain mutable user state across requests: other workers can
        commit preference revisions or edit/delete definitions independently
        of this process, including without changing the preference revision.
        """
        tenant_id = self._normalize_tenant_id(tenant_id)
        preferences_data = await self._load_user_preferences(user_id, tenant_id)
        if preferences_data is None:
            defaults = UserPersonaPreferences(user_id=user_id, tenant_id=tenant_id)
            if not await self._save_user_preferences(user_id, tenant_id, defaults):
                raise RuntimeError("Initial persona preferences were not persisted")
            # A concurrent initializer may have won and subsequently updated the
            # row. Never publish speculative defaults as persisted state.
            preferences_data = await self._load_user_preferences(user_id, tenant_id)
            if preferences_data is None:
                raise RuntimeError("Initial persona preferences were not persisted")

        return UserPersonaPreferences(**preferences_data)

    async def update_user_preferences(
        self,
        user_id: str,
        tenant_id: str,
        updates: Dict[str, Any],
        expected_revision: Optional[int] = None,
    ) -> UserPersonaPreferences:
        """Update style settings; reject stale revisions when supplied."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        allowed_fields = {
            "active_persona_id", "default_tone", "default_verbosity",
            "default_language", "enable_style_adaptation",
            "adaptation_sensitivity", "enable_persona_memory_filtering",
            "cross_persona_memory_sharing", "show_persona_selector",
            "show_style_controls", "enable_quick_style_adjustments",
        }
        unknown = set(updates).difference(allowed_fields)
        if unknown:
            raise ValueError("Unsupported persona preference fields")
        # Active selection is a transactional operation, never a whole-row
        # preference upsert that can race deletion or overwrite a newer choice.
        if "active_persona_id" in updates:
            if len(updates) != 1:
                raise ValueError("Update active_persona_id separately from style settings")
            return await self._switch_persona_atomically(
                user_id, tenant_id, updates["active_persona_id"], expected_revision
            )

        if not updates:
            return await self.get_user_preferences(user_id, tenant_id)

        # Only update requested fields. A prior whole-row upsert could
        # overwrite concurrent persona selection and unrelated style changes.
        current = await self.get_user_preferences(user_id, tenant_id)
        # Validate the complete typed contract before persisting any column.
        # In particular, invalid enum values must not poison future reads.
        validated = UserPersonaPreferences(
            **{**current.model_dump(), **updates}
        )
        field_values = {}
        for key in updates:
            value = getattr(validated, key)
            if hasattr(value, "value"):
                value = value.value
            field_values[key] = value

        assignments = ", ".join(
            f"{key} = :{key}" for key in sorted(field_values)
        )
        if expected_revision is not None and expected_revision < 0:
            raise ValueError("expected_revision must be nonnegative")
        statement = text(
            "UPDATE user_persona_preferences SET " + assignments
            + ", revision = revision + 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE tenant_id = :tenant_id AND user_id = :user_id"
            + (" AND revision = :expected_revision" if expected_revision is not None else "")
        )
        async with self._tenant_session(tenant_id) as session:
            result = await session.execute(
                statement,
                {"tenant_id": tenant_id, "user_id": user_id, **field_values,
                 **({"expected_revision": expected_revision} if expected_revision is not None else {})},
            )
            if result.rowcount != 1:
                if expected_revision is not None:
                    raise ValueError("Persona preference revision conflict")
                raise RuntimeError("Persona preferences were not persisted")
        return await self.get_user_preferences(user_id, tenant_id)

    async def switch_persona(
        self,
        user_id: str,
        tenant_id: str,
        persona_id: Optional[str],
    ) -> UserPersonaPreferences:
        """Select an authorized persona within a serialized DB transaction."""
        return await self._switch_persona_atomically(user_id, tenant_id, persona_id)

    async def _switch_persona_atomically(
        self, user_id: str, tenant_id: str, persona_id: Optional[str],
        expected_revision: Optional[int] = None,
    ) -> UserPersonaPreferences:
        """Serialize selection with deletion and validate ownership in SQL."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        # Ensure the preferences row exists before locking it. This initial
        # creation is idempotent through the existing tenant/user uniqueness.
        await self.get_user_preferences(user_id, tenant_id)
        async with self._tenant_session(tenant_id) as session:
            await session.execute(
                text(
                    "SELECT 1 FROM user_persona_preferences "
                    "WHERE tenant_id = :tenant_id AND user_id = :user_id FOR UPDATE"
                ),
                {"tenant_id": tenant_id, "user_id": user_id},
            )
            if persona_id and persona_id not in {p.id for p in SYSTEM_PERSONAS}:
                eligible = await session.execute(
                    text(
                        "SELECT 1 FROM custom_personas "
                        "WHERE id = :persona_id AND tenant_id = :tenant_id "
                        "AND user_id = :user_id AND is_active = TRUE FOR UPDATE"
                    ),
                    {
                        "persona_id": persona_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                    },
                )
                if eligible.fetchone() is None:
                    raise ValueError("Selected persona is unavailable")
            result = await session.execute(
                text(
                    "UPDATE user_persona_preferences SET active_persona_id = :persona_id, "
                    "revision = revision + 1, updated_at = CURRENT_TIMESTAMP "
                    "WHERE tenant_id = :tenant_id AND user_id = :user_id"
                    + (" AND revision = :expected_revision" if expected_revision is not None else "")
                ),
                {
                    "persona_id": persona_id,
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    **({"expected_revision": expected_revision} if expected_revision is not None else {}),
                },
            )
            if result.rowcount != 1:
                if expected_revision is not None:
                    raise ValueError("Persona preference revision conflict")
                raise RuntimeError("Persona activation was not persisted")
        return await self.get_user_preferences(user_id, tenant_id)

    async def analyze_user_style(self, message: str) -> Dict[str, Any]:
        """Consume registered style analysis without inventing model results.

        The existing lightweight analyzer is synchronous and returns a
        dataclass; injected analyzers may be async and return dictionaries.
        The supported tone taxonomy is enforced at this boundary.
        """
        unavailable = {
            "detected_tone": None,
            "formality_score": 0.5,
            "sentiment_score": 0.0,
            "complexity_score": 0.5,
            "emotion_indicators": [],
            "analysis_available": False,
        }
        if self.nlp_analyzer is None:
            return unavailable
        try:
            analysis = self.nlp_analyzer.analyze_style(message)
            if isawaitable(analysis):
                analysis = await analysis
            if is_dataclass(analysis) and not isinstance(analysis, type):
                values = asdict(analysis)
            elif isinstance(analysis, dict):
                values = analysis
            else:
                raise TypeError("Unsupported style analyzer result")
            try:
                tone = ToneEnum(values.get("tone"))
            except (TypeError, ValueError):
                tone = None
            return {
                "detected_tone": tone,
                "formality_score": float(values.get("formality", 0.5)),
                "sentiment_score": float(values.get("sentiment", 0.0)),
                "complexity_score": float(values.get("complexity", 0.5)),
                "emotion_indicators": list(values.get("emotions") or []),
                "analysis_available": True,
            }
        except (TypeError, ValueError, RuntimeError) as exc:
            logger.warning(
                "Persona style analysis unavailable",
                extra={"error_type": type(exc).__name__},
            )
            return unavailable

    async def build_chat_context(
        self,
        user_id: str,
        tenant_id: str,
        message: str,
        conversation_id: Optional[str] = None,
        style_override: Optional[PersonaStyleOverride] = None,
        turn_number: int = 1,
    ) -> ChatStyleContext:
        """Build complete chat style context for a conversation turn."""
        tenant_id = self._normalize_tenant_id(tenant_id)
        preferences = await self.get_user_preferences(user_id, tenant_id)

        persona = None
        if preferences.active_persona_id:
            persona = self.resolve_persona_from_preferences(preferences.active_persona_id, preferences)
            if persona is not None and not persona.is_active:
                persona = None

        style_analysis = {}
        if preferences.enable_style_adaptation:
            style_analysis = await self.analyze_user_style(message)

        context = ChatStyleContext(
            persona=persona,
            style_override=style_override,
            detected_user_tone=style_analysis.get("detected_tone"),
            detected_formality=style_analysis.get("formality_score"),
            detected_sentiment=style_analysis.get("sentiment_score"),
            conversation_id=conversation_id,
            turn_number=turn_number,
        )
        if preferences.enable_persona_memory_filtering and persona:
            context.memory_persona_filter = persona.id
            context.memory_tone_filter = persona.default_tone
        return context

    async def store_persona_memory(
        self,
        user_id: str,
        tenant_id: str,
        content: str,
        context: ChatStyleContext,
        conversation_id: Optional[str] = None,
        importance_score: float = 0.5,
    ) -> PersonaMemoryEntry:
        """Disallow ungoverned legacy memory writes.

        ChatRuntime must authorize memory formation and use canonical
        MemoryRuntimeManager/NeuroVault with VaultContext. PersonaService
        cannot infer RBAC, consent, request IDs or tenant authority.
        """
        raise RuntimeError(
            "Direct persona memory writes are unavailable; use the authorized memory runtime"
        )

    async def recall_persona_memories(
        self,
        user_id: str,
        tenant_id: str,
        query: str,
        context: ChatStyleContext,
        limit: int = 10,
    ) -> List[PersonaMemoryEntry]:
        """Disallow legacy recall that bypasses NeuroRecall governance."""
        raise RuntimeError(
            "Direct persona memory recall is unavailable; use canonical NeuroRecall"
        )

    async def _load_user_preferences(self, user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
        """Read preferences and custom definitions in a single PostgreSQL statement snapshot."""
        if not self.db_client:
            raise RuntimeError("Persona preferences database is unavailable")
        try:
            query = text(
                """
                SELECT
                    p.tenant_id,
                    p.user_id,
                    p.active_persona_id,
                    p.default_tone,
                    p.default_verbosity,
                    p.default_language,
                    p.enable_style_adaptation,
                    p.adaptation_sensitivity,
                    p.enable_persona_memory_filtering,
                    p.cross_persona_memory_sharing,
                    p.show_persona_selector,
                    p.show_style_controls,
                    p.enable_quick_style_adjustments,
                    p.revision,
                    p.updated_at,
                    COALESCE((
                        SELECT jsonb_agg(to_jsonb(c) - 'tenant_id' - 'user_id'
                                         ORDER BY c.created_at, c.id)
                        FROM custom_personas AS c
                        WHERE c.tenant_id = p.tenant_id AND c.user_id = p.user_id
                    ), '[]'::jsonb) AS custom_personas
                FROM user_persona_preferences AS p
                WHERE p.tenant_id = :tenant_id AND p.user_id = :user_id
                """
            )
            async with self._tenant_session(tenant_id) as session:
                result = await session.execute(
                    query,
                    {"tenant_id": tenant_id, "user_id": user_id},
                )
                row = result.fetchone()
            if row is None:
                return None
            preferences = self._preferences_from_row(row, user_id=user_id, tenant_id=tenant_id)
            definitions = row.custom_personas
            if isinstance(definitions, str):
                definitions = json.loads(definitions)
            if not isinstance(definitions, list):
                raise ValueError("Invalid persona definition projection")
            preferences.custom_personas = [
                self._persona_from_row(SimpleNamespace(**definition)) for definition in definitions
            ]
            return preferences.model_dump()
        except Exception as exc:
            logger.error("Failed to load user preferences: %s", type(exc).__name__)
            raise RuntimeError("Persona preferences could not be loaded") from exc

    async def _save_user_preferences(
        self,
        user_id: str,
        tenant_id: str,
        preferences: UserPersonaPreferences,
    ) -> bool:
        """Insert initial defaults only; an existing revision must never be rewritten.

        All subsequent preference mutations use the revisioned update or
        activation transaction. A successful insert/no-op requires readback by
        the caller to establish the actual current state.
        """
        if not self.db_client:
            raise RuntimeError("persona_preferences_storage_unavailable")
        try:
            query = text(
                """
                INSERT INTO user_persona_preferences (
                    tenant_id,
                    user_id,
                    active_persona_id,
                    default_tone,
                    default_verbosity,
                    default_language,
                    enable_style_adaptation,
                    adaptation_sensitivity,
                    enable_persona_memory_filtering,
                    cross_persona_memory_sharing,
                    show_persona_selector,
                    show_style_controls,
                    enable_quick_style_adjustments,
                    created_at,
                    updated_at
                ) VALUES (
                    :tenant_id,
                    :user_id,
                    :active_persona_id,
                    :default_tone,
                    :default_verbosity,
                    :default_language,
                    :enable_style_adaptation,
                    :adaptation_sensitivity,
                    :enable_persona_memory_filtering,
                    :cross_persona_memory_sharing,
                    :show_persona_selector,
                    :show_style_controls,
                    :enable_quick_style_adjustments,
                    :created_at,
                    :updated_at
                )
                ON CONFLICT (tenant_id, user_id) DO NOTHING
                """
            )
            payload = {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "active_persona_id": preferences.active_persona_id,
                "default_tone": preferences.default_tone.value,
                "default_verbosity": preferences.default_verbosity.value,
                "default_language": preferences.default_language.value,
                "enable_style_adaptation": preferences.enable_style_adaptation,
                "adaptation_sensitivity": preferences.adaptation_sensitivity,
                "enable_persona_memory_filtering": preferences.enable_persona_memory_filtering,
                "cross_persona_memory_sharing": preferences.cross_persona_memory_sharing,
                "show_persona_selector": preferences.show_persona_selector,
                "show_style_controls": preferences.show_style_controls,
                "enable_quick_style_adjustments": preferences.enable_quick_style_adjustments,
                "created_at": self._db_timestamp(preferences.updated_at),
                "updated_at": self._db_timestamp(preferences.updated_at),
            }
            async with self._tenant_session(tenant_id) as session:
                await session.execute(query, payload)
            return True
        except Exception as exc:
            logger.error("Failed to save user preferences: %s", type(exc).__name__)
            raise RuntimeError("persona_preferences_write_failed") from exc



class MockNLPAnalyzer:
    """Mock NLP analyzer for when spaCy/transformers are not available."""

    async def analyze_style(self, text: str) -> Dict[str, Any]:
        """Mock style analysis."""
        word_count = len(text.split())
        has_questions = "?" in text
        has_exclamations = "!" in text
        formal_words = ["please", "thank you", "kindly", "regards"]
        casual_words = ["hey", "yeah", "cool", "awesome", "lol"]

        formality_score = 0.5
        if any(word in text.lower() for word in formal_words):
            formality_score += 0.2
        if any(word in text.lower() for word in casual_words):
            formality_score -= 0.2
        formality_score = max(0.0, min(1.0, formality_score))

        tone = ToneEnum.FRIENDLY
        if formality_score > 0.7:
            tone = ToneEnum.PROFESSIONAL
        elif formality_score < 0.3:
            tone = ToneEnum.CASUAL
        elif has_questions and word_count > 20:
            tone = ToneEnum.TECHNICAL

        return {
            "tone": tone,
            "formality": formality_score,
            "sentiment": 0.1 if has_exclamations else -0.1 if "problem" in text.lower() else 0.0,
            "complexity": min(1.0, word_count / 50.0),
            "emotions": ["curious"] if has_questions else ["neutral"],
        }


_persona_service: Optional[PersonaService] = None


def get_persona_service(db_client: Optional[MultiTenantPostgresClient] = None) -> PersonaService:
    """Get the global persona service instance."""
    global _persona_service
    if _persona_service is None:
        _persona_service = PersonaService(db_client=db_client)
    elif db_client is not None and _persona_service.db_client is not db_client:
        _persona_service = PersonaService(db_client=db_client, nlp_analyzer=_persona_service.nlp_analyzer)
    return _persona_service


def initialize_persona_service(db_client=None, nlp_analyzer=None) -> PersonaService:
    """Initialize the global persona service with dependencies."""
    global _persona_service
    _persona_service = PersonaService(db_client=db_client, nlp_analyzer=nlp_analyzer)
    return _persona_service
