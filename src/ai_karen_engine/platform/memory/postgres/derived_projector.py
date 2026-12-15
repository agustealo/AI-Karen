"""PostgreSQL derived projections from governed NeuroVault commits.

Canonical durable truth is written first by NeuroVault. This projector may then
materialize profile, episodic, procedural, goal, prospective, STM, and graph
views using the committed event ID as provenance. It never decides whether a
memory is allowed to be durable.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, text

from ai_karen_engine.core.memory.belief_resolution import (
    BeliefResolutionReason,
    ProfileProjectionEvidence,
    resolve_profile_projection,
    is_trusted_profile_correction,
)
from ai_karen_engine.core.memory.semantic_contract import (
    AssertionModality,
    FactCardinality,
    MemoryOperation,
    PROFILE_PROJECTION_QUALIFIERS,
    merge_memory_metadata,
    profile_projection_key,
    profile_projection_slot,
)
from ai_karen_engine.core.memory.projections import ProjectionManager
from ai_karen_engine.core.memory.signals import MemorySignal
from ai_karen_engine.core.memory.temporal import resolve_temporal_text
from ai_karen_engine.core.memory.user_state_lifecycle import (
    can_transition_goal,
    can_transition_open_loop,
    can_transition_prospective,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope

from .belief_conflict import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_QUARANTINED_UNCERTAIN,
    BeliefMutationRejected,
    close_conflicts_for_slot,
    parse_resolution_claim,
    record_belief_conflict,
    record_profile_projection_status,
)
from .consent_filter import (
    eligible_assertion_event_join,
    lock_consent_authorization,
    memory_event_consent_scope,
    recallable_memory_event,
)
from .ledger_models import (
    ContradictionEvent,
    MemoryAssertion,
    MemoryEpisode,
    MemoryEvent,
    MemoryOpenLoop,
    MemoryProspectiveItem,
    MemoryUserGoal,
    ProfileFact,
    ProjectionStatus,
)
from .procedural_models import MemoryProcedure


class PostgresDerivedMemoryProjector:
    """Materialize rebuildable views after a successful governed commit."""

    def __init__(self, projection_manager: ProjectionManager) -> None:
        self._projection_manager = projection_manager

    @property
    def projection_target_names(self) -> frozenset[str]:
        """Return worker identities from the canonical injected ProjectionManager."""
        return frozenset(self._projection_manager.workers)

    async def project(
        self,
        *,
        tenant_id: str,
        user_id: str,
        event_id: str,
        memory_id: str,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any] | None = None,
        project_episode_state: bool = False,
        trust_source_type: str | None = None,
        mutation_guard: dict[str, Any] | None = None,
    ) -> dict[str, bool]:
        tenant_uuid = uuid.UUID(str(tenant_id))
        user_uuid = uuid.UUID(str(user_id))
        event_uuid = uuid.UUID(str(event_id))
        merged = self._merge_projection_metadata(
            signal_metadata=signal.metadata,
            runtime_metadata=metadata,
        )

        await self._project_relational_views(
            tenant_uuid=tenant_uuid,
            user_uuid=user_uuid,
            event_uuid=event_uuid,
            memory_id=memory_id,
            signal=signal,
            confidence=confidence,
            source_type=source_type,
            source_ref=source_ref,
            metadata=merged,
            trust_source_type=trust_source_type,
            mutation_guard=mutation_guard,
        )

        event_data = {
            "event_id": str(event_uuid),
            "project_episode_state": project_episode_state is True,
            "tenant_id": str(tenant_uuid),
            "user_id": str(user_uuid),
            "conversation_id": merged.get("conversation_id"),
            "session_id": merged.get("session_id"),
            "memory_type": self._memory_type(signal.signal_type),
            "importance": confidence,
            "source": source_type,
            "source_type": source_type,
            "source_ref": source_ref,
            "created_at": datetime.utcnow().isoformat(),
            "payload": {
                "text": signal.text,
                "summary": merged.get("episode_summary") or signal.text[:240],
                "entities": list(signal.entities or []),
                "keywords": list(signal.keywords or []),
                "signal_type": signal.signal_type,
                "semantic_class": merged.get("semantic_class"),
                "episode_group_id": merged.get("episode_group_id"),
                "episode_boundary_reason": merged.get("episode_boundary_reason"),
                "metadata": merged,
            },
        }
        assertion_data = {
            "assertion_id": memory_id,
            "event_id": str(event_uuid),
            "text": signal.text,
            "confidence": confidence,
            "polarity": merged.get("polarity"),
            "contradicts": self._listify(merged.get("contradicts")),
            "reinforces": self._listify(merged.get("reinforces")),
        }

        results = await self._projection_manager.project_event(event_data, assertion_data)
        await self._record_projection_statuses(event_uuid=event_uuid, results=results)
        return results

    @staticmethod
    def _merge_projection_metadata(
        *,
        signal_metadata: dict[str, Any] | None,
        runtime_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Adapt legacy projection call sites through the core memory contract."""
        return merge_memory_metadata(
            signal_metadata=signal_metadata,
            runtime_metadata=runtime_metadata,
        )

    async def _project_relational_views(
        self,
        *,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        memory_id: str,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any],
        trust_source_type: str | None = None,
        mutation_guard: dict[str, Any] | None = None,
    ) -> None:
        async with async_transaction_scope(tenant_id=str(tenant_uuid)) as session:
            await self._project_episode(
                session=session,
                tenant_uuid=tenant_uuid,
                user_uuid=user_uuid,
                event_uuid=event_uuid,
                signal=signal,
                metadata=metadata,
            )

            if signal.signal_type in {"identity_fact", "profile_fact", "preference"}:
                await self._project_profile_fact(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    memory_id=memory_id,
                    signal=signal,
                    confidence=confidence,
                    source_type=source_type,
                    source_ref=source_ref,
                    metadata=metadata,
                    trust_source_type=trust_source_type,
                    mutation_guard=mutation_guard,
                )

            if signal.signal_type == "goal":
                await self._project_goal(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    confidence=confidence,
                    source_type=source_type,
                    source_ref=source_ref,
                    metadata=metadata,
                )

            if signal.signal_type == "prospective_event":
                await self._project_prospective_item(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    confidence=confidence,
                    source_type=source_type,
                    source_ref=source_ref,
                    metadata=metadata,
                )

            if signal.signal_type == "goal_transition":
                await self._transition_goal(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    metadata=metadata,
                )

            if signal.signal_type == "open_loop":
                await self._project_open_loop(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    confidence=confidence,
                    source_type=source_type,
                    source_ref=source_ref,
                    metadata=metadata,
                )

            if signal.signal_type == "open_loop_transition":
                await self._transition_open_loop(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    metadata=metadata,
                )

            if signal.signal_type == "prospective_transition":
                await self._transition_prospective_item(
                    session=session,
                    tenant_uuid=tenant_uuid,
                    user_uuid=user_uuid,
                    event_uuid=event_uuid,
                    signal=signal,
                    metadata=metadata,
                )

            if signal.signal_type in {"workflow", "procedure", "tool_use"}:
                procedure_stmt = select(MemoryProcedure.procedure_id).where(
                    MemoryProcedure.source_event_id == event_uuid
                ).limit(1)
                if (await session.execute(procedure_stmt)).scalar_one_or_none() is None:
                    session.add(
                        MemoryProcedure(
                            source_event_id=event_uuid,
                            tenant_id=tenant_uuid,
                            user_id=user_uuid,
                            name=str(metadata.get("procedure_name") or signal.text[:255]),
                            trigger_patterns=list(
                                metadata.get("trigger_patterns")
                                or signal.keywords
                                or []
                            ),
                            tool_sequence=list(metadata.get("tool_sequence") or []),
                            success_count=max(0, int(metadata.get("success_count") or 0)),
                            failure_count=max(0, int(metadata.get("failure_count") or 0)),
                            confidence=max(0.0, min(1.0, confidence)),
                            lifecycle_state="active",
                            valid_from=self._datetime(metadata.get("valid_from"))
                            or datetime.utcnow(),
                            valid_to=self._datetime(metadata.get("valid_to")),
                            metadata_payload=metadata,
                        )
                    )

    async def _project_episode(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        metadata: dict[str, Any],
    ) -> None:
        episode_stmt = select(MemoryEpisode.episode_id).where(
            MemoryEpisode.event_id == event_uuid
        ).limit(1)
        if (await session.execute(episode_stmt)).scalar_one_or_none() is not None:
            return

        group_uuid = self._uuid_or_default(
            metadata.get("episode_group_id"), event_uuid
        )
        started_at = (
            self._datetime(metadata.get("episode_started_at"))
            or datetime.utcnow()
        )
        session.add(
            MemoryEpisode(
                event_id=event_uuid,
                tenant_id=tenant_uuid,
                user_id=user_uuid,
                session_id=metadata.get("session_id"),
                episode_group_id=group_uuid,
                started_at=started_at,
                ended_at=self._datetime(metadata.get("episode_ended_at")),
                boundary_reason=str(
                    metadata.get("episode_boundary_reason") or "continuation"
                ),
                context_payload={
                    "goal_key": metadata.get("episode_goal_key"),
                    "project_key": metadata.get("episode_project_key"),
                    "turn_count": metadata.get("episode_turn_count"),
                    "episode_new": metadata.get("episode_new"),
                    "episode_state_persisted": metadata.get(
                        "episode_state_persisted"
                    ),
                },
                summary=str(metadata.get("episode_summary") or signal.text[:240]),
                snapshot_data={
                    "signal_type": signal.signal_type,
                    "semantic_class": metadata.get("semantic_class"),
                    "text": signal.text,
                    "entities": list(signal.entities or []),
                    "keywords": list(signal.keywords or []),
                    "metadata": metadata,
                },
            )
        )

    async def _project_profile_fact(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        memory_id: str,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any],
        trust_source_type: str | None = None,
        mutation_guard: dict[str, Any] | None = None,
    ) -> None:
        # Row locks cannot serialize the first insert when no current row
        # exists. Lock the tenant/user/category/attribute projection lane
        # for this PostgreSQL transaction before checking replay or current
        # state.
        category = str(
            metadata.get("category")
            or ("identity" if signal.signal_type == "identity_fact" else "preference")
        )
        attribute = str(
            metadata.get("attribute")
            or ("identity_fact" if signal.signal_type == "identity_fact" else "user_preference")
        )
        lock_id = self._profile_projection_lock_id(
            tenant_id=str(tenant_uuid),
            user_id=str(user_uuid),
            category=category,
            attribute=attribute,
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": lock_id},
        )
        existing_event = (
            await session.execute(
                select(ProfileFact.fact_id)
                .where(ProfileFact.event_id == event_uuid)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_event is not None:
            return

        # BEL-09: revalidate the CURRENT eligibility of the exact evidence
        # pair (committed assertion bound to this committed event) inside the
        # mutation transaction itself. The projection's caller may have
        # selected this evidence in an earlier transaction; consent
        # revocation, deletion or expiry that committed before this
        # boundary must never promote evidence. The rows are locked FOR
        # SHARE so a concurrent revocation (UPDATE consent_state / valid_to)
        # or deletion on this exact pair cannot slip between the check and
        # the mutation: either it committed first (rejected here) or it
        # applies after this transaction (and the existing read-time
        # consent filtering governs disclosure from then on).
        try:
            assertion_uuid = uuid.UUID(str(memory_id))
        except (TypeError, ValueError):
            await record_profile_projection_status(
                session,
                event_uuid=event_uuid,
                status=STATUS_FAILED,
                last_error="assertion_identity_invalid_at_projection",
            )
            return
        # Lock the scoped event before selecting the consent lane, then
        # serialize with consent writers (including first scope insertion).
        declared_consent_scope = (
            await session.execute(
                select(memory_event_consent_scope())
                .where(
                    MemoryEvent.event_id == event_uuid,
                    MemoryEvent.tenant_id == tenant_uuid,
                    MemoryEvent.user_id == user_uuid,
                )
                .with_for_update(read=True, of=MemoryEvent)
                .limit(1)
            )
        ).scalar_one_or_none()
        if not isinstance(declared_consent_scope, str) or not declared_consent_scope.strip():
            await record_profile_projection_status(
                session, event_uuid=event_uuid, status=STATUS_FAILED,
                last_error="evidence_not_authorized_at_projection",
            )
            return
        await lock_consent_authorization(
            session, tenant_id=tenant_uuid, user_id=user_uuid,
            scope_name=declared_consent_scope,
        )
        # Evidence can expire while the consent authorization lock is held
        # by a competing transaction. Evaluate validity after acquisition.
        gate_now = datetime.utcnow()
        eligible_assertion = (
            await session.execute(
                select(MemoryAssertion.assertion_id)
                .join(MemoryEvent, eligible_assertion_event_join(gate_now))
                .where(
                    MemoryAssertion.assertion_id == assertion_uuid,
                    MemoryEvent.event_id == event_uuid,
                    recallable_memory_event(
                        tenant_id=tenant_uuid, user_id=user_uuid, now=gate_now,
                    ),
                )
                .with_for_update(read=True, of=(MemoryAssertion, MemoryEvent))
                .limit(1)
            )
        ).scalar_one_or_none()
        if eligible_assertion is None:
            # No new belief state may be derived from evidence that is not
            # currently authorized. The failure is durable so recovery and
            # reconciliation can observe it; the evidence ledger stays
            # intact.
            await record_profile_projection_status(
                session,
                event_uuid=event_uuid,
                status=STATUS_FAILED,
                last_error="evidence_not_authorized_at_projection",
            )
            return

        normalized_value = metadata.get("normalized_value")
        value: dict[str, Any] = {
            "value": normalized_value if normalized_value is not None else signal.text,
            "text": signal.text,
            "semantic_class": metadata.get("semantic_class"),
        }
        for key in (
            "preference_key",
            "scope",
            "domain",
            "project_id",
            "task_id",
            "task_type",
            "conversation_id",
            "session_id",
            "stability",
            "facet",
            "location",
            "cardinality",
        ):
            if metadata.get(key) is not None:
                value[key] = metadata.get(key)
        # Access-scope annotations are not semantic qualifiers. A "scope"
        # value of "user"/"global" describes where the assertion may be
        # used, not which belief slot it belongs to; leaving it in the
        # projected value would split one predicate into inconsistent slots
        # purely on classifier annotation variance (KPERSONAL-01H).
        if str(value.get("scope") or "").strip().casefold() in {"user", "global"}:
            value.pop("scope", None)
        if signal.keywords:
            value["keywords"] = list(signal.keywords)
        if signal.entities:
            value["entities"] = list(signal.entities)

        # Evidence events remain intact. ProfileFact is only a rebuildable
        # current-state projection and must not expire unrelated scoped
        # facts.
        candidate_rows = (
            await session.execute(
                select(ProfileFact)
                .where(
                    ProfileFact.tenant_id == tenant_uuid,
                    ProfileFact.user_id == user_uuid,
                    ProfileFact.category == category,
                    ProfileFact.attribute == attribute,
                    ProfileFact.valid_to.is_(None),
                )
                .order_by(ProfileFact.updated_at.desc())
                .with_for_update()
            )
        ).scalars().all()
        # Validate the incoming cardinality even when this user's profile
        # has no historical rows. Never let an unsupported cardinality
        # silently create an ungoverned unique projection slot.
        projection_key = profile_projection_key(
            tenant_id=str(tenant_uuid),
            user_id=str(user_uuid),
            category=category,
            attribute=attribute,
            value=value,
            source_event_id=str(event_uuid),
        )
        matches = [
            row for row in candidate_rows
            if self._same_profile_identity(existing=row.value, incoming=value)
        ]
        if len(matches) > 1:
            # Historical duplicate-current data requires evidence-aware
            # reconciliation, not an arbitrary "latest row wins" mutation.
            raise ValueError("multiple current profile facts share a logical slot")
        current = matches[0] if matches else None

        # BEL-07: mutation-bound compare-and-set. A governed resolution
        # binds its authenticated actor, conflict identity, canonical slot
        # and claim-bound expected active revision to THIS mutation. Inside
        # the lane lock the expected revision is re-checked before any
        # change to the belief: a stale or superseded request is rejected
        # here, before mutation -- never changed-then-failed. This is the
        # primary concurrency protection; the service's postcondition
        # verification stays as a secondary proof.
        if mutation_guard is not None:
            await self._enforce_mutation_guard(
                session,
                guard=mutation_guard,
                tenant_uuid=tenant_uuid,
                user_uuid=user_uuid,
                current=current,
            )

        cardinality = FactCardinality(
            value.get("cardinality") or FactCardinality.SINGLETON.value
        )
        incoming_value = value["value"]
        if not isinstance(incoming_value, str):
            # No fabricated value conversion for opaque projected objects.
            raise ValueError("profile belief value must be normalized text")
        modality = AssertionModality(
            metadata.get("assertion_modality", AssertionModality.ASSERTED.value)
        )
        incoming_evidence = ProfileProjectionEvidence(
            tenant_id=str(tenant_uuid), user_id=str(user_uuid),
            fact_key=projection_key, value=incoming_value,
            source_event_id=str(event_uuid), cardinality=cardinality,
            modality=modality,
        )
        existing_evidence = []
        if current is not None:
            old_value = current.value.get("value")
            if not isinstance(old_value, str):
                raise ValueError("existing profile belief value must be text")
            existing_evidence.append(ProfileProjectionEvidence(
                tenant_id=str(current.tenant_id),
                user_id=str(current.user_id),
                fact_key=projection_key, value=old_value,
                source_event_id=str(current.event_id),
                cardinality=FactCardinality(
                    current.value.get("cardinality")
                    or FactCardinality.SINGLETON.value
                ),
            ))
        resolution = resolve_profile_projection(
            incoming_evidence, existing_evidence,
            # Corrections must be identified by the canonical classifier on
            # direct user input, never by runtime metadata or recency.
            # trust_source_type is reserved for the governed conflict
            # resolution service (owner-confirmed evidence replay) and only
            # feeds this gate: the projection's persisted provenance stays
            # the canonical committed event's source type.
            explicit_correction=is_trusted_profile_correction(
                source_type=trust_source_type or source_type,
                signal_metadata=signal.metadata,
                merged_metadata=metadata,
            ),
        )
        if resolution.operation is MemoryOperation.QUARANTINE:
            # NeuroVault has already committed the immutable source event.
            # Never silently promote disputed or tentative evidence into
            # the current profile view. Retrieval keeps seeing the last
            # supported value, while the new evidence remains available
            # for review.
            #
            # KPERSONAL-01H Correction A: the operation is not the reason.
            # Only UNRESOLVED_CONFLICT between eligible asserted values is
            # a durable belief conflict. Uncertain, hypothetical, quoted
            # or otherwise non-asserted evidence stays reviewable in the
            # ledger without manufacturing a contradiction record.
            if resolution.reason is BeliefResolutionReason.UNRESOLVED_CONFLICT:
                try:
                    await record_belief_conflict(
                        session,
                        tenant_uuid=tenant_uuid,
                        user_uuid=user_uuid,
                        event_uuid=event_uuid,
                        incoming_assertion_id=uuid.UUID(str(memory_id)),
                        incoming_value=incoming_value,
                        incoming_text=signal.text,
                        incoming_confidence=confidence,
                        category=category,
                        attribute=attribute,
                        slot_qualifiers=self._slot_qualifiers(value),
                        cardinality=cardinality.value,
                        conflict_reason=resolution.reason.value,
                        active_fact=current,
                    )
                except ValueError:
                    # A malformed assertion identity cannot manufacture a
                    # conflict row. The projection lane records the
                    # failure durably so recovery and reconciliation can
                    # observe it.
                    await record_profile_projection_status(
                        session,
                        event_uuid=event_uuid,
                        status=STATUS_FAILED,
                        last_error="conflict_invalid_assertion_identity",
                    )
            else:
                await record_profile_projection_status(
                    session,
                    event_uuid=event_uuid,
                    status=STATUS_QUARANTINED_UNCERTAIN,
                )
            return
        if resolution.operation not in {
            MemoryOperation.CREATE, MemoryOperation.REINFORCE,
            MemoryOperation.SUPERSEDE,
        }:
            raise ValueError("unexpected profile belief resolution")
        value["belief_operation"] = resolution.operation.value
        value["belief_reason"] = resolution.reason.value

        valid_from = self._datetime(metadata.get("valid_from")) or datetime.utcnow()
        supersedes = None
        if current is not None:
            # A reinforcement rotates *projection provenance* to the latest
            # consented source event. It does not claim the belief changed.
            current.valid_to = valid_from
            current.updated_at = datetime.utcnow()
            supersedes = current.fact_id
            if resolution.operation is MemoryOperation.SUPERSEDE and current.event_id is not None:
                # Close active derived assertions for the superseded fact
                # so NeuroRecall does not return obsolete claims alongside
                # the new profile belief. The immutable memory_event
                # ledger remains intact.
                superseded_assertions = (
                    await session.execute(
                        select(MemoryAssertion)
                        .where(
                            MemoryAssertion.event_id == current.event_id,
                            MemoryAssertion.tenant_id == tenant_uuid,
                            MemoryAssertion.user_id == user_uuid,
                            MemoryAssertion.valid_to.is_(None),
                        )
                        .with_for_update()
                    )
                ).scalars().all()
                for obsolete in superseded_assertions:
                    obsolete.valid_to = valid_from

        session.add(
            ProfileFact(
                event_id=event_uuid,
                tenant_id=tenant_uuid,
                user_id=user_uuid,
                category=category,
                attribute=attribute,
                value=value,
                projection_key=projection_key,
                confidence=confidence,
                source_type=source_type,
                source_ref=source_ref,
                valid_from=valid_from,
                valid_to=self._datetime(metadata.get("valid_to")),
                supersedes=supersedes,
            )
        )
        if resolution.operation is MemoryOperation.SUPERSEDE:
            # An ordinary trusted chat correction reconciles affected open
            # conflicts for this slot: the disagreement they recorded
            # described the superseded belief. Ledger evidence stays
            # immutable; only the conflict lifecycle state advances with
            # durable provenance.
            await close_conflicts_for_slot(
                session,
                tenant_uuid=tenant_uuid,
                user_uuid=user_uuid,
                category=category,
                attribute=attribute,
                slot_qualifiers=self._slot_qualifiers(value),
                cardinality=cardinality.value,
                resolution_decision="superseded_by_correction",
                resolution_event_uuid=event_uuid,
                resolution_note="belief superseded by trusted explicit correction",
            )
        await record_profile_projection_status(
            session,
            event_uuid=event_uuid,
            status=STATUS_COMPLETED,
        )

    @staticmethod
    def _slot_qualifiers(value: dict[str, Any]) -> dict[str, str]:
        """Canonical slot qualifier identity from a projected profile value.

        Access-scope annotations ("user", "global") are not semantic
        qualifiers and must not partition conflict identity: the same
        predicate is one belief slot regardless of how the classifier
        annotated access scope on individual events.
        """
        return {
            name: str(value[name])
            for name in PROFILE_PROJECTION_QUALIFIERS
            if value.get(name) is not None
            and str(value[name]).strip()
            and str(value[name]).strip().casefold() not in {"user", "global"}
        }

    @staticmethod
    async def _enforce_mutation_guard(
        session: Any,
        *,
        guard: dict[str, Any],
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        current: ProfileFact | None,
    ) -> None:
        """Enforce a conflict-resolution mutation guard at the CAS boundary.

        Runs inside the locked profile-lane transaction, before any belief
        mutation. The guard binds the authenticated tenant/user, the
        conflict identity, the claim token and the claim-bound expected
        active fact revision. Any mismatch raises
        :class:`BeliefMutationRejected` so the whole projection
        transaction rolls back without changing a fact, closing a conflict,
        or issuing a receipt.
        """
        if (
            str(guard.get("tenant_id") or "") != str(tenant_uuid)
            or str(guard.get("user_id") or "") != str(user_uuid)
        ):
            raise BeliefMutationRejected("guard_scope_mismatch")
        expected_fact_id = str(guard.get("expected_active_fact_id") or "")
        current_fact_id = str(current.fact_id) if current is not None else None
        if not expected_fact_id or current_fact_id != expected_fact_id:
            raise BeliefMutationRejected("stale_active_revision")
        try:
            contradiction_ref = uuid.UUID(str(guard.get("contradiction_id")))
        except (TypeError, ValueError):
            raise BeliefMutationRejected("guard_conflict_identity_invalid") from None
        claim_row = (
            await session.execute(
                select(ContradictionEvent)
                .where(ContradictionEvent.contradiction_id == contradiction_ref)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if (
            claim_row is None
            or str(claim_row.tenant_id) != str(tenant_uuid)
            or str(claim_row.user_id) != str(user_uuid)
        ):
            raise BeliefMutationRejected("conflict_not_found")
        if claim_row.resolution_status == "resolved":
            # Someone (a racing correction or a prior winner) already
            # closed this relationship; this request must not mutate
            # under it.
            raise BeliefMutationRejected("conflict_already_resolved")
        claim = parse_resolution_claim(claim_row.resolution_note)
        if claim is None or str(claim.get("token") or "") != str(guard.get("claim_token") or ""):
            raise BeliefMutationRejected("resolution_claim_lost")

    @staticmethod
    def _profile_projection_lock_id(
        *, tenant_id: str, user_id: str, category: str, attribute: str,
    ) -> int:
        """Stable signed 64-bit transaction lock ID, scoped to a profile lane.

        Use deterministic UTF-8 hashing rather than Python's per-process
        hash. No user data is persisted by this key. A collision only
        serializes unrelated lanes, never crosses tenant data boundaries.
        """
        payload = "\x1f".join((
            tenant_id, user_id, category.strip().casefold(),
            attribute.strip().casefold(),
        )).encode("utf-8")
        return int.from_bytes(
            hashlib.sha256(payload).digest()[:8], "big", signed=True,
        )

    @staticmethod
    def _same_profile_identity(
        *, existing: Any, incoming: dict[str, Any],
    ) -> bool:
        """Compare projection slots via the canonical core identity adapter."""
        # Fail closed on malformed *incoming* semantics even if a legacy
        # row is present. Invalid historical rows are preserved for
        # reconciliation.
        incoming_slot = profile_projection_slot(incoming)
        if incoming_slot is None:
            return False
        if not isinstance(existing, dict):
            return False
        try:
            previous_slot = profile_projection_slot(existing)
        except ValueError:
            return False
        return previous_slot is not None and previous_slot == incoming_slot

    async def _project_goal(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any],
    ) -> None:
        exists = (
            await session.execute(
                select(MemoryUserGoal.goal_id)
                .where(MemoryUserGoal.event_id == event_uuid)
                .limit(1)
            )
        ).scalar_one_or_none()
        if exists is not None:
            return

        session.add(
            MemoryUserGoal(
                event_id=event_uuid,
                tenant_id=tenant_uuid,
                user_id=user_uuid,
                description=str(metadata.get("description") or signal.text),
                goal_type=str(metadata.get("goal_type") or "explicit"),
                lifecycle_state=str(metadata.get("lifecycle_state") or "active"),
                confidence=confidence,
                source_type=source_type,
                source_ref=source_ref,
                target_text=self._optional_text(metadata.get("target_text")),
                target_at=self._datetime(metadata.get("target_at")),
                valid_from=self._datetime(metadata.get("valid_from"))
                or datetime.utcnow(),
                valid_to=self._datetime(metadata.get("valid_to")),
                metadata_payload=metadata,
            )
        )

    async def _project_prospective_item(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any],
    ) -> None:
        exists = (
            await session.execute(
                select(MemoryProspectiveItem.prospective_id)
                .where(MemoryProspectiveItem.event_id == event_uuid)
                .limit(1)
            )
        ).scalar_one_or_none()
        if exists is not None:
            return

        temporal_text = self._optional_text(metadata.get("temporal_text"))
        target_at = self._datetime(metadata.get("target_at"))
        if target_at is None and temporal_text:
            reference = self._datetime(metadata.get("observed_at")) or datetime.utcnow()
            target_at = resolve_temporal_text(
                temporal_text,
                reference=reference,
            )

        session.add(
            MemoryProspectiveItem(
                event_id=event_uuid,
                tenant_id=tenant_uuid,
                user_id=user_uuid,
                event_type=str(metadata.get("event_type") or "user_event"),
                description=signal.text,
                temporal_text=temporal_text,
                target_at=target_at,
                lifecycle_state=str(metadata.get("lifecycle_state") or "dormant"),
                confidence=confidence,
                source_type=source_type,
                source_ref=source_ref,
                valid_from=self._datetime(metadata.get("valid_from"))
                or datetime.utcnow(),
                valid_to=self._datetime(metadata.get("valid_to")),
                metadata_payload=metadata,
            )
        )

    async def _transition_goal(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        metadata: dict[str, Any],
    ) -> None:
        target_state = str(metadata.get("target_state") or "").strip().casefold()
        target_description = str(
            metadata.get("target_description") or ""
        ).strip().casefold()
        if not target_state or not target_description:
            return

        rows = (
            await session.execute(
                select(MemoryUserGoal)
                .where(
                    MemoryUserGoal.tenant_id == tenant_uuid,
                    MemoryUserGoal.user_id == user_uuid,
                    MemoryUserGoal.lifecycle_state.in_(
                        ("active", "blocked", "paused", "at_risk", "satisfied")
                    ),
                    MemoryUserGoal.valid_to.is_(None),
                )
                .order_by(MemoryUserGoal.updated_at.desc())
                .limit(20)
            )
        ).scalars().all()

        candidates = [
            (self._text_overlap(target_description, row.description), row)
            for row in rows
        ]
        candidates = [item for item in candidates if item[0] > 0.0]
        if not candidates:
            return

        score, goal = max(candidates, key=lambda item: item[0])
        if score < 0.35 or not can_transition_goal(
            str(goal.lifecycle_state),
            target_state,
        ):
            return

        now = datetime.utcnow()
        goal.lifecycle_state = target_state
        goal.updated_at = now
        if target_state in {"completed", "abandoned", "superseded", "expired"}:
            goal.valid_to = now
        payload = dict(goal.metadata_payload or {})
        history = list(payload.get("lifecycle_history") or [])
        history.append(
            {
                "state": target_state,
                "reason": metadata.get("transition_reason"),
                "source_event_id": str(event_uuid),
                "source_text": signal.text,
                "observed_at": now.isoformat(),
            }
        )
        payload["lifecycle_history"] = history[-50:]
        goal.metadata_payload = payload

    async def _transition_prospective_item(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        metadata: dict[str, Any],
    ) -> None:
        target_state = str(metadata.get("target_state") or "").strip().casefold()
        event_type = str(metadata.get("event_type") or "").strip()
        if not target_state or not event_type:
            return

        rows = (
            await session.execute(
                select(MemoryProspectiveItem)
                .where(
                    MemoryProspectiveItem.tenant_id == tenant_uuid,
                    MemoryProspectiveItem.user_id == user_uuid,
                    MemoryProspectiveItem.event_type == event_type,
                    MemoryProspectiveItem.lifecycle_state.in_(
                        ("dormant", "ready", "triggered")
                    ),
                    MemoryProspectiveItem.valid_to.is_(None),
                )
                .order_by(MemoryProspectiveItem.updated_at.desc())
                .limit(2)
            )
        ).scalars().all()

        if len(rows) != 1:
            return
        item = rows[0]
        if not can_transition_prospective(
            str(item.lifecycle_state),
            target_state,
        ):
            return

        now = datetime.utcnow()
        item.lifecycle_state = target_state
        item.updated_at = now
        if target_state in {"completed", "cancelled", "superseded", "archived"}:
            item.valid_to = now
        payload = dict(item.metadata_payload or {})
        history = list(payload.get("lifecycle_history") or [])
        history.append(
            {
                "state": target_state,
                "reason": metadata.get("transition_reason"),
                "outcome": metadata.get("outcome"),
                "source_event_id": str(event_uuid),
                "source_text": signal.text,
                "observed_at": now.isoformat(),
            }
        )
        payload["lifecycle_history"] = history[-50:]
        if metadata.get("outcome") is not None:
            payload["outcome"] = metadata.get("outcome")
        item.metadata_payload = payload

    @staticmethod
    def _text_overlap(left: str, right: str) -> float:
        stop = {
            "the",
            "and",
            "for",
            "that",
            "this",
            "with",
            "from",
            "into",
            "trying",
            "working",
            "goal",
        }
        left_terms = {
            token
            for token in str(left).casefold().replace("-", " ").split()
            if len(token) >= 3 and token not in stop
        }
        right_terms = {
            token
            for token in str(right).casefold().replace("-", " ").split()
            if len(token) >= 3 and token not in stop
        }
        if not left_terms or not right_terms:
            return 0.0
        return len(left_terms & right_terms) / len(left_terms)

    async def _project_open_loop(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        confidence: float,
        source_type: str,
        source_ref: str | None,
        metadata: dict[str, Any],
    ) -> None:
        exists = (
            await session.execute(
                select(MemoryOpenLoop.open_loop_id)
                .where(MemoryOpenLoop.event_id == event_uuid)
                .limit(1)
            )
        ).scalar_one_or_none()
        if exists is not None:
            return

        session.add(
            MemoryOpenLoop(
                event_id=event_uuid,
                tenant_id=tenant_uuid,
                user_id=user_uuid,
                loop_type=str(metadata.get("loop_type") or "unfinished_work"),
                description=str(metadata.get("description") or signal.text),
                domain=self._optional_text(metadata.get("domain")),
                lifecycle_state=str(metadata.get("lifecycle_state") or "open"),
                confidence=confidence,
                source_type=source_type,
                source_ref=source_ref,
                target_text=self._optional_text(metadata.get("target_text")),
                target_at=self._datetime(metadata.get("target_at")),
                valid_from=self._datetime(metadata.get("valid_from"))
                or datetime.utcnow(),
                valid_to=self._datetime(metadata.get("valid_to")),
                metadata_payload=metadata,
            )
        )

    async def _transition_open_loop(
        self,
        *,
        session: Any,
        tenant_uuid: uuid.UUID,
        user_uuid: uuid.UUID,
        event_uuid: uuid.UUID,
        signal: MemorySignal,
        metadata: dict[str, Any],
    ) -> None:
        target_state = str(metadata.get("target_state") or "").strip().casefold()
        target_description = str(
            metadata.get("target_description") or ""
        ).strip().casefold()
        if not target_state:
            return
        if not target_description:
            return

        rows = (
            await session.execute(
                select(MemoryOpenLoop)
                .where(
                    MemoryOpenLoop.tenant_id == tenant_uuid,
                    MemoryOpenLoop.user_id == user_uuid,
                    MemoryOpenLoop.lifecycle_state == "open",
                    MemoryOpenLoop.valid_to.is_(None),
                )
                .order_by(MemoryOpenLoop.updated_at.desc())
                .limit(30)
            )
        ).scalars().all()

        candidates = [
            (self._text_overlap(target_description, row.description), row)
            for row in rows
        ]
        candidates = [item for item in candidates if item[0] >= 0.35]
        if not candidates:
            return

        _score, item = max(candidates, key=lambda pair: pair[0])
        if not can_transition_open_loop(
            str(item.lifecycle_state),
            target_state,
        ):
            return

        now = datetime.utcnow()
        item.lifecycle_state = target_state
        item.valid_to = now
        item.updated_at = now

        payload = dict(item.metadata_payload or {})
        history = list(payload.get("lifecycle_history") or [])
        history.append(
            {
                "state": target_state,
                "reason": metadata.get("transition_reason"),
                "source_event_id": str(event_uuid),
                "source_text": signal.text,
                "observed_at": now.isoformat(),
            }
        )
        payload["lifecycle_history"] = history[-50:]
        item.metadata_payload = payload

    async def _record_projection_statuses(
        self,
        *,
        event_uuid: uuid.UUID,
        results: dict[str, bool],
    ) -> None:
        for store, ok in results.items():
            await self._upsert_projection_status(event_uuid, store, ok)

    async def _upsert_projection_status(
        self,
        event_uuid: uuid.UUID,
        store: str,
        ok: bool,
    ) -> None:
        from ai_karen_engine.persistence.postgres import get_postgres_engine

        engine = get_postgres_engine()
        async with engine.get_async_session() as session:
            stmt = select(ProjectionStatus).where(
                ProjectionStatus.event_id == event_uuid,
                ProjectionStatus.target_store == store,
            )
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row is None:
                session.add(
                    ProjectionStatus(
                        event_id=event_uuid,
                        target_store=store,
                        status="completed" if ok else "failed",
                        retry_count=0,
                        last_error=None if ok else "projection_returned_false",
                    )
                )
            else:
                row.status = "completed" if ok else "failed"
                row.last_error = None if ok else "projection_returned_false"

    @staticmethod
    def _memory_type(signal_type: str) -> str:
        if signal_type in {"workflow", "procedure", "tool_use"}:
            return "procedural"
        if signal_type in {
            "identity_fact",
            "preference",
            "fact",
            "entity",
            "goal",
            "open_loop",
        }:
            return "semantic"
        return "episodic"

    @staticmethod
    def _listify(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            return [str(item) for item in value if str(item).strip()]
        return [str(value)] if str(value).strip() else []

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        text = str(value or "").strip()
        return text or None

    @staticmethod
    def _datetime(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value.replace(tzinfo=None) if value.tzinfo is not None else value
        if isinstance(value, str) and value:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed.replace(tzinfo=None) if parsed.tzinfo is not None else parsed
            except ValueError:
                return None
        return None

    @staticmethod
    def _uuid_or_default(value: Any, default: uuid.UUID) -> uuid.UUID:
        try:
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        except (TypeError, ValueError, AttributeError):
            return default


__all__ = ["PostgresDerivedMemoryProjector"]
