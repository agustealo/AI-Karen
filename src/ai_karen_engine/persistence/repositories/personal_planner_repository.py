"""Canonical tenant-scoped persistence for personal commitments.

Never executes agents, schedules jobs, or forms memories. Routes and runtime
must pass authenticated owner and tenant identities, never model-supplied ones.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text

from ai_karen_engine.core.planner.contracts import (
    CommitmentMutation,
    PersonalCommitment,
    PersistedCommitmentReceipt,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope


class PlannerConflictError(RuntimeError):
    """A revision or idempotency key conflicts with an existing mutation."""


class PlannerNotFoundError(LookupError):
    """No commitment belongs to the authorized tenant and user."""


_COLUMNS = """id, tenant_id, owner_id, project_id, title, description, status,
priority, due_at, timezone, revision, created_at, updated_at"""

# Interactive reads stay small; composed projections (the unified agenda) must
# be able to retrieve a whole due range before presenting it as complete. The
# bound is explicit and still fails closed above it.
DEFAULT_PLANNER_READ_LIMIT = 20
MAX_PLANNER_READ_LIMIT = 200


def _fingerprint(operation: str, fields: dict[str, object]) -> str:
    encoded = json.dumps({"operation": operation, "fields": fields}, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class PersonalPlannerRepository:
    async def list_owned(self, *, tenant_id: UUID, owner_id: UUID, limit: int = DEFAULT_PLANNER_READ_LIMIT,
                         due_range: tuple[datetime, datetime] | None = None,
                         due_before: datetime | None = None,
                         undated: bool = False,
                         statuses: list[str] | None = None) -> list[PersonalCommitment]:
        """Read bounded canonical commitments, never across ownership scopes."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= MAX_PLANNER_READ_LIMIT
        ):
            raise ValueError(
                f"Planner read limit must be between 1 and {MAX_PLANNER_READ_LIMIT}"
            )
        # Validate the window before touching storage so callers always get a
        # deterministic contract error, never an empty-looking result.
        predicates = sum(
            1 for item in (due_range, due_before) if item is not None
        ) + (1 if undated else 0)
        if predicates > 1:
            raise ValueError("Planner due predicates are mutually exclusive")
        known_statuses = {"todo", "in_progress", "completed", "cancelled"}
        normalized_statuses: list[str] = []
        if statuses is not None:
            normalized_statuses = [str(item).strip() for item in statuses]
            if (
                not normalized_statuses
                or len(set(normalized_statuses)) != len(normalized_statuses)
                or not set(normalized_statuses) <= known_statuses
            ):
                raise ValueError("Invalid planner status filter")
        params = {"tenant": tenant_id, "owner": owner_id, "limit": limit}
        clauses: list[str] = []
        if due_range:
            start, end = due_range
            if start.utcoffset() is None or end.utcoffset() is None or start >= end:
                raise ValueError("Invalid planner date range")
            clauses.append("AND due_at >= :start AND due_at < :end")
            params.update(start=start, end=end)
        if due_before is not None:
            if due_before.utcoffset() is None:
                raise ValueError("Invalid planner date range")
            clauses.append("AND due_at < :before")
            params.update(before=due_before)
        if undated:
            clauses.append("AND due_at IS NULL")
        if normalized_statuses:
            names = []
            for index, status in enumerate(normalized_statuses):
                key = f"status_{index}"
                names.append(f":{key}")
                params[key] = status
            clauses.append(f"AND status IN ({', '.join(names)})")
        where_extra = (" " + " ".join(clauses)) if clauses else ""
        async with async_transaction_scope(str(tenant_id)) as session:
            result = await session.execute(
                text(f"""SELECT {_COLUMNS} FROM public.personal_planner_commitments
                            WHERE tenant_id=:tenant AND owner_id=:owner {where_extra}
                            ORDER BY updated_at DESC, id DESC LIMIT :limit"""),
                params,
            )
            return [PersonalCommitment.model_validate(dict(row)) for row in result.mappings().all()]

    async def get(self, *, tenant_id: UUID, owner_id: UUID, commitment_id: UUID) -> PersonalCommitment:
        async with async_transaction_scope(str(tenant_id)) as session:
            row = (await session.execute(
                text(f"""SELECT {_COLUMNS} FROM public.personal_planner_commitments
                            WHERE id=:id AND tenant_id=:tenant AND owner_id=:owner"""),
                {"id": commitment_id, "tenant": tenant_id, "owner": owner_id},
            )).mappings().first()
            if row is None:
                raise PlannerNotFoundError("Commitment unavailable")
            return PersonalCommitment.model_validate(dict(row))

    async def create(
        self, *, tenant_id: UUID, owner_id: UUID, title: str, timezone: str,
        idempotency_key: UUID, correlation_id: str,
    ) -> tuple[PersonalCommitment, PersistedCommitmentReceipt]:
        # Validate input before accessing storage.
        from datetime import datetime, timezone as utc_timezone
        now = datetime.now(utc_timezone.utc)
        draft = PersonalCommitment(
            id=uuid4(), tenant_id=tenant_id, owner_id=owner_id, title=title,
            timezone=timezone, revision=1, created_at=now, updated_at=now,
        )
        if not correlation_id or len(correlation_id) > 128:
            raise ValueError("Valid correlation_id required")
        fingerprint = _fingerprint("create", {"title": draft.title, "timezone": draft.timezone})
        async with async_transaction_scope(str(tenant_id)) as session:
            await session.execute(text("""
                SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))
            """), {"scope": f"planner:{tenant_id}:{owner_id}:{idempotency_key}"})
            existing = (await session.execute(text("""
                SELECT commitment_id, revision, correlation_id, persisted_at, request_fingerprint, result_snapshot
                FROM public.personal_planner_mutation_receipts
                WHERE tenant_id=:tenant AND owner_id=:owner AND idempotency_key=:key
            """), {"tenant": tenant_id, "owner": owner_id, "key": idempotency_key})).mappings().first()
            if existing is not None:
                if existing["request_fingerprint"] != fingerprint:
                    raise PlannerConflictError("Idempotency key reused with different request")
                saved = PersonalCommitment.model_validate(existing["result_snapshot"])
                return saved, PersistedCommitmentReceipt(
                    commitment_id=existing["commitment_id"], tenant_id=tenant_id,
                    revision=existing["revision"], idempotency_key=idempotency_key,
                    persisted_at=existing["persisted_at"], correlation_id=existing["correlation_id"],
                )
            await session.execute(text("""
                INSERT INTO public.personal_planner_commitments
                (id, tenant_id, owner_id, title, timezone, revision, created_at, updated_at)
                VALUES (:id, :tenant, :owner, :title, :timezone, 1, :created, :updated)
            """), {
                "id": draft.id, "tenant": tenant_id, "owner": owner_id,
                "title": draft.title, "timezone": draft.timezone,
                "created": now, "updated": now,
            })
            await session.execute(text("""
                INSERT INTO public.personal_planner_mutation_receipts
                (tenant_id, owner_id, idempotency_key, operation, request_fingerprint, commitment_id, result_snapshot, revision, correlation_id, persisted_at)
                VALUES (:tenant, :owner, :key, 'create', :fingerprint, :id, CAST(:snapshot AS jsonb), 1, :correlation, :persisted_at)
            """), {
                "tenant": tenant_id, "owner": owner_id, "key": idempotency_key,
                "id": draft.id, "fingerprint": fingerprint, "snapshot": draft.model_dump_json(), "correlation": correlation_id,
                "persisted_at": now,
            })
        return draft, PersistedCommitmentReceipt(
            commitment_id=draft.id, tenant_id=tenant_id, revision=1,
            idempotency_key=idempotency_key, persisted_at=now,
            correlation_id=correlation_id,
        )

    async def update(
        self, *, tenant_id: UUID, owner_id: UUID, commitment_id: UUID,
        mutation: CommitmentMutation, correlation_id: str,
    ) -> tuple[PersonalCommitment, PersistedCommitmentReceipt]:
        if mutation.expected_revision is None:
            raise ValueError("Update requires expected_revision")
        if not correlation_id or len(correlation_id) > 128:
            raise ValueError("Valid correlation_id required")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        changes = {
            "title": mutation.title, "description": mutation.description,
            "status": mutation.status.value if mutation.status is not None else None,
            "due_at": mutation.due_at,
        }
        # Keep unchanged columns untouched, and require at least one change.
        updates = {key: value for key, value in changes.items() if value is not None}
        fingerprint = _fingerprint("update", {"id": str(commitment_id), "revision": mutation.expected_revision, "changes": updates})
        if not updates:
            raise ValueError("At least one planner field must change")
        async with async_transaction_scope(str(tenant_id)) as session:
            await session.execute(text("""
                SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))
            """), {"scope": f"planner:{tenant_id}:{owner_id}:{mutation.idempotency_key}"})
            already = (await session.execute(text("""
                SELECT commitment_id, request_fingerprint, result_snapshot, revision, persisted_at, correlation_id
                FROM public.personal_planner_mutation_receipts
                WHERE tenant_id=:tenant AND owner_id=:owner AND idempotency_key=:key
            """), {"tenant": tenant_id, "owner": owner_id, "key": mutation.idempotency_key})).mappings().first()
            if already is not None:
                if already["request_fingerprint"] != fingerprint or already["commitment_id"] != commitment_id:
                    raise PlannerConflictError("Idempotency key reused with different mutation")
                return PersonalCommitment.model_validate(already["result_snapshot"]), PersistedCommitmentReceipt(
                    commitment_id=commitment_id, tenant_id=tenant_id, revision=already["revision"],
                    idempotency_key=mutation.idempotency_key, persisted_at=already["persisted_at"],
                    correlation_id=already["correlation_id"],
                )
            bind = {
                "id": commitment_id, "tenant": tenant_id, "owner": owner_id,
                "expected": mutation.expected_revision, "updated": now, **updates,
            }
            set_clause = ", ".join(f"{name}=:{name}" for name in updates)
            result = await session.execute(text(f"""
                UPDATE public.personal_planner_commitments
                SET {set_clause}, revision=revision+1, updated_at=:updated
                WHERE id=:id AND tenant_id=:tenant AND owner_id=:owner
                AND revision=:expected
                RETURNING {_COLUMNS}
            """), bind)
            row = result.mappings().first()
            if row is None:
                raise PlannerConflictError("Commitment unavailable or revision changed")
            await session.execute(text("""
                INSERT INTO public.personal_planner_mutation_receipts
                (tenant_id, owner_id, idempotency_key, operation, request_fingerprint, commitment_id, result_snapshot, revision, correlation_id, persisted_at)
                VALUES (:tenant, :owner, :key, 'update', :fingerprint, :id, CAST(:snapshot AS jsonb), :revision, :correlation, :persisted_at)
            """), {
                "tenant": tenant_id, "owner": owner_id,
                "key": mutation.idempotency_key, "id": commitment_id,
                "revision": row["revision"], "fingerprint": fingerprint,
                "snapshot": PersonalCommitment.model_validate(dict(row)).model_dump_json(),
                "correlation": correlation_id, "persisted_at": now,
            })
            return PersonalCommitment.model_validate(dict(row)), PersistedCommitmentReceipt(
                commitment_id=commitment_id, tenant_id=tenant_id, revision=row["revision"],
                idempotency_key=mutation.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
