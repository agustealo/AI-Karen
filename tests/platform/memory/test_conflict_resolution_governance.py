"""Unit governance proofs for governed belief-conflict resolution.

Covers the BEL hardening of PostgresBeliefConflictService without a live
database: slot-bound expected-revision checks (BEL-04), promoted-fact
postcondition verification incl. the missing-fact guard (BEL-02),
conflict-bound correction entries (BEL-03), claim exclusivity (BEL-01),
unavailable set-member decision (BEL-05) and claim masking in consumer
payloads (BEL-06 surface).
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from ai_karen_engine.platform.memory.postgres import conflict_service as service_module
from ai_karen_engine.platform.memory.postgres.belief_conflict import (
    BeliefMutationRejected,
    _conflict_consumer_payload,
    claim_age_seconds,
    encode_resolution_claim,
    parse_resolution_claim,
    permitted_resolution_options,
)
from ai_karen_engine.platform.memory.postgres.conflict_service import (
    RESOLUTION_DECISIONS,
    BeliefConflictResolutionError,
    PostgresBeliefConflictService,
)


class _Scalars:
    def __init__(self, items):
        self._items = items

    def all(self):
        return self._items


class _Result:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return _Scalars(self._items)

    def scalar_one_or_none(self):
        return self._items[0] if self._items else None


class _Session:
    def __init__(self, items):
        self._items = items

    async def execute(self, statement, *_args, **_kwargs):
        return _Result(self._items)


def _service() -> PostgresBeliefConflictService:
    return PostgresBeliefConflictService(projector=None)


def _row(**overrides):
    base = dict(
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        category="preference",
        attribute="favorite_drink",
        cardinality="singleton",
        slot_qualifiers={"domain": "food"},
        active_event_id=uuid.uuid4(),
        competing_assertions=[
            {"role": "active_belief", "value": "pizza"},
            {"role": "incoming", "value": "sushi"},
        ],
        resolution_status="open",
        resolution_decision=None,
        resolution_note=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _fact(fact_id, value):
    return SimpleNamespace(
        fact_id=fact_id,
        event_id=uuid.uuid4(),
        category="preference",
        attribute="favorite_drink",
        value=value,
        supersedes=None,
    )


@pytest.mark.asyncio
async def test_expected_revision_binds_exact_slot_not_attribute_latest():
    matching_id = uuid.uuid4()
    sibling_id = uuid.uuid4()
    row = _row()
    facts = [
        _fact(sibling_id, {"value": "pizza", "domain": "drinks"}),
        _fact(matching_id, {"value": "pizza", "domain": "food"}),
    ]
    # The sibling-slot fact never satisfies this conflict's revision, even
    # though it shares tenant/user/category/attribute.
    with pytest.raises(BeliefConflictResolutionError) as stale:
        await _service()._verify_expected_revision(
            _Session(facts), row=row, expected_active_fact_id=str(sibling_id),
        )
    assert "stale_active_revision" in str(stale.value)

    verified = await _service()._verify_expected_revision(
        _Session(facts), row=row, expected_active_fact_id=str(matching_id),
    )
    assert verified.fact_id == matching_id


@pytest.mark.asyncio
async def test_expected_revision_requires_revision_and_unique_match():
    row = _row()
    with pytest.raises(BeliefConflictResolutionError) as required:
        await _service()._verify_expected_revision(
            _Session([]), row=row, expected_active_fact_id=None,
        )
    assert "expected_active_revision_required" in str(required.value)

    dup_a, dup_b = uuid.uuid4(), uuid.uuid4()
    facts = [
        _fact(dup_a, {"value": "pizza", "domain": "food"}),
        _fact(dup_b, {"value": "sushi", "domain": "food"}),
    ]
    with pytest.raises(BeliefConflictResolutionError) as ambiguous:
        await _service()._verify_expected_revision(
            _Session(facts), row=row, expected_active_fact_id=str(dup_a),
        )
    assert "ambiguous_active_revision" in str(ambiguous.value)


@pytest.mark.asyncio
async def test_verify_promoted_fact_missing_fact_fails_closed():
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(BeliefConflictResolutionError) as denied:
        await _service()._verify_promoted_fact(
            _Session([]),
            tenant_uuid=tenant_id, user_uuid=user_id,
            category="preference", attribute="favorite_color",
            event_uuid=uuid.uuid4(), expected_value="red",
            slot_qualifiers={}, cardinality="singleton",
            expected_supersedes=str(uuid.uuid4()),
        )
    assert "belief_promotion_not_confirmed" in str(denied.value)


@pytest.mark.asyncio
async def test_verify_promoted_fact_requires_superseding_bound_revision():
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    event_id = uuid.uuid4()
    bound_revision = uuid.uuid4()
    fact = SimpleNamespace(
        fact_id=uuid.uuid4(),
        event_id=event_id,
        category="preference",
        attribute="favorite_color",
        value={"value": "red", "cardinality": "singleton"},
        supersedes=uuid.uuid4(),  # some other revision, not the bound one
    )
    with pytest.raises(BeliefConflictResolutionError) as denied:
        await _service()._verify_promoted_fact(
            _Session([fact]),
            tenant_uuid=tenant_id, user_uuid=user_id,
            category="preference", attribute="favorite_color",
            event_uuid=event_id, expected_value="red",
            slot_qualifiers={}, cardinality="singleton",
            expected_supersedes=str(bound_revision),
        )
    assert "belief_promotion_not_confirmed" in str(denied.value)

    fact.supersedes = bound_revision
    promoted = await _service()._verify_promoted_fact(
        _Session([fact]),
        tenant_uuid=tenant_id, user_uuid=user_id,
        category="preference", attribute="favorite_color",
        event_uuid=event_id, expected_value="RED",
        slot_qualifiers={}, cardinality="singleton",
        expected_supersedes=str(bound_revision),
    )
    assert promoted is fact


def test_correction_entry_binds_conflict_category_cardinality_qualifiers():
    entry = PostgresBeliefConflictService._correction_entry(
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        attribute="favorite_drink",
        category="identity",
        cardinality="set",
        slot_qualifiers={"domain": "Food", "scope": "jazz"},
        value="tea",
        source_conversation_id="conv-1",
        session_id="sess-1",
        request_id="req-1",
    )
    custom = entry.metadata.custom
    assert custom["category"] == "identity"
    assert custom["cardinality"] == "set"
    assert custom["signal_type"] == "identity_fact"
    assert custom["domain"] == "food"
    # Access scope stays "user"; the semantic scope qualifier rides in
    # signal_semantics so it is not clobbered at top level.
    assert custom["scope"] == "user"
    assert custom["signal_semantics"]["scope"] == "jazz"
    assert custom["signal_semantics"]["category"] == "identity"
    assert custom["signal_semantics"]["cardinality"] == "set"
    assert custom["signal_semantics"]["normalized_value"] == "tea"


def test_keep_selected_members_is_unavailable():
    assert "keep_selected_members" not in RESOLUTION_DECISIONS
    assert "keep_selected_members" not in permitted_resolution_options("set")


@pytest.mark.asyncio
async def test_claimed_conflict_rejects_new_resolution(monkeypatch):
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    # BEL-08 caller migration: the resolve path now owner-authenticates a
    # pre-flight recovery of provably stale claims before rejecting. A
    # legacy unageable note (``__claim__:deadbeef``) is treated as
    # inspect-and-release and handed to the recovery authority instead of
    # an immediate rejection; that behavior is proven on real PostgreSQL
    # in test_live_belief_resolution_integrity.py. This unit proof keeps
    # the consumer-facing contract: a LIVE (fresh, structured) claim is
    # never raced — the pre-flight skips it and Phase 1 still rejects a
    # competing resolution with resolution_in_progress.
    row = _row(
        tenant_id=tenant_id,
        user_id=user_id,
        resolution_note=encode_resolution_claim({
            "v": 1,
            "token": "liveclaim0001",
            "actor": str(user_id),
            "decision": "confirm_incoming",
            "claimed_at": datetime.utcnow().isoformat(),
            "phase": "claimed",
        }),
        resolution_decision="confirm_incoming",
    )

    @asynccontextmanager
    async def fake_scope(tenant_id=None):
        yield _Session([row])

    monkeypatch.setattr(service_module, "async_transaction_scope", fake_scope)
    with pytest.raises(BeliefConflictResolutionError) as denied:
        await _service().resolve_conflict(
            tenant_id=str(tenant_id),
            user_id=str(user_id),
            contradiction_id=str(uuid.uuid4()),
            decision="retain_existing",
            actor_id=str(user_id),
            expected_active_fact_id=str(uuid.uuid4()),
        )
    assert "resolution_in_progress" in str(denied.value)


def test_consumer_payload_masks_claim_and_exposes_active_revision():
    row = SimpleNamespace(
        contradiction_id=uuid.uuid4(),
        attribute="favorite_color",
        category="preference",
        cardinality="singleton",
        conflict_reason="unresolved_conflict",
        resolution_status="open",
        resolution_decision="confirm_incoming",
        resolution_note="__claim__:deadbeef",
        created_at=None,
        resolved_at=None,
        resolved_by="someone",
        active_event_id=uuid.uuid4(),
        competing_assertions=[],
    )
    payload = _conflict_consumer_payload(
        row,
        competing_items=[{"role": "incoming", "value": "red"}],
        active_fact_id="fact-123",
    )
    assert payload["resolution_decision"] is None
    assert payload["active_fact_id"] == "fact-123"
    assert payload["active_event_id"] == str(row.active_event_id)
    assert payload["competing_values"][0]["value"] == "red"


def test_resolution_claim_payload_roundtrip_and_legacy_token():
    """BEL-08: the durable claim encodes its recovery payload in-band on the
    same row (no parallel store) and stays parseable across restarts."""
    payload = {
        "v": 1,
        "token": "a1b2c3",
        "actor": "user-1",
        "decision": "confirm_incoming",
        "prior_status": "open",
        "expected_active_fact_id": "fact-9",
        "claimed_at": "2026-12-15T00:00:00",
        "phase": "claimed",
        "incoming_event_id": "event-7",
        "corrected_value": None,
        "note": "keeping red",
    }
    note = encode_resolution_claim(payload)
    assert note.startswith("__claim__:")
    assert parse_resolution_claim(note) == payload

    # Legacy bare-token claims remain recognizable for recovery.
    assert parse_resolution_claim("__claim__:deadbeef") == {
        "token": "deadbeef", "legacy": True,
    }
    # Non-claims and malformed notes are never treated as claims.
    assert parse_resolution_claim(None) is None
    assert parse_resolution_claim("owner note") is None
    assert parse_resolution_claim("__claim__:") is None


def test_claim_age_seconds_parses_and_fails_closed():
    """An unageable claim payload is never treated as fresh: recovery must
    inspect canonical outcomes, never the timestamp alone."""
    aged = claim_age_seconds({"claimed_at": "2020-01-01T00:00:00"})
    assert aged is not None and aged > 1000.0
    assert claim_age_seconds({"token": "x"}) is None
    assert claim_age_seconds(None) is None


def test_belief_mutation_rejection_carries_reason_before_any_mutation():
    rejected = BeliefMutationRejected("stale_active_revision")
    assert rejected.reason == "stale_active_revision"
    assert str(rejected) == "stale_active_revision"
    with pytest.raises(BeliefMutationRejected):
        raise BeliefMutationRejected("resolution_claim_lost")
