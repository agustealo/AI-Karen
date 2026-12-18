"""PostgreSQL authority for current custom Expression definitions."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.core.expression.catalog import ScopedExpression
from ai_karen_engine.core.expression.contracts import ExpressionDefinition, MAX_EXPRESSION_VERSION

MAX_DEFINITIONS_PER_SCOPE = 100
_COLUMNS = """tenant_id, scope, user_id, expression_id, version, name, purpose,
              required_capabilities, optional_capabilities, enabled"""
_SCOPE = """tenant_id = CAST(:tenant AS uuid) AND
            (scope = 'workspace' OR (scope = 'personal' AND user_id = CAST(:actor AS uuid)))"""
_OWNER = """tenant_id = CAST(:tenant AS uuid) AND scope = :scope
            AND user_id IS NOT DISTINCT FROM CAST(:owner AS uuid)"""


class ExpressionDefinitionConflict(ValueError):
    """Stale or duplicate definition mutation."""


class ExpressionDefinitionLimit(ValueError):
    """Scope is at capacity."""


def _record(row: Mapping[str, Any]) -> ScopedExpression:
    try:
        return ScopedExpression(
            definition=ExpressionDefinition(
                expression_id=row["expression_id"], version=row["version"],
                name=row["name"], purpose=row["purpose"],
                required_capabilities=tuple(row["required_capabilities"]),
                optional_capabilities=tuple(row["optional_capabilities"]),
            ),
            scope=row["scope"], tenant_id=UUID(str(row["tenant_id"])),
            user_id=UUID(str(row["user_id"])) if row["user_id"] is not None else None,
            enabled=row["enabled"],
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise RuntimeError("Invalid durable Expression definition") from exc


class ExpressionDefinitionRepository:
    """Caller owns the authenticated, scoped transaction and authorization."""

    async def list_visible(
        self, session: AsyncSession, *, tenant_id: UUID, actor_id: UUID,
    ) -> tuple[ScopedExpression, ...]:
        result = await session.execute(text(f"""
            SELECT {_COLUMNS} FROM public.expression_definitions
            WHERE {_SCOPE}
            ORDER BY scope, expression_id
            LIMIT :limit
        """), {"tenant": str(tenant_id), "actor": str(actor_id),
               "limit": 2 * MAX_DEFINITIONS_PER_SCOPE + 1})
        rows = result.mappings().all()
        if len(rows) > 2 * MAX_DEFINITIONS_PER_SCOPE:
            raise RuntimeError("Expression catalog exceeds scoped limit")
        return tuple(_record(row) for row in rows)

    async def put(
        self, session: AsyncSession, *, record: ScopedExpression,
        actor_id: UUID, expected_version: int,
    ) -> ScopedExpression:
        if (
            record.scope not in ("personal", "workspace")
            or record.tenant_id is None
            or (record.scope == "personal" and record.user_id != actor_id)
            or type(expected_version) is not int
            or not 0 <= expected_version < MAX_EXPRESSION_VERSION
            or record.definition.version != expected_version + 1
        ):
            raise ValueError("Invalid scoped Expression mutation")
        definition = record.definition
        params = {
            "tenant": str(record.tenant_id), "scope": record.scope,
            "owner": str(record.user_id) if record.user_id else None,
            "expression_id": definition.expression_id,
            "version": definition.version, "expected": expected_version,
            "name": definition.name, "purpose": definition.purpose,
            "required": json.dumps(definition.required_capabilities),
            "optional": json.dumps(definition.optional_capabilities),
            "enabled": record.enabled,
        }
        if expected_version == 0:
            # Serialize only new definitions within the exact owner scope. Row
            # CAS handles existing records; unrelated scopes do not contend.
            await session.execute(text(
                "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"
            ), {"key": f"expression-definition:{record.tenant_id}:{record.scope}:{record.user_id}"})
            count = (await session.execute(text(f"""
                SELECT count(*) FROM public.expression_definitions WHERE {_OWNER}
            """), params)).scalar_one()
            if count >= MAX_DEFINITIONS_PER_SCOPE:
                raise ExpressionDefinitionLimit("Expression scope limit reached")
            result = await session.execute(text(f"""
                INSERT INTO public.expression_definitions
                    (tenant_id, scope, user_id, expression_id, version, name, purpose,
                     required_capabilities, optional_capabilities, enabled)
                VALUES (CAST(:tenant AS uuid), :scope, CAST(:owner AS uuid),
                        :expression_id, :version, :name, :purpose,
                        CAST(:required AS jsonb), CAST(:optional AS jsonb), :enabled)
                ON CONFLICT DO NOTHING
                RETURNING {_COLUMNS}
            """), params)
        else:
            result = await session.execute(text(f"""
                UPDATE public.expression_definitions
                SET version = :version, name = :name, purpose = :purpose,
                    required_capabilities = CAST(:required AS jsonb),
                    optional_capabilities = CAST(:optional AS jsonb),
                    enabled = :enabled, updated_at = clock_timestamp()
                WHERE {_OWNER} AND expression_id = :expression_id AND version = :expected
                RETURNING {_COLUMNS}
            """), params)
        row = result.mappings().one_or_none()
        if row is None:
            raise ExpressionDefinitionConflict("Expression changed; reload before saving")
        return _record(row)
