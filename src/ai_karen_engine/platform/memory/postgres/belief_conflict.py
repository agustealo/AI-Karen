"""Governed belief-conflict lifecycle helpers for PostgreSQL projections.

This module materializes the durable side of the existing pure belief policy
(`core/memory/belief_resolution.py`). It never decides whether evidence is
eligible — NeuroVault and the formation evaluator retain that authority — and
it never invents provenance: every conflict row is bound to actual committed
assertion rows read inside the projector's transaction.

Identity contract (KPERSONAL-01H Correction B):

- The conflict identity covers canonical scope, predicate slot and the exact
  competing VALUE SET. Distinct competing evidence therefore produces distinct
  rows, and no competing assertion is ever suppressed by slot uniqueness.
- Replaying the same committed evidence is idempotent: the writer appends a
  competing assertion only when its assertion identity is not already listed,
  and never reopens a resolved conflict.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import select

from .consent_filter import eligible_assertion_event_join, recallable_memory_event
from .ledger_models import ContradictionEvent, MemoryAssertion, MemoryEvent, ProfileFact, ProjectionStatus

PROFILE_PROJECTION_STORE = "profile_fact"

# Resolution-claim marker written into resolution_note while a governed
# belief-mutating resolution is in flight (see conflict_service). Readers
# must never present claim internals as a resolution decision.
CLAIM_NOTE_PREFIX = "__claim__:"

# A durable claim older than this is a candidate for interruption recovery.
# The age alone proves nothing about whether the mutation occurred: recovery
# (belief_recovery.recover_interrupted_resolution_claims) must inspect the
# durable canonical outcomes before finalizing or releasing. A generous
# threshold keeps recovery from racing a slow-but-live resolution.
CLAIM_STALENESS_THRESHOLD_SECONDS = 300.0

# Durable claim lifecycle phases, advanced transactionally by the conflict
# service. They are observability hints for recovery; the recovery decision
# always inspects canonical facts first (an expired claim is not proof the
# mutation never occurred, and a recorded phase is not proof that it did).
CLAIM_PHASE_CLAIMED = "claimed"
CLAIM_PHASE_EVIDENCE_PERSISTED = "evidence_persisted"
CLAIM_PHASE_PROJECTION_COMMITTED = "projection_committed"


class BeliefMutationRejected(Exception):
    """A guarded belief mutation was rejected BEFORE any mutation occurred.

    Raised by the canonical projector inside the locked projection lane when
    a conflict-resolution mutation guard fails its compare-and-set check
    (stale expected revision, lost claim, closed conflict, scope mismatch).
    The projection transaction rolls back untouched: no fact changes, no
    conflict closure, no receipt. This is the primary concurrency
    protection; post-mutation verification remains a secondary proof.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def encode_resolution_claim(payload: dict[str, Any]) -> str:
    """Encode one durable resolution-claim payload into the note field.

    The claim is the existing authority's in-band state: the same
    contradiction_event row, no parallel store, no schema extension. The
    payload is compact JSON with sorted keys for deterministic parsing.
    """
    serialized = json.dumps(dict(payload or {}), sort_keys=True, separators=(",", ":"))
    return CLAIM_NOTE_PREFIX + serialized


def parse_resolution_claim(note: str | None) -> dict[str, Any] | None:
    """Parse a durable resolution claim from a conflict row's note.

    Returns ``None`` when the note is not a claim. Legacy claims written as a
    bare token (``__claim__:<token>``) are still recognized so rows written
    before the structured encoding remain recoverable; they carry no
    payload, so recovery treats them as inspect-and-release claims.
    """
    text = str(note or "")
    if not text.startswith(CLAIM_NOTE_PREFIX):
        return None
    raw = text[len(CLAIM_NOTE_PREFIX):]
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        if raw.strip():
            return {"token": raw.strip(), "legacy": True}
        return None
    if not isinstance(payload, dict) or not payload.get("token"):
        return None
    return payload


def claim_age_seconds(claim: dict[str, Any] | None, *, now: datetime | None = None) -> float | None:
    """Age of a claim in seconds, or ``None`` when unknowable.

    An unparseable or missing ``claimed_at`` is not treated as fresh: callers
    combine this with CLAIM_STALENESS_THRESHOLD_SECONDS and let recovery's
    canonical-outcome inspection decide, never the timestamp alone.
    """
    if not isinstance(claim, dict):
        return None
    try:
        claimed_at = datetime.fromisoformat(str(claim["claimed_at"]))
    except (KeyError, TypeError, ValueError):
        return None
    reference = now or datetime.utcnow()
    return max(0.0, (reference - claimed_at).total_seconds())

STATUS_COMPLETED = "completed"
STATUS_CONFLICT_RECORDED = "conflict_recorded"
STATUS_QUARANTINED_UNCERTAIN = "quarantined_uncertain"
STATUS_PENDING = "pending"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
# Terminal outcome of a claim-bound governed correction whose guarded
# projection was refused (stale revision, lost claim, revoked evidence) or
# whose resolution was rejected before mutation. The immutable evidence
# ledger row stays intact; only promotion eligibility is terminal. This
# keeps a rejected or stale correction from ever becoming generically
# promotable through the ordinary pending-replay path (BEL-07/08).
STATUS_RESOLUTION_REJECTED = "resolution_rejected"


def _normalize_slot_qualifiers(slot_qualifiers: dict[str, Any] | None) -> dict[str, str]:
    """Casefold and strip access-scope noise from conflict slot identity.

    "user" and "global" are access-scope annotations, not semantic scope;
    they must never partition conflict identity or slot-close matching.
    """
    return {
        str(key).strip().casefold(): str(value).strip().casefold()
        for key, value in sorted(dict(slot_qualifiers or {}).items())
        if str(value).strip()
        and str(value).strip().casefold() not in {"user", "global"}
    }


def belief_conflict_identity(
    *,
    tenant_id: str,
    user_id: str,
    category: str,
    attribute: str,
    slot_qualifiers: dict[str, str],
    cardinality: str,
    competing_values: Iterable[str],
) -> str:
    """Hashed idempotent identity of one competing-evidence relationship.

    Values are casefolded and sorted so the identity covers the relationship,
    not one arrival order. Distinct relationships (new competing values) are
    distinct identities; a repeated identical assertion maps to the same
    identity and is deduplicated without discarding its attribution.
    """
    identity = {
        "tenant_id": str(tenant_id),
        "user_id": str(user_id),
        "category": str(category).strip().casefold(),
        "attribute": str(attribute).strip().casefold(),
        "slot_qualifiers": _normalize_slot_qualifiers(slot_qualifiers),
        "cardinality": str(cardinality).strip().casefold(),
        "competing_values": sorted(
            str(value).strip().casefold() for value in competing_values if str(value).strip()
        ),
    }
    serialized = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


async def record_belief_conflict(
    session: Any,
    *,
    tenant_uuid: uuid.UUID,
    user_uuid: uuid.UUID,
    event_uuid: uuid.UUID,
    incoming_assertion_id: uuid.UUID,
    incoming_value: str,
    incoming_text: str,
    incoming_confidence: float,
    category: str,
    attribute: str,
    slot_qualifiers: dict[str, str],
    cardinality: str,
    conflict_reason: str,
    active_fact: ProfileFact | None,
) -> bool:
    """Record one attributable unresolved belief conflict, idempotently.

    Must run inside the projector's locked profile-lane transaction. The
    immutable provenance snapshot is read from committed ledger rows in this
    same transaction; caller metadata can never manufacture conflict authority.
    """
    active_event_uuid = (
        uuid.UUID(str(active_fact.event_id)) if active_fact is not None else None
    )
    incoming_row = (
        await session.execute(
            select(MemoryAssertion)
            .where(MemoryAssertion.assertion_id == incoming_assertion_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    # Fail closed: without the committed incoming assertion row there is no
    # attributable provenance. The pending projection status records the gap.
    if incoming_row is None:
        await record_profile_projection_status(
            session,
            event_uuid=event_uuid,
            status=STATUS_FAILED,
            last_error="conflict_missing_incoming_assertion",
        )
        return False

    source_event_row = (
        await session.execute(
            select(MemoryEvent).where(MemoryEvent.event_id == event_uuid).limit(1)
        )
    ).scalar_one_or_none()

    competing: list[dict[str, Any]] = [
        {
            "role": "incoming",
            "assertion_id": str(incoming_row.assertion_id),
            "event_id": str(event_uuid),
            "value": incoming_value,
            "text": incoming_row.content,
            "source_type": (
                source_event_row.source_type if source_event_row is not None else None
            ),
            "source_ref": (
                source_event_row.source_ref if source_event_row is not None else None
            ),
            "confidence": float(incoming_row.confidence or 0.0),
        }
    ]
    values = [incoming_value]

    if active_fact is not None:
        active_assertion_row = (
            await session.execute(
                select(MemoryAssertion)
                .where(MemoryAssertion.event_id == active_event_uuid)
                .order_by(MemoryAssertion.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if active_assertion_row is None:
            # Legacy projection row without canonical assertion provenance:
            # cannot manufacture attribution. Recorded as a pending failure.
            await record_profile_projection_status(
                session,
                event_uuid=event_uuid,
                status=STATUS_FAILED,
                last_error="conflict_missing_active_assertion",
            )
            return False
        active_event_row = (
            await session.execute(
                select(MemoryEvent).where(MemoryEvent.event_id == active_event_uuid).limit(1)
            )
        ).scalar_one_or_none()
        competing.append({
            "role": "active_belief",
            "assertion_id": str(active_assertion_row.assertion_id),
            "event_id": str(active_event_uuid),
            "value": str((active_fact.value or {}).get("value")),
            "text": active_assertion_row.content,
            "source_type": (
                active_event_row.source_type if active_event_row is not None else None
            ),
            "source_ref": (
                active_event_row.source_ref if active_event_row is not None else None
            ),
            "confidence": float(active_assertion_row.confidence or 0.0),
        })
        values.append(str((active_fact.value or {}).get("value")))

    conflict_key = belief_conflict_identity(
        tenant_id=str(tenant_uuid),
        user_id=str(user_uuid),
        category=category,
        attribute=attribute,
        slot_qualifiers=slot_qualifiers,
        cardinality=cardinality,
        competing_values=values,
    )

    existing = (
        await session.execute(
            select(ContradictionEvent)
            .where(ContradictionEvent.conflict_key == conflict_key)
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        # Idempotent identity. A resolved relationship is never reopened by a
        # replay; an open relationship appends newly observed assertions
        # (attributed) without discarding the original provenance.
        if existing.resolution_status == "open":
            listed_ids = {
                str(item.get("assertion_id"))
                for item in (existing.competing_assertions or [])
                if isinstance(item, dict) and item.get("assertion_id")
            }
            if str(incoming_row.assertion_id) not in listed_ids:
                existing.competing_assertions = [
                    *(existing.competing_assertions or []),
                    competing[0],
                ]
            existing.active_assertion_id = (
                uuid.UUID(str(competing[-1]["assertion_id"]))
                if competing[-1].get("role") == "active_belief"
                else existing.active_assertion_id
            )
            existing.active_event_id = active_event_uuid or existing.active_event_id
            await record_profile_projection_status(
                session, event_uuid=event_uuid, status=STATUS_CONFLICT_RECORDED,
            )
            return True
        await record_profile_projection_status(
            session, event_uuid=event_uuid, status=STATUS_CONFLICT_RECORDED,
            last_error="conflict_relationship_already_resolved",
        )
        return True

    session.add(ContradictionEvent(
        event_id=event_uuid,
        source_assertion_id=incoming_row.assertion_id,
        target_assertion_id=(
            uuid.UUID(str(competing[-1]["assertion_id"]))
            if competing[-1].get("role") == "active_belief"
            else incoming_row.assertion_id
        ),
        resolution_status="open",
        tenant_id=tenant_uuid,
        user_id=user_uuid,
        category=category,
        attribute=attribute,
        conflict_key=conflict_key,
        conflict_reason=conflict_reason,
        cardinality=cardinality,
        slot_qualifiers=_normalize_slot_qualifiers(slot_qualifiers),
        competing_assertions=competing,
        active_assertion_id=(
            uuid.UUID(str(competing[-1]["assertion_id"]))
            if competing[-1].get("role") == "active_belief"
            else None
        ),
        active_event_id=active_event_uuid,
    ))
    await record_profile_projection_status(
        session, event_uuid=event_uuid, status=STATUS_CONFLICT_RECORDED,
    )
    return True


async def close_conflicts_for_slot(
    session: Any,
    *,
    tenant_uuid: uuid.UUID,
    user_uuid: uuid.UUID,
    category: str,
    attribute: str,
    slot_qualifiers: dict[str, str],
    cardinality: str | None,
    resolution_decision: str,
    resolution_event_uuid: uuid.UUID | None,
    resolved_by: str | None = None,
    resolution_note: str | None = None,
) -> int:
    """Resolve open conflicts for one belief slot after an authoritative update.

    A trusted correction or a governed resolution supersedes the disagreement
    the open rows described. Evidence rows remain immutable in the ledger;
    only the lifecycle state of the conflict records advances.
    """
    stmt = select(ContradictionEvent).where(
        ContradictionEvent.tenant_id == tenant_uuid,
        ContradictionEvent.user_id == user_uuid,
        ContradictionEvent.category == category,
        ContradictionEvent.attribute == attribute,
        ContradictionEvent.resolution_status.in_(("open", "deferred")),
    ).with_for_update()
    rows = (await session.execute(stmt)).scalars().all()

    normalized_slot = _normalize_slot_qualifiers(slot_qualifiers)
    closed = 0
    now = datetime.utcnow()
    for row in rows:
        row_slot = _normalize_slot_qualifiers(row.slot_qualifiers)
        if row_slot != normalized_slot:
            continue
        if cardinality is not None and row.cardinality not in (None, cardinality):
            continue
        row.resolution_status = "resolved"
        row.resolution_decision = resolution_decision
        row.resolved_at = now
        row.resolution_source_event_id = resolution_event_uuid
        row.resolved_by = resolved_by
        if resolution_note:
            row.resolution_note = resolution_note
        closed += 1
    return closed


async def record_profile_projection_status(
    session: Any,
    *,
    event_uuid: uuid.UUID,
    status: str,
    last_error: str | None = None,
) -> None:
    """Persist the durable relational-lane projection state for one event.

    Distinguishes evidence persisted but not yet projected (pending), belief
    active (completed), unresolved conflict recorded, uncertain quarantine,
    and failed lanes. Retries upsert the same (event, store) identity.
    """
    row = (
        await session.execute(
            select(ProjectionStatus)
            .where(
                ProjectionStatus.event_id == event_uuid,
                ProjectionStatus.target_store == PROFILE_PROJECTION_STORE,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    now = datetime.utcnow()
    if row is None:
        session.add(ProjectionStatus(
            event_id=event_uuid,
            target_store=PROFILE_PROJECTION_STORE,
            status=status,
            retry_count=0,
            last_error=last_error,
        ))
        return
    row.status = status
    row.last_error = last_error
    row.updated_at = now
    if status == STATUS_FAILED:
        row.retry_count = int(row.retry_count or 0) + 1


async def open_conflict_values_for_attribute(
    session: Any,
    *,
    tenant_uuid: uuid.UUID,
    user_uuid: uuid.UUID,
    attributes: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Return open/deferred conflicts grouped by attribute, with real values.

    Consumer-facing shape: each entry carries the durable conflict identity,
    attributable competing values (never opaque identifiers alone), and the
    permitted resolution options for its cardinality.
    """
    if not attributes:
        return {}
    stmt = select(ContradictionEvent).where(
        ContradictionEvent.tenant_id == tenant_uuid,
        ContradictionEvent.user_id == user_uuid,
        ContradictionEvent.attribute.in_(attributes),
        ContradictionEvent.resolution_status.in_(("open", "deferred")),
    ).order_by(ContradictionEvent.created_at.desc())
    rows = (await session.execute(stmt)).scalars().all()
    eligible_items = await eligible_competing_items(session, rows)
    active_fact_ids = await active_fact_ids_for_conflicts(session, rows)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        items = eligible_items.get(str(row.contradiction_id)) or []
        if not items:
            # Every competing assertion was revoked, expired or deleted:
            # the snapshot must not surface their values to any consumer.
            continue
        grouped.setdefault(row.attribute, []).append(_conflict_consumer_payload(
            row,
            competing_items=items,
            active_fact_id=active_fact_ids.get(str(row.contradiction_id)),
        ))
    return grouped


async def eligible_competing_items(
    session: Any,
    rows: Iterable[ContradictionEvent],
) -> dict[str, list[dict[str, Any]]]:
    """Filter competing-assertion snapshots by current consent/validity.

    The snapshot stored on the conflict row is provenance captured at
    conflict-recording time. A later consent revocation, assertion expiry
    or event deletion must suppress that assertion's value from every
    reader, so eligibility is re-evaluated against the canonical ledger
    (consented, currently valid assertion joined to a recallable event)
    on each read. Items without a parseable assertion identity, and rows
    without an owning tenant/user, fail closed.
    """
    materialized = list(rows)
    assertion_ids_by_owner: dict[tuple[uuid.UUID, uuid.UUID], set[uuid.UUID]] = {}
    for row in materialized:
        if row.tenant_id is None or row.user_id is None:
            continue
        owner = (uuid.UUID(str(row.tenant_id)), uuid.UUID(str(row.user_id)))
        for item in row.competing_assertions or []:
            if not isinstance(item, dict) or not item.get("assertion_id"):
                continue
            try:
                assertion_uuid = uuid.UUID(str(item["assertion_id"]))
            except (TypeError, ValueError):
                continue
            assertion_ids_by_owner.setdefault(owner, set()).add(assertion_uuid)

    eligible_by_owner: dict[tuple[uuid.UUID, uuid.UUID], set[uuid.UUID]] = {}
    now = datetime.utcnow()
    for (tenant_uuid, user_uuid), assertion_ids in assertion_ids_by_owner.items():
        if not assertion_ids:
            continue
        eligible = (
            await session.execute(
                select(MemoryAssertion.assertion_id)
                .join(MemoryEvent, eligible_assertion_event_join(now))
                .where(
                    MemoryAssertion.assertion_id.in_(sorted(assertion_ids, key=str)),
                    recallable_memory_event(
                        tenant_id=tenant_uuid, user_id=user_uuid, now=now,
                    ),
                )
            )
        ).scalars().all()
        eligible_by_owner[(tenant_uuid, user_uuid)] = {
            uuid.UUID(str(value)) for value in eligible
        }

    filtered: dict[str, list[dict[str, Any]]] = {}
    for row in materialized:
        if row.tenant_id is None or row.user_id is None:
            filtered[str(row.contradiction_id)] = []
            continue
        eligible_ids = eligible_by_owner.get(
            (uuid.UUID(str(row.tenant_id)), uuid.UUID(str(row.user_id))), set(),
        )
        items: list[dict[str, Any]] = []
        for item in row.competing_assertions or []:
            if not isinstance(item, dict):
                continue
            try:
                assertion_uuid = uuid.UUID(str(item.get("assertion_id")))
            except (TypeError, ValueError):
                continue
            if assertion_uuid in eligible_ids:
                items.append(item)
        filtered[str(row.contradiction_id)] = items
    return filtered


async def active_fact_ids_for_conflicts(
    session: Any,
    rows: Iterable[ContradictionEvent],
) -> dict[str, str | None]:
    """Resolve the current active ProfileFact revision for each conflict.

    Consumers need the actual revision to pass as ``expected_active_fact_id``;
    the conflict row only records the active *event* provenance. The lookup
    binds tenant, user and that event and returns the currently valid fact
    (``valid_to IS NULL``), or ``None`` when no current fact backs the event.
    """
    materialized = list(rows)
    wanted: dict[tuple[uuid.UUID, uuid.UUID], set[uuid.UUID]] = {}
    for row in materialized:
        if (
            row.tenant_id is None or row.user_id is None
            or row.active_event_id is None
        ):
            continue
        owner = (uuid.UUID(str(row.tenant_id)), uuid.UUID(str(row.user_id)))
        wanted.setdefault(owner, set()).add(uuid.UUID(str(row.active_event_id)))

    fact_by_owner_event: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], str] = {}
    for (tenant_uuid, user_uuid), event_ids in wanted.items():
        facts = (
            await session.execute(
                select(ProfileFact.event_id, ProfileFact.fact_id)
                .where(
                    ProfileFact.tenant_id == tenant_uuid,
                    ProfileFact.user_id == user_uuid,
                    ProfileFact.event_id.in_(sorted(event_ids, key=str)),
                    ProfileFact.valid_to.is_(None),
                )
            )
        ).all()
        for event_id, fact_id in facts:
            fact_by_owner_event[(tenant_uuid, user_uuid, uuid.UUID(str(event_id)))] = str(fact_id)

    resolved: dict[str, str | None] = {}
    for row in materialized:
        fact_id: str | None = None
        if (
            row.tenant_id is not None and row.user_id is not None
            and row.active_event_id is not None
        ):
            fact_id = fact_by_owner_event.get((
                uuid.UUID(str(row.tenant_id)),
                uuid.UUID(str(row.user_id)),
                uuid.UUID(str(row.active_event_id)),
            ))
        resolved[str(row.contradiction_id)] = fact_id
    return resolved


def permitted_resolution_options(cardinality: str | None) -> list[str]:
    """Resolution options allowed for one conflict's semantic cardinality."""
    # "keep_selected_members" is deliberately NOT permitted: no verified
    # path exists that proves excluded set members left the belief, so the
    # decision stays unavailable instead of simulating a durable outcome.
    return [
        "confirm_incoming", "retain_existing", "reject_incoming",
        "correct_to", "defer",
    ]


def _conflict_consumer_payload(
    row: ContradictionEvent,
    *,
    competing_items: Iterable[dict[str, Any]] | None = None,
    active_fact_id: str | None = None,
) -> dict[str, Any]:
    """Consumer payload for one conflict row.

    ``competing_items`` must come from :func:`eligible_competing_items` so
    revoked/expired/deleted evidence never leaks through the snapshot.
    ``active_fact_id`` exposes the current belief revision consumers must
    bind as ``expected_active_fact_id`` when resolving.
    """
    values: list[dict[str, Any]] = []
    items = row.competing_assertions if competing_items is None else competing_items
    for item in items or []:
        if not isinstance(item, dict):
            continue
        values.append({
            "role": item.get("role"),
            "assertion_id": item.get("assertion_id"),
            "event_id": item.get("event_id"),
            "value": item.get("value"),
            "text": item.get("text"),
            "source_type": item.get("source_type"),
        })
    claimed = str(row.resolution_note or "").startswith(CLAIM_NOTE_PREFIX)
    return {
        "contradiction_id": str(row.contradiction_id),
        "attribute": row.attribute,
        "category": row.category,
        "cardinality": row.cardinality,
        "conflict_reason": row.conflict_reason,
        "resolution_status": row.resolution_status,
        "resolution_decision": None if claimed else row.resolution_decision,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        "resolved_by": row.resolved_by,
        "active_event_id": str(row.active_event_id) if row.active_event_id else None,
        "active_fact_id": active_fact_id,
        "competing_values": values,
        "permitted_resolutions": permitted_resolution_options(row.cardinality),
    }


__all__ = [
    "CLAIM_NOTE_PREFIX",
    "CLAIM_STALENESS_THRESHOLD_SECONDS",
    "CLAIM_PHASE_CLAIMED",
    "CLAIM_PHASE_EVIDENCE_PERSISTED",
    "CLAIM_PHASE_PROJECTION_COMMITTED",
    "BeliefMutationRejected",
    "encode_resolution_claim",
    "parse_resolution_claim",
    "claim_age_seconds",
    "PROFILE_PROJECTION_STORE",
    "STATUS_COMPLETED",
    "STATUS_CONFLICT_RECORDED",
    "STATUS_QUARANTINED_UNCERTAIN",
    "STATUS_PENDING",
    "STATUS_FAILED",
    "STATUS_SKIPPED",
    "STATUS_RESOLUTION_REJECTED",
    "belief_conflict_identity",
    "record_belief_conflict",
    "close_conflicts_for_slot",
    "record_profile_projection_status",
    "open_conflict_values_for_attribute",
    "eligible_competing_items",
    "active_fact_ids_for_conflicts",
    "permitted_resolution_options",
    "_conflict_consumer_payload",
]
