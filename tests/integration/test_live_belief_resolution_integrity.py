"""KPERSONAL-01H/01I resolution-integrity proof on real PostgreSQL.

BEL-07, BEL-08 and BEL-09: mutation-bound revision enforcement (compare-and-
set inside the canonical projection lane), durable interrupted-claim recovery
(inspecting canonical outcomes, never age alone), and mutation-time consent /
eligibility revalidation under real revocation, deletion and expiry barriers.

Every assertion inspects actual database rows, receipts and outcomes; no
mocked completeness. Interruptions are simulated with ``asyncio.CancelledError``
raised from inside the real state machine — cancellation is a BaseException,
so the compensating claim release does NOT run, exactly like process death.
The same-conflict two-resolver race is proven in
test_live_belief_conflict_lifecycle.py and is not duplicated here.

Run with:
    KAREN_TEST_POSTGRES_MEMORY=1 DATABASE_URL=... pytest tests/integration/test_live_belief_resolution_integrity.py
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select

from ai_karen_engine.core.memory.formation.service import MemoryFormationService
from ai_karen_engine.core.memory.projections.base import ProjectionWorker
from ai_karen_engine.core.memory.projections.manager import ProjectionManager
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.platform.memory.postgres import belief_recovery as recovery_module
from ai_karen_engine.platform.memory.postgres.belief_conflict import (
    claim_age_seconds,
    encode_resolution_claim,
    parse_resolution_claim,
)
from ai_karen_engine.platform.memory.postgres.belief_recovery import (
    recover_interrupted_resolution_claims,
    replay_pending_profile_projections,
)
from ai_karen_engine.platform.memory.postgres.conflict_service import (
    BeliefConflictResolutionError,
    PostgresBeliefConflictService,
)
from ai_karen_engine.platform.memory.postgres.derived_projector import (
    PostgresDerivedMemoryProjector,
)
from ai_karen_engine.platform.memory.postgres.ledger_models import (
    ConsentScope,
    ContradictionEvent,
    MemoryAssertion,
    MemoryEvent,
    ProfileFact,
    ProjectionStatus,
)
from ai_karen_engine.platform.memory.postgres.vault import PostgresNeuroVault

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_POSTGRES_MEMORY") != "1",
        reason="requires isolated migrated PostgreSQL memory test database",
    ),
]


class _NoopWorker(ProjectionWorker):
    def __init__(self) -> None:
        super().__init__("noop_view")

    async def project(self, event_data, assertion_data=None) -> bool:
        return True


def _projector() -> PostgresDerivedMemoryProjector:
    return PostgresDerivedMemoryProjector(
        ProjectionManager({"noop_view": _NoopWorker()})
    )


def _formation() -> MemoryFormationService:
    return MemoryFormationService(
        vault_factory=lambda t: PostgresNeuroVault(
            session_factory=lambda: async_transaction_scope(tenant_id=t)
        ),
        derived_projector=_projector(),
    )


def _conflict_service() -> PostgresBeliefConflictService:
    return PostgresBeliefConflictService(_projector())


POLICY = {"allowed_capabilities": ["memory.write", "memory.read"]}


async def _provision(tenant_id: str, user_id: str) -> None:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        session.add(ConsentScope(
            tenant_id=uuid.UUID(tenant_id),
            user_id=uuid.UUID(user_id),
            scope_name="memory.write",
            is_granted=True,
        ))


async def _form(text: str, tenant_id: str, user_id: str, conversation: str) -> dict:
    return await _formation().process_interaction(
        text=text,
        tenant_id=tenant_id,
        user_id=user_id,
        source_type="chat_user",
        source_ref=conversation,
        metadata={"conversation_id": conversation, "session_id": conversation},
        session_id=conversation,
        conversation_id=conversation,
        actor_id=user_id,
        policy_context=POLICY,
    )


async def _setup_conflict(attribute: str, first: str, second: str):
    """Provision a tenant with one open belief conflict on ``attribute``."""
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    r1 = await _form(
        f"My {attribute.replace('_', ' ')} is {first}.",
        tenant_id, user_id, str(uuid.uuid4()),
    )
    assert r1["status"] == "success" and r1["persisted"] == 1
    r2 = await _form(
        f"My {attribute.replace('_', ' ')} is {second}.",
        tenant_id, user_id, str(uuid.uuid4()),
    )
    assert r2["status"] == "success" and r2["persisted"] == 1
    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 1, f"expected one open conflict, got {len(conflicts)}"
    fact = await _active_fact(tenant_id, user_id, attribute)
    assert fact is not None
    return tenant_id, user_id, conflicts[0], fact


async def _open_conflicts(tenant_id: str) -> list[ContradictionEvent]:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        rows = (await session.execute(
            select(ContradictionEvent)
            .where(
                ContradictionEvent.tenant_id == uuid.UUID(tenant_id),
                ContradictionEvent.resolution_status.in_(("open", "deferred")),
            )
            .order_by(ContradictionEvent.created_at.asc())
        )).scalars().all()
        session.expunge_all()
        return list(rows)


async def _conflict_row(tenant_id: str, contradiction_id) -> ContradictionEvent:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.contradiction_id == uuid.UUID(str(contradiction_id))
            )
        )).scalar_one()
        session.expunge(row)
        return row


async def _active_fact(tenant_id: str, user_id: str, attribute: str) -> ProfileFact | None:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ProfileFact).where(
                ProfileFact.tenant_id == uuid.UUID(tenant_id),
                ProfileFact.user_id == uuid.UUID(user_id),
                ProfileFact.attribute == attribute,
                ProfileFact.valid_to.is_(None),
            ).order_by(ProfileFact.updated_at.desc()).limit(1)
        )).scalar_one_or_none()
        if row is not None:
            session.expunge(row)
        return row


async def _fact_count(tenant_id: str, event_id) -> int:
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        return int((await session.execute(
            select(ProfileFact.fact_id).where(
                ProfileFact.tenant_id == uuid.UUID(tenant_id),
                ProfileFact.event_id == uuid.UUID(str(event_id)),
            )
        )).scalars().all().__len__())


async def _claim_manually(service, *, tenant_id, user_id, contradiction_id, decision,
                          expected_active_fact_id, corrected_value=None):
    """Drive the real claim phase only (durable claim, nothing after it)."""
    return await service._claim_resolution(
        tenant_id=tenant_id,
        tenant_uuid=uuid.UUID(tenant_id),
        user_uuid=uuid.UUID(user_id),
        contradiction_uuid=uuid.UUID(str(contradiction_id)),
        decision=decision,
        actor=user_id,
        expected_active_fact_id=str(expected_active_fact_id),
        resolution_note=None,
        corrected_value=corrected_value,
        claim_token=uuid.uuid4().hex,
    )


# ---------------------------------------------------------------------------
# BEL-07: mutation-bound revision enforcement
# ---------------------------------------------------------------------------

async def test_simultaneous_resolutions_of_different_conflicts_same_slot_single_mutation():
    """Two distinct conflicts on one belief slot, resolved simultaneously.

    Both requests validate the same revision R1 and claim different rows;
    only one may mutate. The loser must be rejected at the mutation boundary
    and leave no unauthorized belief change or conflict closure of its own.
    """
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is blue.", tenant_id, user_id, str(uuid.uuid4()))
    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 2, "black-vs-red and black-vs-blue stay distinct rows"
    fact = await _active_fact(tenant_id, user_id, "favorite_color")
    service = _conflict_service()

    async def attempt(conflict):
        return await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )

    results = await asyncio.gather(
        attempt(conflicts[0]), attempt(conflicts[1]), return_exceptions=True,
    )
    successes = [item for item in results if isinstance(item, dict)]
    failures = [
        item for item in results
        if isinstance(item, BeliefConflictResolutionError)
    ]
    assert len(successes) == 1, f"exactly one winner required, got {results!r}"
    assert len(failures) == 1, f"exactly one fail-closed loser required, got {results!r}"
    rejected_reasons = ("stale_active_revision", "conflict_already_resolved")
    assert any(
        reason in str(failures[0]) for reason in rejected_reasons
    ), f"loser must be a pre-mutation rejection, got {failures[0]!r}"

    # The belief changed exactly once, to the winner's confirmed value.
    fact_after = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact_after.value["value"] in {"red", "blue"}
    winner_value = fact_after.value["value"]
    assert str(successes[0]["active_fact_id"]) == str(fact_after.fact_id)

    # No unauthorized active belief changes: exactly one current fact remains,
    # no claim residue, and both slot conflicts are durably closed.
    assert not await _open_conflicts(tenant_id)
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        current_rows = (await session.execute(
            select(ProfileFact).where(
                ProfileFact.tenant_id == uuid.UUID(tenant_id),
                ProfileFact.attribute == "favorite_color",
                ProfileFact.valid_to.is_(None),
            )
        )).scalars().all()
        assert len(current_rows) == 1
        assert current_rows[0].value["value"] == winner_value
        notes = (await session.execute(
            select(ContradictionEvent.resolution_note).where(
                ContradictionEvent.tenant_id == uuid.UUID(tenant_id),
            )
        )).scalars().all()
        assert all(
            not str(note or "").startswith("__claim__:") for note in notes
        ), "no claim may survive a completed or rejected resolution"


async def test_resolution_losing_to_trusted_chat_correction_changes_nothing():
    """A claimed resolution racing an ordinary trusted chat correction.

    The correction commits between the claim and the mutation. The guarded
    mutation must be rejected BEFORE changing the belief; the correction's
    own change stands, exactly one mutation occurred in total.
    """
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    claim_token = uuid.uuid4().hex
    snapshot = await service._claim_resolution(
        tenant_id=tenant_id,
        tenant_uuid=uuid.UUID(tenant_id),
        user_uuid=uuid.UUID(user_id),
        contradiction_uuid=conflict.contradiction_id,
        decision="confirm_incoming",
        actor=user_id,
        expected_active_fact_id=str(fact.fact_id),
        resolution_note=None,
        corrected_value=None,
        claim_token=claim_token,
    )

    # Real barrier: a trusted chat correction commits between claim and the
    # mutation attempt (supersedes R1 and closes the slot's conflicts).
    r3 = await _form(
        "Actually, my favorite color is teal.",
        tenant_id, user_id, str(uuid.uuid4()),
    )
    assert r3["status"] == "success"

    with pytest.raises(BeliefConflictResolutionError) as rejected:
        await service._apply_belief_mutation(
            tenant_id=tenant_id, user_id=user_id,
            tenant_uuid=uuid.UUID(tenant_id), user_uuid=uuid.UUID(user_id),
            contradiction_uuid=conflict.contradiction_id,
            decision="confirm_incoming", actor=user_id,
            snapshot=snapshot, claim_token=claim_token,
            corrected_value=None,
            expected_active_fact_id=str(fact.fact_id),
            resolution_note=None, source_conversation_id=None,
            session_id=None, request_id=None,
        )
    assert "stale_active_revision" in str(rejected.value), (
        "the guard must reject the stale revision pre-mutation"
    )

    fact_after = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact_after.value["value"] == "teal", "the correction stands"
    assert str(fact_after.fact_id) != str(fact.fact_id)
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "resolved"
    assert row.resolution_decision == "superseded_by_correction"


async def test_resolution_racing_reinforcement_rejects_stale_guard():
    """A reinforcement rotating the active revision invalidates the guard.

    REINFORCE creates a new current fact (new identity) without closing
    conflicts; the claimed resolution's expected revision is now stale and
    must be rejected before mutation, leaving the conflict resolvable.
    """
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    claim_token = uuid.uuid4().hex
    snapshot = await service._claim_resolution(
        tenant_id=tenant_id,
        tenant_uuid=uuid.UUID(tenant_id),
        user_uuid=uuid.UUID(user_id),
        contradiction_uuid=conflict.contradiction_id,
        decision="confirm_incoming",
        actor=user_id,
        expected_active_fact_id=str(fact.fact_id),
        resolution_note=None,
        corrected_value=None,
        claim_token=claim_token,
    )

    reinforce = await _form(
        "My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()),
    )
    assert reinforce["status"] == "success"
    reinforced = await _active_fact(tenant_id, user_id, "favorite_color")
    assert reinforced.value["value"] == "black"
    assert str(reinforced.fact_id) != str(fact.fact_id), (
        "reinforcement rotates the current fact identity"
    )

    with pytest.raises(BeliefConflictResolutionError) as rejected:
        await service._apply_belief_mutation(
            tenant_id=tenant_id, user_id=user_id,
            tenant_uuid=uuid.UUID(tenant_id), user_uuid=uuid.UUID(user_id),
            contradiction_uuid=conflict.contradiction_id,
            decision="confirm_incoming", actor=user_id,
            snapshot=snapshot, claim_token=claim_token,
            corrected_value=None,
            expected_active_fact_id=str(fact.fact_id),
            resolution_note=None, source_conversation_id=None,
            session_id=None, request_id=None,
        )
    assert "stale_active_revision" in str(rejected.value)

    await service._release_claim(
        tenant_id=tenant_id,
        contradiction_uuid=conflict.contradiction_id,
        claim_token=claim_token,
    )
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "open"
    assert row.resolution_decision is None
    assert not str(row.resolution_note or "").startswith("__claim__:")
    # The losing request changed no belief: still black, exactly one active.
    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black"


async def test_stale_expected_revision_rejected_before_mutation_on_confirm():
    """A fabricated expected revision fails closed at claim time with no
    durable side effects (no claim, no mutation, no receipt)."""
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    with pytest.raises(BeliefConflictResolutionError) as stale:
        await _conflict_service().resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(uuid.uuid4()),
        )
    assert "stale_active_revision" in str(stale.value)
    fact_after = await _active_fact(tenant_id, user_id, "favorite_color")
    assert fact_after.value["value"] == "black"
    assert str(fact_after.fact_id) == str(fact.fact_id)
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "open"
    assert row.resolution_decision is None
    assert row.resolution_note is None


async def test_independent_slots_resolve_concurrently():
    """Resolutions of unrelated belief slots do not interfere."""
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    await _form("My favorite color is black.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite color is red.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite genre is reggae.", tenant_id, user_id, str(uuid.uuid4()))
    await _form("My favorite genre is jazz.", tenant_id, user_id, str(uuid.uuid4()))
    conflicts = await _open_conflicts(tenant_id)
    assert len(conflicts) == 2
    by_attribute = {c.attribute: c for c in conflicts}
    color_fact = await _active_fact(tenant_id, user_id, "favorite_color")
    genre_fact = await _active_fact(tenant_id, user_id, "favorite_genre")
    service = _conflict_service()

    async def attempt(conflict, fact_id):
        return await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact_id),
        )

    color_result, genre_result = await asyncio.gather(
        attempt(by_attribute["favorite_color"], color_fact.fact_id),
        attempt(by_attribute["favorite_genre"], genre_fact.fact_id),
    )
    assert color_result["belief_changed"] is True
    assert genre_result["belief_changed"] is True
    assert (await _active_fact(tenant_id, user_id, "favorite_color")).value["value"] == "red"
    assert (await _active_fact(tenant_id, user_id, "favorite_genre")).value["value"] == "jazz"
    assert not await _open_conflicts(tenant_id)


# ---------------------------------------------------------------------------
# BEL-08: durable claim recovery
# ---------------------------------------------------------------------------

async def test_interrupted_after_claim_creation_recovers_release():
    """Interruption after claim creation: no mutation, claim released."""
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    await _claim_manually(
        service, tenant_id=tenant_id, user_id=user_id,
        contradiction_id=conflict.contradiction_id,
        decision="confirm_incoming",
        expected_active_fact_id=fact.fact_id,
    )
    claimed = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert claimed.resolution_status == "open"
    assert str(claimed.resolution_note or "").startswith("__claim__:")
    claim = parse_resolution_claim(claimed.resolution_note)
    assert claim["phase"] == "claimed"
    assert claim["expected_active_fact_id"] == str(fact.fact_id)

    report = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert report["released"] == 1 and report["finalized"] == 0

    released = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert released.resolution_status == "open"
    assert released.resolution_decision is None
    assert released.resolution_note is None
    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black"
    assert str(still.fact_id) == str(fact.fact_id), "no mutation may occur"

    # Idempotent restart: nothing left to recover.
    again = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert again["claimed_scanned"] == 0


async def test_interrupted_after_evidence_commit_releases_and_converges():
    """Interruption after the correction evidence commits (before projection).

    The correction carries its claim-bound resolution intent (resolution_binding)
    atomically with the evidence. Pending replay refuses it (non-promotable
    outside guarded recovery). Recovery WITH a projector completes the
    original intent under the original guard — the belief changes exactly
    once to the corrected value.
    """
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()

    original_replay = recovery_module.replay_profile_projection_for_event

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    recovery_module.replay_profile_projection_for_event = cancelled
    try:
        with pytest.raises(asyncio.CancelledError):
            await service.resolve_conflict(
                tenant_id=tenant_id, user_id=user_id,
                contradiction_id=str(conflict.contradiction_id),
                decision="correct_to", actor_id=user_id,
                expected_active_fact_id=str(fact.fact_id),
                corrected_value="navy",
            )
    finally:
        recovery_module.replay_profile_projection_for_event = original_replay

    # The durable state is exactly "evidence persisted, projection pending":
    # claim phase evidence_persisted with the correction event identity.
    claimed = await _conflict_row(tenant_id, conflict.contradiction_id)
    claim = parse_resolution_claim(claimed.resolution_note)
    assert claim is not None
    assert claim["phase"] == "evidence_persisted"
    assert claim.get("correction_event_id")
    assert claimed.resolution_status == "open"
    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black", "no mutation occurred yet"

    # The correction event carries resolution_binding (BEL-07/08 residual):
    # it is NOT promotable through ordinary pending replay.
    correction_event_id = claim["correction_event_id"]
    converged = await replay_pending_profile_projections(
        _projector(), tenant_id=tenant_id, user_id=user_id,
    )
    assert converged["replayed"] == 0, "claim-bound correction must not be promotable by pending replay"

    # Recovery WITH a projector completes the ORIGINAL intent under the
    # ORIGINAL guard: the correction projects, the belief changes to navy,
    # and the conflict closes with the correction event provenance.
    report = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, user_id=user_id, min_claim_age_seconds=0,
        projector=_projector(),
    )
    assert report["finalized"] + report["no_op"] == 1
    final_fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert final_fact.value["value"] == "navy"
    assert str(final_fact.event_id) == str(correction_event_id)
    closed = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert closed.resolution_status == "resolved"
    assert str(closed.resolution_source_event_id) == str(correction_event_id)

    # Idempotent restart recovery after convergence.
    again = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert again["claimed_scanned"] == 0


async def test_interrupted_immediately_before_finalization_converges():
    """Interruption after projection, immediately before finalization.

    The projection transaction (fact mutation + slot closure) is atomic:
    an interrupted finalization leaves the truthful closed state. Recovery
    must not re-execute anything, and the belief changed exactly once.
    """
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    incoming_event = next(
        item["event_id"] for item in conflict.competing_assertions
        if item["role"] == "incoming"
    )

    async def cancelled_close(*args, **kwargs):
        raise asyncio.CancelledError()

    original_close = PostgresBeliefConflictService._close_with_receipt
    PostgresBeliefConflictService._close_with_receipt = cancelled_close
    try:
        with pytest.raises(asyncio.CancelledError):
            await service.resolve_conflict(
                tenant_id=tenant_id, user_id=user_id,
                contradiction_id=str(conflict.contradiction_id),
                decision="confirm_incoming", actor_id=user_id,
                expected_active_fact_id=str(fact.fact_id),
            )
    finally:
        PostgresBeliefConflictService._close_with_receipt = original_close

    # The mutation durably occurred exactly once.
    assert await _fact_count(tenant_id, incoming_event) == 1
    final_fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert final_fact.value["value"] == "red"
    assert str(final_fact.supersedes) == str(fact.fact_id)

    # The projector's slot closure is the durable finalization of record.
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "resolved"
    assert str(row.resolution_source_event_id) == str(incoming_event)

    report = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert report["claimed_scanned"] == 0, "nothing stranded"

    # Idempotent restart: still nothing to recover, belief unchanged.
    await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert await _fact_count(tenant_id, incoming_event) == 1
    assert (
        await _active_fact(tenant_id, user_id, "favorite_color")
    ).value["value"] == "red"


async def test_recovery_finalizes_when_slot_closure_missed_the_claimed_row():
    """Recovery's finalize branch on a real durable outcome.

    The projector's SUPERSEDE hook normally closes the slot's conflicts
    atomically with the mutation. Rows the hook cannot match (legacy
    qualifier/cardinality-annotated conflict rows) stay claimed while the
    fact exists. This test suppresses ONLY the hook's close for the guarded
    mutation — the claim, the guard, the mutation and the recovery are all
    real — to produce that durable shape and prove recovery finalizes it
    idempotently with the claimed decision, actor and event provenance.
    """
    from ai_karen_engine.platform.memory.postgres import derived_projector as projector_module

    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    incoming_event = next(
        item["event_id"] for item in conflict.competing_assertions
        if item["role"] == "incoming"
    )
    claim_token = uuid.uuid4().hex
    snapshot = await service._claim_resolution(
        tenant_id=tenant_id,
        tenant_uuid=uuid.UUID(tenant_id),
        user_uuid=uuid.UUID(user_id),
        contradiction_uuid=conflict.contradiction_id,
        decision="confirm_incoming",
        actor=user_id,
        expected_active_fact_id=str(fact.fact_id),
        resolution_note="definitely red",
        corrected_value=None,
        claim_token=claim_token,
    )
    guard = {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "contradiction_id": str(conflict.contradiction_id),
        "claim_token": claim_token,
        "decision": "confirm_incoming",
        "actor": user_id,
        "expected_active_fact_id": str(snapshot["active_fact_id"]),
    }

    async def suppressed_close(*args, **kwargs):
        return 0

    original_close = projector_module.close_conflicts_for_slot
    projector_module.close_conflicts_for_slot = suppressed_close
    try:
        result = await recovery_module.replay_profile_projection_for_event(
            _projector(),
            tenant_id=tenant_id,
            user_id=user_id,
            event_id=str(incoming_event),
            source_type_override="profile_correction",
            mutation_guard=guard,
        )
    finally:
        projector_module.close_conflicts_for_slot = original_close
    assert result["outcome"] == "replayed"

    # Durable shape: mutation committed (fact exists) but the row stayed
    # claimed and open (the hook could not close it).
    assert await _fact_count(tenant_id, incoming_event) == 1
    claimed = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert claimed.resolution_status == "open"
    claim = parse_resolution_claim(claimed.resolution_note)
    assert claim is not None and claim["token"] == claim_token
    # The phase stays at "claimed" here because the test calls replay
    # directly (not through the conflict service's phase-recording path).
    # Recovery always inspects canonical outcomes, never the phase hint.

    report = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert report["finalized"] == 1, "fact from the resolution event: finalize"
    finalized = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert finalized.resolution_status == "resolved"
    assert finalized.resolution_decision == "confirm_incoming"
    assert finalized.resolved_by == user_id
    assert str(finalized.resolution_source_event_id) == str(incoming_event)
    assert finalized.resolution_note == "definitely red"

    # No duplicate successful mutation on re-run.
    again = await recover_interrupted_resolution_claims(
        tenant_id=tenant_id, min_claim_age_seconds=0,
    )
    assert again["claimed_scanned"] == 0
    assert await _fact_count(tenant_id, incoming_event) == 1


async def test_stale_claim_auto_recovers_on_next_resolution_attempt():
    """A stranded claim never blocks resolution permanently.

    A fresh claim still fails closed (an in-flight resolution may own it),
    but once provably stale the next resolution attempt's pre-flight
    recovery completes the ORIGINAL authorized intent under the original
    guard (the belief changes to the confirmed value), and the subsequent
    resolution fails closed against the recovered outcome.
    """
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()
    await _claim_manually(
        service, tenant_id=tenant_id, user_id=user_id,
        contradiction_id=conflict.contradiction_id,
        decision="confirm_incoming",
        expected_active_fact_id=fact.fact_id,
    )

    with pytest.raises(BeliefConflictResolutionError) as fresh:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="defer", actor_id=user_id,
        )
    assert "resolution_in_progress" in str(fresh.value)

    # Make the claim provably stale (age past the threshold) exactly as
    # process uptime would; recovery still inspects outcomes, not just age.
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        row = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.contradiction_id == conflict.contradiction_id
            )
        )).scalar_one()
        claim = parse_resolution_claim(row.resolution_note)
        claim["claimed_at"] = (
            datetime.utcnow() - timedelta(seconds=600)
        ).isoformat()
        row.resolution_note = encode_resolution_claim(claim)
        assert claim_age_seconds(claim) >= 300

    # Recovery completes the confirm_incoming intent under the original
    # guard: the incoming event projects as a trusted correction, the
    # belief changes to red, and the conflict closes.
    with pytest.raises(BeliefConflictResolutionError) as recovered:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="defer", actor_id=user_id,
        )
    assert "already_resolved" in str(recovered.value)

    final_fact = await _active_fact(tenant_id, user_id, "favorite_color")
    assert final_fact.value["value"] == "red", (
        "recovery completed the original confirm_incoming intent"
    )
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "resolved"
    # The projector's SUPERSEDE hook closed the conflict with its own
    # durable decision label; the claim's decision drove the guarded
    # replay that triggered it.
    assert row.resolution_decision == "superseded_by_correction"


# ---------------------------------------------------------------------------
# BEL-09: mutation-time consent revalidation
# ---------------------------------------------------------------------------

def _revoking_projector(service, tenant_id, mutate_assertion):
    """Wrap the real projector so a real competing mutation commits between
    the replay's evidence selection and the projector's mutation boundary."""
    real_project = service._projector.project

    async def project(**kwargs):
        await mutate_assertion(kwargs["memory_id"])
        return await real_project(**kwargs)

    service._projector.project = project
    return service


async def test_consent_revocation_between_selection_and_mutation_is_rejected():
    """Revocation committing after the selection but before the mutation
    boundary must block promotion (FOR SHARE serialization)."""
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()

    async def revoke(assertion_id):
        async with async_transaction_scope(tenant_id=tenant_id) as session:
            assertion = (await session.execute(
                select(MemoryAssertion).where(
                    MemoryAssertion.assertion_id == uuid.UUID(str(assertion_id))
                )
            )).scalar_one()
            assertion.consent_state = "revoked"

    _revoking_projector(service, tenant_id, revoke)

    with pytest.raises(BeliefConflictResolutionError) as denied:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )
    assert "evidence_not_authorized_at_mutation" in str(denied.value)

    # No promotion occurred; the claim was released; the belief is unchanged.
    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black"
    assert str(still.fact_id) == str(fact.fact_id)
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "open"
    assert not str(row.resolution_note or "").startswith("__claim__:")
    # The durable projection status records the fail-closed refusal.
    incoming_event = next(
        item["event_id"] for item in conflict.competing_assertions
        if item["role"] == "incoming"
    )
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        status = (await session.execute(
            select(ProjectionStatus).where(
                ProjectionStatus.event_id == uuid.UUID(str(incoming_event)),
                ProjectionStatus.target_store == "profile_fact",
            )
        )).scalar_one()
        assert status.status == "failed"
        assert status.last_error == "evidence_not_authorized_at_projection"


async def test_assertion_deletion_between_selection_and_mutation_is_rejected():
    """Deleting the incoming assertion before the mutation boundary blocks
    promotion; the cascade truthfully removes the conflict its evidence
    defined, and the belief never changes."""
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()

    async def remove(assertion_id):
        async with async_transaction_scope(tenant_id=tenant_id) as session:
            await session.execute(delete(MemoryAssertion).where(
                MemoryAssertion.assertion_id == uuid.UUID(str(assertion_id))
            ))

    _revoking_projector(service, tenant_id, remove)

    with pytest.raises(BeliefConflictResolutionError) as denied:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )
    assert "evidence_not_authorized_at_mutation" in str(denied.value)

    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black"
    assert str(still.fact_id) == str(fact.fact_id)
    # The conflict row is gone with its defining evidence (FK cascade).
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        remaining = (await session.execute(
            select(ContradictionEvent).where(
                ContradictionEvent.tenant_id == uuid.UUID(tenant_id)
            )
        )).scalars().all()
        assert remaining == []


async def test_assertion_expiry_between_selection_and_mutation_is_rejected():
    """Expiring the incoming assertion before the mutation boundary blocks
    promotion; no revoked-window evidence may become the belief."""
    tenant_id, user_id, conflict, fact = await _setup_conflict(
        "favorite_color", "black", "red",
    )
    service = _conflict_service()

    async def expire(assertion_id):
        async with async_transaction_scope(tenant_id=tenant_id) as session:
            assertion = (await session.execute(
                select(MemoryAssertion).where(
                    MemoryAssertion.assertion_id == uuid.UUID(str(assertion_id))
                )
            )).scalar_one()
            assertion.valid_to = datetime.utcnow() - timedelta(minutes=1)

    _revoking_projector(service, tenant_id, expire)

    with pytest.raises(BeliefConflictResolutionError) as denied:
        await service.resolve_conflict(
            tenant_id=tenant_id, user_id=user_id,
            contradiction_id=str(conflict.contradiction_id),
            decision="confirm_incoming", actor_id=user_id,
            expected_active_fact_id=str(fact.fact_id),
        )
    assert "evidence_not_authorized_at_mutation" in str(denied.value)

    still = await _active_fact(tenant_id, user_id, "favorite_color")
    assert still.value["value"] == "black"
    row = await _conflict_row(tenant_id, conflict.contradiction_id)
    assert row.resolution_status == "open"
    assert not str(row.resolution_note or "").startswith("__claim__:")


async def test_projector_gate_blocks_ineligible_evidence_directly():
    """Direct proof of the mutation-boundary gate on the canonical projector:
    an eligible pair mutates; a revoked pair is refused durably with no fact."""
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _provision(tenant_id, user_id)
    projector = _projector()

    def signal_for(value: str):
        from ai_karen_engine.core.memory.signals import MemorySignal
        return MemorySignal(
            text=f"My favorite color is {value}",
            signal_type="preference", confidence=0.98,
            metadata={
                "category": "preference", "attribute": "favorite_color",
                "normalized_value": value, "explicit_user_statement": True,
                "source": "explicit_semantic_rule",
            },
        )

    pairs: dict[str, tuple[uuid.UUID, uuid.UUID, str]] = {}
    for label, consent in (("granted", "granted"), ("revoked", "revoked")):
        event_id, assertion_id = uuid.uuid4(), uuid.uuid4()
        pairs[label] = (event_id, assertion_id, consent)

    async with async_transaction_scope(tenant_id=tenant_id) as session:
        for event_id, assertion_id, consent in pairs.values():
            session.add(MemoryEvent(
                event_id=event_id, tenant_id=uuid.UUID(tenant_id),
                user_id=uuid.UUID(user_id), source_type="chat_user",
                payload_hash=uuid.uuid4().hex,
                event_type="memory_persisted",
                payload={"content": "color evidence",
                         "vault": {"consent_scope": "memory.write"}},
                consent_state="granted",
            ))
            await session.flush()
            session.add(MemoryAssertion(
                assertion_id=assertion_id, event_id=event_id,
                tenant_id=uuid.UUID(tenant_id), user_id=uuid.UUID(user_id),
                content="color evidence", confidence=0.98,
                consent_state=consent,
            ))

    event_g, assertion_g, _ = pairs["granted"]
    event_r, assertion_r, _ = pairs["revoked"]
    granted_signal = signal_for("green")
    await projector.project(
        tenant_id=tenant_id, user_id=user_id,
        event_id=str(event_g), memory_id=str(assertion_g),
        signal=granted_signal, confidence=0.98,
        source_type="chat_user", source_ref=None,
        metadata=dict(granted_signal.metadata),
    )
    assert await _fact_count(tenant_id, event_g) == 1

    revoked_signal = signal_for("crimson")
    await projector.project(
        tenant_id=tenant_id, user_id=user_id,
        event_id=str(event_r), memory_id=str(assertion_r),
        signal=revoked_signal, confidence=0.98,
        source_type="chat_user", source_ref=None,
        metadata=dict(revoked_signal.metadata),
    )
    assert await _fact_count(tenant_id, event_r) == 0, (
        "revoked evidence must not be projected into the belief"
    )
    async with async_transaction_scope(tenant_id=tenant_id) as session:
        status = (await session.execute(
            select(ProjectionStatus).where(
                ProjectionStatus.event_id == event_r,
                ProjectionStatus.target_store == "profile_fact",
            )
        )).scalar_one()
        assert status.status == "failed"
        assert status.last_error == "evidence_not_authorized_at_projection"
