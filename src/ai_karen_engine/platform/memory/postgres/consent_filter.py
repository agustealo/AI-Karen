"""Canonical PostgreSQL consent/validity predicate for all memory-event reads.

NeuroVault records the scoped consent grant at formation time. Revoking that
scope later must immediately suppress every candidate derived from the event,
without deleting the immutable evidence ledger. The same predicate is shared
by all PostgreSQL recall adapters and event-reference expansion.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select, text, true
from sqlalchemy.orm import InstrumentedAttribute

from .ledger_models import ConsentScope, MemoryAssertion, MemoryEvent, ProfileFact


def consent_authorization_lock_id(
    *, tenant_id: str, user_id: str, scope_name: str,
) -> int:
    """Stable signed 64-bit consent-authorization lane ID.

    BEL-09: belief mutation and consent grant/revoke serialize on this one
    canonical key for the exact (tenant, user, scope) lane. Deterministic
    SHA-256 derivation, scoped so unrelated lanes never contend.
    """
    payload = "\\x1f".join((
        "consent-authorization",
        str(tenant_id),
        str(user_id),
        str(scope_name).strip().casefold(),
    )).encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big", signed=True)


async def lock_consent_authorization(
    session, *, tenant_id: uuid.UUID, user_id: uuid.UUID, scope_name: str,
) -> None:
    """Acquire the shared canonical consent-authorization boundary.

    BEL-09 residual: the projector's mutation-time eligibility query reads
    ``ConsentScope`` (via ``recallable_memory_event``), while consent
    management updates or inserts that table independently — including the
    case where no row currently exists. Row locks cannot serialize the
    absent-row insert, so both sides of this boundary take the same
    advisory transaction lock for the exact (tenant, user, scope) lane:

    - the projector, before evaluating evidence eligibility inside the
      locked projection transaction;
    - ``set_consent_scope``, before its read-modify-write of the row;
    - NeuroVault, before checking consent for a durable write or replay.

    Whichever commits first linearizes the authorization decision; the
    other side then observes it. No new consent authority is introduced:
    this is the serialization protocol for the existing one.
    """
    lock_id = consent_authorization_lock_id(
        tenant_id=str(tenant_id), user_id=str(user_id), scope_name=scope_name,
    )
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id},
    )


def memory_event_consent_scope():
    """Canonical event scope expression, including the legacy default."""
    return func.coalesce(
        MemoryEvent.payload["vault"]["consent_scope"].astext,
        "memory.write",
    )


def recallable_memory_event(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | InstrumentedAttribute,
    now: datetime,
):
    """Return tenant/user and current consent restrictions for MemoryEvent.

    An absent scope row means no explicit revocation, as in NeuroVault's
    canonical write-consent policy. Legacy ledger events without a vault
    consent-scope annotation use the canonical memory.write scope. A revoked
    scope is checked at SQL selection time, before candidate ranking and
    LIMIT. Trusted tenant-wide reconciliation may supply the correlated
    MemoryEvent.user_id column; each event still uses its own owner's consent.
    """
    event_consent_scope = memory_event_consent_scope()
    current_consent = (
        select(ConsentScope.is_granted)
        .where(
            ConsentScope.tenant_id == tenant_id,
            ConsentScope.user_id == user_id,
            ConsentScope.scope_name == event_consent_scope,
        )
        .order_by(
            ConsentScope.granted_at.desc(),
            ConsentScope.scope_id.desc(),
        )
        .limit(1)
        .correlate(MemoryEvent)
        .scalar_subquery()
    )
    return and_(
        MemoryEvent.tenant_id == tenant_id,
        MemoryEvent.user_id == user_id,
        MemoryEvent.consent_state == "granted",
        or_(MemoryEvent.valid_from.is_(None), MemoryEvent.valid_from <= now),
        or_(MemoryEvent.valid_to.is_(None), MemoryEvent.valid_to > now),
        func.coalesce(current_consent, true()),
    )


def non_profile_memory_event(*, tenant_id: uuid.UUID, user_id: uuid.UUID):
    """Exclude profile-owned observations from current generic recall.

    Formation owns the signal stamp; legacy projections establish ownership
    through their scoped event relationship, even after supersession.
    Historical event reads deliberately do not apply this predicate.
    """
    profile_projection = (
        select(ProfileFact.fact_id)
        .where(
            ProfileFact.event_id == MemoryEvent.event_id,
            ProfileFact.tenant_id == tenant_id,
            ProfileFact.user_id == user_id,
        )
        .correlate(MemoryEvent)
        .exists()
    )
    return and_(
        func.coalesce(
            MemoryEvent.payload["metadata"]["custom"]["signal_type"].astext,
            "",
        ).notin_(("identity_fact", "profile_fact", "preference")),
        ~profile_projection,
    )


def eligible_assertion_event_join(now: datetime):
    """Canonical assertion↔event eligibility for assertion-keyed reads.

    An assertion is currently usable only when it is granted, inside its
    validity window, and belongs (tenant and user) to its joined event.
    Callers combine this with :func:`recallable_memory_event` so the event's
    own consent scope and validity are enforced at SQL selection time.
    """
    return and_(
        MemoryAssertion.event_id == MemoryEvent.event_id,
        MemoryAssertion.tenant_id == MemoryEvent.tenant_id,
        MemoryAssertion.user_id == MemoryEvent.user_id,
        MemoryAssertion.consent_state == "granted",
        or_(MemoryAssertion.valid_from.is_(None), MemoryAssertion.valid_from <= now),
        or_(MemoryAssertion.valid_to.is_(None), MemoryAssertion.valid_to > now),
    )


__all__ = [
    "recallable_memory_event",
    "non_profile_memory_event",
    "eligible_assertion_event_join",
]
