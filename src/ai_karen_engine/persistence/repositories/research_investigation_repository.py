"""Canonical tenant-scoped persistence for durable research investigations.

One investigation owns identity and a title; each revision owns one immutable,
bounded evidence snapshot. Persistence only: this repository never executes a
search, calls a provider, or treats cache/browser state as authority.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope


class ResearchInvestigationNotFound(LookupError):
    """No investigation belongs to the authorized tenant and owner."""


class ResearchInvestigationConflict(RuntimeError):
    """A revision or updated-at guard no longer matches."""


_INVESTIGATION_COLUMNS = (
    "id, tenant_id, owner_id, title, query, mode, current_revision, "
    "created_at, updated_at"
)


def _row(row: Any) -> dict[str, Any]:
    return dict(row._mapping)


class ResearchInvestigationRepository:
    async def create(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        title: str,
        query: str,
        mode: str,
        snapshot: dict[str, Any],
        snapshot_bytes: int,
        source_count: int,
        citation_count: int,
        degraded: bool,
        provider: str,
        model: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        investigation_id = uuid4()
        snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False)
        async with async_transaction_scope(str(tenant_id)) as session:
            await session.execute(text("""
                INSERT INTO public.research_investigations
                (id, tenant_id, owner_id, title, query, mode,
                 current_revision, created_at, updated_at)
                VALUES (:id, :tenant, :owner, :title, :query, :mode, 1, :now, :now)
            """), {
                "id": investigation_id, "tenant": tenant_id, "owner": owner_id,
                "title": title, "query": query, "mode": mode, "now": now,
            })
            await session.execute(text("""
                INSERT INTO public.research_investigation_revisions
                (id, investigation_id, tenant_id, owner_id, revision, query, mode,
                 snapshot, snapshot_bytes, source_count, citation_count,
                 degraded, provider, model, created_at)
                VALUES (:id, :investigation, :tenant, :owner, 1, :query, :mode,
                        CAST(:snapshot AS jsonb), :snapshot_bytes, :sources,
                        :citations, :degraded, :provider, :model, :now)
            """), {
                "id": uuid4(), "investigation": investigation_id,
                "tenant": tenant_id, "owner": owner_id, "query": query,
                "mode": mode, "snapshot": snapshot_json,
                "snapshot_bytes": snapshot_bytes, "sources": source_count,
                "citations": citation_count, "degraded": degraded,
                "provider": provider, "model": model, "now": now,
            })
            created = await session.execute(text(
                f"SELECT {_INVESTIGATION_COLUMNS} FROM public.research_investigations "
                "WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner"
            ), {"id": investigation_id, "tenant": tenant_id, "owner": owner_id})
            row = created.first()
        if row is None:
            raise ResearchInvestigationNotFound("Investigation was not persisted")
        result = _row(row)
        result["revision"] = 1
        return result

    async def list_owned(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        search: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        clauses = ["tenant_id = :tenant", "owner_id = :owner"]
        params: dict[str, Any] = {
            "tenant": tenant_id, "owner": owner_id, "limit": limit,
        }
        if search and search.strip():
            clauses.append("(title ILIKE :needle OR query ILIKE :needle)")
            params["needle"] = "%" + search.strip()[:200] + "%"
        async with async_transaction_scope(str(tenant_id)) as session:
            result = await session.execute(text(
                f"SELECT {_INVESTIGATION_COLUMNS} FROM public.research_investigations "
                "WHERE " + " AND ".join(clauses) +
                " ORDER BY updated_at DESC, id DESC LIMIT :limit"
            ), params)
            rows = result.fetchall()
        return [_row(row) for row in rows]

    async def get_owned(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        investigation_id: UUID,
        revision: int | None = None,
    ) -> dict[str, Any] | None:
        async with async_transaction_scope(str(tenant_id)) as session:
            result = await session.execute(text(
                f"SELECT {_INVESTIGATION_COLUMNS} FROM public.research_investigations "
                "WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner"
            ), {"id": investigation_id, "tenant": tenant_id, "owner": owner_id})
            row = result.first()
            if row is None:
                return None
            investigation = _row(row)
            wanted = revision if revision is not None else investigation["current_revision"]
            evidence = await session.execute(text("""
                SELECT revision, query, mode, snapshot, snapshot_bytes,
                       source_count, citation_count, degraded, provider, model, created_at
                FROM public.research_investigation_revisions
                WHERE investigation_id = :id AND tenant_id = :tenant
                  AND owner_id = :owner AND revision = :revision
            """), {
                "id": investigation_id, "tenant": tenant_id, "owner": owner_id,
                "revision": wanted,
            })
            evidence_row = evidence.first()
        if evidence_row is None:
            raise ResearchInvestigationNotFound("Evidence revision not found")
        investigation["evidence"] = _row(evidence_row)
        return investigation

    async def rename_owned(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        investigation_id: UUID,
        title: str,
        expected_updated_at: datetime,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            updated = await session.execute(text("""
                UPDATE public.research_investigations
                SET title = :title, updated_at = :now
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                  AND updated_at = :expected
                RETURNING id, tenant_id, owner_id, title, query, mode,
                          current_revision, created_at, updated_at
            """), {
                "id": investigation_id, "tenant": tenant_id, "owner": owner_id,
                "title": title, "expected": expected_updated_at, "now": now,
            })
            row = updated.first()
            if row is None:
                exists = await session.execute(text("""
                    SELECT 1 FROM public.research_investigations
                    WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                """), {"id": investigation_id, "tenant": tenant_id, "owner": owner_id})
                if exists.first() is None:
                    raise ResearchInvestigationNotFound("Investigation not found")
                raise ResearchInvestigationConflict("Investigation was updated elsewhere")
        return dict(row._mapping)

    async def delete_owned(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        investigation_id: UUID,
    ) -> bool:
        async with async_transaction_scope(str(tenant_id)) as session:
            deleted = await session.execute(text("""
                DELETE FROM public.research_investigations
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                RETURNING id
            """), {"id": investigation_id, "tenant": tenant_id, "owner": owner_id})
            return deleted.first() is not None

    async def add_revision(
        self,
        *,
        tenant_id: UUID,
        owner_id: UUID,
        investigation_id: UUID,
        expected_revision: int,
        query: str,
        mode: str,
        snapshot: dict[str, Any],
        snapshot_bytes: int,
        source_count: int,
        citation_count: int,
        degraded: bool,
        provider: str,
        model: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False)
        async with async_transaction_scope(str(tenant_id)) as session:
            locked = await session.execute(text("""
                SELECT current_revision FROM public.research_investigations
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                FOR UPDATE
            """), {"id": investigation_id, "tenant": tenant_id, "owner": owner_id})
            row = locked.first()
            if row is None:
                raise ResearchInvestigationNotFound("Investigation not found")
            current = int(row._mapping["current_revision"])
            if current != expected_revision:
                raise ResearchInvestigationConflict("Investigation revision changed")
            next_revision = current + 1
            await session.execute(text("""
                INSERT INTO public.research_investigation_revisions
                (id, investigation_id, tenant_id, owner_id, revision, query, mode,
                 snapshot, snapshot_bytes, source_count, citation_count,
                 degraded, provider, model, created_at)
                VALUES (:id, :investigation, :tenant, :owner, :revision, :query,
                        :mode, CAST(:snapshot AS jsonb), :snapshot_bytes, :sources,
                        :citations, :degraded, :provider, :model, :now)
            """), {
                "id": uuid4(), "investigation": investigation_id,
                "tenant": tenant_id, "owner": owner_id,
                "revision": next_revision, "query": query, "mode": mode,
                "snapshot": snapshot_json, "snapshot_bytes": snapshot_bytes,
                "sources": source_count, "citations": citation_count,
                "degraded": degraded, "provider": provider, "model": model,
                "now": now,
            })
            updated = await session.execute(text("""
                UPDATE public.research_investigations
                SET query = :query, mode = :mode, current_revision = :revision,
                    updated_at = :now
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                RETURNING id, tenant_id, owner_id, title, query, mode,
                          current_revision, created_at, updated_at
            """), {
                "id": investigation_id, "tenant": tenant_id, "owner": owner_id,
                "query": query, "mode": mode, "revision": next_revision, "now": now,
            })
            final = updated.first()
        return _row(final)
