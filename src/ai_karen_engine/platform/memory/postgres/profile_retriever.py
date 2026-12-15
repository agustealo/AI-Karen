"""PostgreSQL profile-fact candidate retrieval for NeuroRecall."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import case, func, or_, select

from ai_karen_engine.core.intelligence.profile_attribute import (
    ProfileQueryIntent,
    requested_profile_attribute, requested_profile_query,
)
from ai_karen_engine.core.memory.neuro import decide_activation_mode
from ai_karen_engine.core.memory.types import (
    MemoryEntry,
    MemoryMetadata,
    MemoryNamespace,
    MemoryQuery,
    MemoryType,
    RecallCandidateBatch,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope

from .belief_conflict import (
    PROFILE_PROJECTION_STORE,
    STATUS_PENDING,
    STATUS_FAILED,
    _conflict_consumer_payload,
    active_fact_ids_for_conflicts,
    eligible_competing_items,
)
from .consent_filter import recallable_memory_event
from .ledger_models import ContradictionEvent, MemoryEvent, ProfileFact, ProjectionStatus


class PostgresProfileRecallRetriever:
    """Return current profile facts as scoped NeuroRecall candidates."""

    # NeuroRecall targeted-strategy marker: this source alone can certify an
    # exact personal predicate when its batch-completeness receipt holds.
    PREDICATE_SOURCE = "profile_fact"

    async def recall(self, query: MemoryQuery) -> list[MemoryEntry]:
        # KPERSONAL-01H: consume the interpretation resolved once by the
        # retrieval authority (NeuroRecall) through the MemoryQuery contract.
        # Direct retriever callers without a resolved interpretation retain
        # the deterministic intelligence-owned fallback below.
        resolved = getattr(query, "resolved_profile_query", None)
        if isinstance(resolved, dict):
            intent = ProfileQueryIntent(
                attribute=resolved.get("attribute"),
                qualifiers=tuple(
                    (str(pair[0]), str(pair[1]))
                    for pair in (resolved.get("qualifiers") or [])
                    if isinstance(pair, (list, tuple)) and len(pair) == 2
                ),
                unsupported_context=resolved.get("unsupported_context"),
            )
        else:
            intent = requested_profile_query(query.text or "")
        preferred_attribute = intent.attribute or self._preferred_attribute(query.text or "")
        if intent.unsupported_context:
            # The current profile projection cannot answer historical or
            # unresolved named-context questions. Never return global rows.
            return []
        if preferred_attribute is None:
            activation = decide_activation_mode(query=query.text or "", has_profile=True)
            if (
                activation.mode.value not in {"profile", "deep"}
                and not self._looks_like_profile_query(query.text or "")
            ):
                return []

        try:
            tenant_uuid = uuid.UUID(str(query.tenant_id or ""))
            user_uuid = uuid.UUID(str(query.user_id or ""))
        except ValueError:
            return []

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        top_k = min(max(int(query.top_k or 10), 1), 50)
        async with async_transaction_scope(tenant_id=str(query.tenant_id)) as session:
            stmt = (
                select(ProfileFact, MemoryEvent.source_type, MemoryEvent.source_ref)
                .join(MemoryEvent, MemoryEvent.event_id == ProfileFact.event_id)
                .where(
                    ProfileFact.tenant_id == tenant_uuid,
                    ProfileFact.user_id == user_uuid,
                    recallable_memory_event(
                        tenant_id=tenant_uuid, user_id=user_uuid, now=now,
                    ),
                    or_(ProfileFact.valid_from.is_(None), ProfileFact.valid_from <= now),
                    # Superseded or expired facts must never compete with the active value.
                    # Temporary facts remain eligible until their explicit validity window closes.
                    or_(ProfileFact.valid_to.is_(None), ProfileFact.valid_to > now),
                )
                .order_by(
                    *(
                        [case((ProfileFact.attribute == preferred_attribute, 0), else_=1)]
                        if preferred_attribute else []
                    ),
                    ProfileFact.confidence.desc(),
                    ProfileFact.updated_at.desc(),
                )
                .limit(top_k + 1)
            )
            if preferred_attribute is not None:
                # An exact resolved predicate (favorite_*, preferred_name,
                # current_location, personal_relation.*, ...) must filter in
                # SQL before LIMIT. Ordering alone lets unrelated facts fill
                # the bounded batch and crowd the requested fact out, which
                # then invalidates batch completeness downstream. Broad
                # profile summaries (no resolved attribute) stay unfiltered.
                stmt = stmt.where(ProfileFact.attribute == preferred_attribute)
            if intent.qualifiers:
                # Narrow before LIMIT: a global high-ranked profile fact must
                # not crowd a project/task-specific answer out of recall.
                for key, expected in intent.qualifiers:
                    stmt = stmt.where(
                        func.lower(ProfileFact.value[key].astext) == expected
                    )
            rows = (await session.execute(stmt)).all()

            # KPERSONAL-01H: an empty contradiction table is never proof of
            # conflict absence, and an open conflict for the requested
            # predicate must always be disclosed. Scope the read to the
            # attributes actually in play for this query.
            conflict_attributes = {
                str(row[0].attribute) for row in rows
            }
            if preferred_attribute:
                conflict_attributes.add(str(preferred_attribute))
            conflicts_by_attribute: dict[str, list] = {}
            conflict_payloads_by_id: dict[str, dict[str, Any]] = {}
            if conflict_attributes:
                conflict_rows = (
                    await session.execute(
                        select(ContradictionEvent)
                        .where(
                            ContradictionEvent.tenant_id == tenant_uuid,
                            ContradictionEvent.user_id == user_uuid,
                            ContradictionEvent.attribute.in_(list(conflict_attributes)),
                            ContradictionEvent.resolution_status.in_(("open", "deferred")),
                        )
                        .order_by(ContradictionEvent.created_at.desc())
                    )
                ).scalars().all()
                for conflict_row in conflict_rows:
                    conflicts_by_attribute.setdefault(
                        str(conflict_row.attribute), []
                    ).append(conflict_row)
                # BEL-06: competing-value snapshots are provenance from
                # recording time. Re-filter against current consent and
                # validity so revoked/expired/deleted evidence is never
                # disclosed through recall; conflicts whose every
                # competing assertion is ineligible are not disclosed.
                eligible_items = await eligible_competing_items(
                    session, conflict_rows,
                )
                active_fact_ids = await active_fact_ids_for_conflicts(
                    session, conflict_rows,
                )
                for conflict_row in conflict_rows:
                    items = eligible_items.get(str(conflict_row.contradiction_id)) or []
                    if not items:
                        continue
                    conflict_payloads_by_id[str(conflict_row.contradiction_id)] = (
                        _conflict_consumer_payload(
                            conflict_row,
                            competing_items=items,
                            active_fact_id=active_fact_ids.get(
                                str(conflict_row.contradiction_id)
                            ),
                        )
                    )

            # Committed evidence awaiting belief resolution is pending by
            # definition. A failed or pending relational projection status
            # for this predicate must downgrade the answer to incomplete.
            pending_stmt = (
                select(ProjectionStatus.event_id)
                .join(MemoryEvent, MemoryEvent.event_id == ProjectionStatus.event_id)
                .where(
                    ProjectionStatus.target_store == PROFILE_PROJECTION_STORE,
                    ProjectionStatus.status.in_((STATUS_PENDING, STATUS_FAILED)),
                    MemoryEvent.tenant_id == tenant_uuid,
                    MemoryEvent.user_id == user_uuid,
                )
                .limit(5)
            )
            if preferred_attribute:
                pending_stmt = pending_stmt.where(
                    func.lower(
                        MemoryEvent.payload["metadata"]["custom"]["signal_semantics"][
                            "attribute"
                        ].astext
                    )
                    == str(preferred_attribute).casefold()
                )
            pending_ids = (
                await session.execute(pending_stmt)
            ).scalars().all()

            # A committed profile-relevant event with no ProfileFact row and
            # no terminal relational status is pending by definition — this
            # closes the crash window between evidence persistence and
            # projection (KPERSONAL-01H Correction C).
            if preferred_attribute and not pending_ids:
                fact_event_ids = select(ProfileFact.event_id).where(
                    ProfileFact.tenant_id == tenant_uuid,
                    ProfileFact.user_id == user_uuid,
                )
                terminal_status_event_ids = select(ProjectionStatus.event_id).where(
                    ProjectionStatus.target_store == PROFILE_PROJECTION_STORE,
                    ProjectionStatus.status.in_(
                        ("completed", "conflict_recorded", "quarantined_uncertain")
                    ),
                )
                unprojected_stmt = (
                    select(MemoryEvent.event_id)
                    .where(
                        MemoryEvent.tenant_id == tenant_uuid,
                        MemoryEvent.user_id == user_uuid,
                        MemoryEvent.event_type == "memory_persisted",
                        MemoryEvent.consent_state == "granted",
                        MemoryEvent.event_id.not_in(fact_event_ids),
                        MemoryEvent.event_id.not_in(terminal_status_event_ids),
                        func.lower(
                            MemoryEvent.payload["metadata"]["custom"][
                                "signal_semantics"
                            ]["attribute"].astext
                        )
                        == str(preferred_attribute).casefold(),
                    )
                    .limit(5)
                )
                unprojected_ids = (
                    await session.execute(unprojected_stmt)
                ).scalars().all()
                pending_ids = list(pending_ids) + [
                    value for value in unprojected_ids if value not in pending_ids
                ]

        conflict_disclosure: dict[str, dict[str, Any]] = {}
        for attribute_key, conflict_list in conflicts_by_attribute.items():
            payloads = [
                conflict_payloads_by_id[str(c.contradiction_id)]
                for c in conflict_list
                if str(c.contradiction_id) in conflict_payloads_by_id
            ]
            if not payloads:
                continue
            conflict_disclosure[attribute_key] = {
                "contradiction_ids": [c["contradiction_id"] for c in payloads],
                "conflicts": payloads,
            }

        # Inspect one extra row before provenance filtering. Neither a full
        # bounded page nor discarded source mismatches establish exhaustion.
        candidates = [
            self._entry(row, query, source_type, source_ref,
                        conflict_disclosure=conflict_disclosure)
            for row, source_type, source_ref in rows[:top_k]
            # A projection cannot override canonical event origin. Any
            # discrepancy is quarantined at the read boundary.
            if row.source_type == source_type and row.source_ref == source_ref
        ]

        # When no active fact answers the predicate but durable open
        # conflicts do, surface the attributable competing values explicitly.
        # Each conflict-derived candidate carries CONFIRMED contradiction
        # metadata so evidence sufficiency cannot certify a stale belief.
        if not candidates and conflict_disclosure:
            disclosed_attributes = (
                [str(preferred_attribute)]
                if preferred_attribute and str(preferred_attribute) in conflict_disclosure
                else list(conflict_disclosure)
            )
            for attribute_key in disclosed_attributes:
                disclosure = conflict_disclosure[attribute_key]
                for payload in disclosure["conflicts"]:
                    for value_item in payload["competing_values"]:
                        if not value_item.get("value"):
                            continue
                        candidates.append(self._conflict_entry(
                            query=query,
                            attribute=attribute_key,
                            value=str(value_item["value"]),
                            payload=payload,
                            disclosure=disclosure,
                        ))

        source_receipt: dict[str, Any] = {
            "open_conflict_attributes": sorted(conflict_disclosure),
        }
        if pending_ids:
            source_receipt["projection_pending"] = True
            source_receipt["projection_pending_event_ids"] = [
                str(value) for value in pending_ids
            ]
        return RecallCandidateBatch(
            candidates,
            complete=len(rows) <= top_k and len(candidates) == len(rows),
            source_receipt=source_receipt,
        )

    @staticmethod
    def _preferred_attribute(text: str) -> str | None:
        """Consume the intelligence-owned query interpretation."""
        return requested_profile_attribute(text)

    @staticmethod
    def _looks_like_profile_query(text: str) -> bool:
        q = text.casefold()
        cues = (
            "who am i",
            "about myself",
            "tell me about myself",
            "about me",
            "my name",
            "what is my name",
            "hats my name",
            "hat's my name",
            "what's my name",
            "remember my name",
            "my preference",
            "my preferences",
            "favorite",
            "my birthday",
            "what do you know about me",
            "how do i like",
            "my style",
            "my wife",
            "my husband",
            "my partner",
            "my spouse",
            "my family",
            "where do i work",
            "where i work",
            "work location",
            "my workplace",
            "who do i work for",
            "what do i do for work",
            "my job",
            "my occupation",
            "my skills",
            "what am i good at",
            "my routine",
            "what do i usually",
            "my project",
            "what am i working on",
            "my interests",
            "what am i interested in",
            "what do i follow",
            "where am i from",
            "where i'm from",
            "where im from",
            "where was i born",
            "where do i live",
            "where am i based",
            "where am i currently",
            "where am i right now",
            "my birthplace",
            "my hometown",
            "current location",
            "where i live",
            "where i'm from",
            "i already told you",
            "travel plan",
            "trip",
        )
        return any(cue in q for cue in cues)

    @staticmethod
    def _entry(
        row: ProfileFact,
        query: MemoryQuery,
        canonical_source_type: str | None = None,
        canonical_source_ref: str | None = None,
        *,
        conflict_disclosure: dict[str, dict[str, Any]] | None = None,
    ) -> MemoryEntry:
        value = row.value
        if isinstance(value, dict) and "value" in value:
            fact_value = value["value"]
        else:
            fact_value = value
        rendered = (
            fact_value
            if isinstance(fact_value, str)
            else json.dumps(fact_value, ensure_ascii=False, sort_keys=True)
        )
        content = f"{row.attribute}: {rendered}"
        created_at = row.created_at or datetime.utcnow()
        disclosure = (conflict_disclosure or {}).get(str(row.attribute))
        custom = {
                "source_store": "postgres",
                "memory_class": "semantic",
                "profile_fact_id": str(row.fact_id),
                "event_id": str(row.event_id),
                "category": row.category,
                "attribute": row.attribute,
                # These are source projection annotations, not authorization.
                # RuntimePolicy still owns evidence-use permission.
                "cardinality": (
                    value.get("cardinality", "singleton")
                    if isinstance(value, dict) else "singleton"
                ),
                "semantic_scope": (
                    {
                        key: value[key]
                        for key in (
                            "scope", "domain", "facet", "project_id",
                            "task_id", "task_type", "location",
                        )
                        if key in value
                    }
                    if isinstance(value, dict) else {}
                ),
                "valid_from": row.valid_from.isoformat() if row.valid_from else None,
                "valid_to": row.valid_to.isoformat() if row.valid_to else None,
                "semantic_similarity": 0.55,
                "lexical_match": 0.35,
                "freshness": 1.0,
                "source_trust": 1.0,
                "tenant_match": 1.0,
                "provenance": {
                    "store": "postgres",
                    "record_type": "profile_fact",
                    "fact_id": str(row.fact_id),
                    "event_id": str(row.event_id),
                    "source_type": canonical_source_type,
                    "source_ref": canonical_source_ref,
                },
            }
        if disclosure:
            # An open durable conflict for this exact predicate is disclosed
            # on every candidate that could otherwise certify the stale
            # belief. Values and identity come from contradiction_event.
            custom["profile_conflicts"] = disclosure["conflicts"]
            custom["contradiction_ids"] = disclosure["contradiction_ids"]
        metadata_kwargs: dict[str, Any] = {}
        if disclosure:
            metadata_kwargs = {
                "contradiction_status": "confirmed",
                "conflicting_evidence_ids": list(disclosure["contradiction_ids"]),
                "contradiction_reason_codes": ["unresolved_profile_conflict"],
            }
        metadata = MemoryMetadata(
            tenant_id=str(row.tenant_id),
            user_id=str(row.user_id),
            conversation_id=query.conversation_id,
            session_id=getattr(query, "session_id", None),
            source="postgres_profile_fact",
            custom=custom,
            **metadata_kwargs,
        )
        return MemoryEntry(
            id=str(row.fact_id),
            content=content,
            memory_type=MemoryType.SEMANTIC,
            namespace=MemoryNamespace.LONG_TERM,
            timestamp=created_at,
            created_at=created_at,
            updated_at=row.updated_at or created_at,
            expires_at=(
                row.valid_to.replace(tzinfo=timezone.utc)
                if row.valid_to is not None and row.valid_to.tzinfo is None
                else row.valid_to
            ),
            relevance=0.55,
            confidence=float(row.confidence or 0.0),
            importance=7.0,
            metadata=metadata,
        )

    @staticmethod
    def _conflict_entry(
        *,
        query: MemoryQuery,
        attribute: str,
        value: str,
        payload: dict[str, Any],
        disclosure: dict[str, Any],
    ) -> MemoryEntry:
        """Attribute conflict-derived candidate for an unanswered predicate.

        Surfaced only when no active fact answers the requested attribute and
        durable open conflicts exist. Carries the real competing value and
        the contradiction identity so downstream evidence sufficiency returns
        an explicit contradictory outcome instead of silently missing.
        """
        now = datetime.utcnow()
        contradiction_id = str(payload.get("contradiction_id") or uuid.uuid4())
        return MemoryEntry(
            id=f"conflict:{contradiction_id}:{str(value).strip().casefold()[:48]}",
            content=f"{attribute}: {value}",
            memory_type=MemoryType.SEMANTIC,
            namespace=MemoryNamespace.LONG_TERM,
            timestamp=now,
            created_at=now,
            updated_at=now,
            relevance=0.55,
            confidence=1.0,
            importance=7.0,
            metadata=MemoryMetadata(
                tenant_id=str(query.tenant_id),
                user_id=str(query.user_id),
                conversation_id=query.conversation_id,
                session_id=getattr(query, "session_id", None),
                source="postgres_profile_conflict",
                contradiction_status="confirmed",
                conflicting_evidence_ids=list(disclosure["contradiction_ids"]),
                contradiction_reason_codes=["unresolved_profile_conflict"],
                custom={
                    "source_store": "postgres",
                    "memory_class": "semantic",
                    "record_type": "profile_conflict",
                    "profile_fact_id": None,
                    "event_id": None,
                    "category": payload.get("category") or "preference",
                    "attribute": attribute,
                    "cardinality": payload.get("cardinality") or "singleton",
                    "semantic_scope": {},
                    "profile_conflicts": disclosure["conflicts"],
                    "contradiction_ids": disclosure["contradiction_ids"],
                },
            ),
        )


__all__ = ["PostgresProfileRecallRetriever"]
