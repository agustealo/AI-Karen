"""Runtime-owned evidence sufficiency for personal facts.

Consumes only RuntimePolicy-authorized CognitiveContext. This module never
retrieves evidence, chooses a provider, or authorizes a memory operation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

from ai_karen_engine.core.memory.semantic_contract import FactCardinality

from ai_karen_engine.core.context.contracts import (
    CognitiveContext, EvidenceContradictionStatus, EvidenceFactSemantics,
    EvidenceSource,
)


class EvidenceSufficiencyStatus(str, Enum):
    SUPPORTED = "supported"
    SUPPORTED_SET = "supported_set"
    AMBIGUOUS = "ambiguous"
    MISSING = "missing"
    CONTRADICTORY = "contradictory"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class EvidenceSufficiency:
    status: EvidenceSufficiencyStatus
    attribute: str | None
    value: str | None = None
    evidence_ids: tuple[str, ...] = ()
    values: tuple[str, ...] = ()
    reason: str = ""

    @property
    def may_assert(self) -> bool:
        return self.status in {EvidenceSufficiencyStatus.SUPPORTED, EvidenceSufficiencyStatus.SUPPORTED_SET}


def _memory_recall_degraded(context: CognitiveContext) -> bool:
    metadata = getattr(context, "metadata", {})
    health = metadata.get("memory_retrieval_health")
    return (
        bool(metadata.get("memory_degraded"))
        or metadata.get("memory_recall_status") in ("degraded", "failed", "unavailable", "error")
        or (isinstance(health, dict) and health.get("status") == "degraded")
    )


def _profile_candidate_ids(context: CognitiveContext) -> set[str]:
    return {
        item.evidence_id
        for item in context.evidence
        if item.source is EvidenceSource.MEMORY
        and item.scope is not None
        and item.scope.tenant_id == context.tenant_id
        and item.scope.user_id == context.user_id
        and isinstance(getattr(item, "fact_semantics", None), EvidenceFactSemantics)
    }


def _profile_batch_incomplete(context: CognitiveContext) -> bool:
    """A source receipt must survive both database and final context bounds."""
    health = getattr(context, "metadata", {}).get("memory_retrieval_health")
    if not isinstance(health, dict):
        return False
    rows = health.get("source_health")
    if not isinstance(rows, (list, tuple)):
        return False
    profiles = [
        row for row in rows
        if isinstance(row, dict) and row.get("retriever") == "PostgresProfileRecallRetriever"
    ]
    if not profiles:
        return False
    if len(profiles) != 1:
        return True
    row = profiles[0]
    count = row.get("candidate_count")
    # KPERSONAL-01H: committed evidence awaiting belief resolution (or a
    # failed relational projection) means the belief state is not fully
    # reconciled. An answer certified from that state would be incomplete.
    if row.get("projection_pending") is True:
        return True
    return (
        row.get("candidate_batch_complete") is not True
        or type(count) is not int
        or count != len(_profile_candidate_ids(context))
    )


def _profile_sources_completed(context: CognitiveContext) -> bool:
    """A known unrelated failure cannot invalidate an independently typed fact.

    The receipt comes from runtime context assembly, never from candidate
    metadata. Unknown/missing/duplicate sources cannot establish completeness.
    """
    metadata = getattr(context, "metadata", {})
    if metadata.get("memory_recall_status") != "degraded":
        return False
    health = metadata.get("memory_retrieval_health")
    if not isinstance(health, dict):
        return False
    rows = health.get("source_health")
    if not isinstance(rows, (list, tuple)) or not rows:
        return False
    statuses = {}
    for row in rows:
        if not isinstance(row, dict):
            return False
        name, status = row.get("retriever"), row.get("status")
        if not isinstance(name, str) or name in statuses or status not in (
            "success", "failed", "timeout",
        ):
            return False
        statuses[name] = status
    required = {"PostgresProfileRecallRetriever", "PostgresRecallRetriever", "HybridRetrievalRouter"}
    unrelated = {
        "PostgresProceduralRecallRetriever", "PostgresUserStateRecallRetriever",
    }
    # A successful retriever is not proof that fusion, authorization,
    # deduplication and the final top-k preserved every profile candidate.
    # Do not certify a singleton or set from a lossy degraded batch.
    return (
        not _profile_batch_incomplete(context)
        and bool(_profile_candidate_ids(context))
        and set(statuses) == required | unrelated
        and all(statuses.get(name) == "success" for name in required)
        and any(status != "success" for status in statuses.values())
    )


def evaluate_personal_evidence(
    context: CognitiveContext | None,
    *,
    tenant_id: str,
    user_id: str,
    attribute: str | None,
    now: datetime | None = None,
    cardinality: FactCardinality | None = None,
    query_scope: tuple[tuple[str, str], ...] = (),
) -> EvidenceSufficiency:
    """Return a fact only if authorized, attributable, current and unopposed.

    A missing/ambiguous attribute never maps to a convenient neighbor such as
    upbringing when the question asks about birthplace or origin.
    """
    if not attribute:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS, None, reason="attribute_unresolved"
        )
    if (
        context is None
        or context.tenant_id != tenant_id
        or context.user_id != user_id
        or EvidenceSource.MEMORY.value not in context.authorized_sources
        or EvidenceSource.MEMORY.value in context.denied_sources
    ):
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.MISSING, attribute, reason="memory_not_authorized_or_resolved"
        )
    degraded = _memory_recall_degraded(context)
    if EvidenceSource.MEMORY.value in context.unresolved_sources:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS if degraded else EvidenceSufficiencyStatus.MISSING,
            attribute,
            reason="incomplete_memory_retrieval" if degraded else "memory_not_authorized_or_resolved",
        )

    # Query scope is supplied by CORTEX's typed interpretation, not by
    # source/model metadata. Only exact project/task identities are supported.
    if (
        not isinstance(query_scope, tuple)
        or len(query_scope) > 1
        or any(
            not isinstance(part, tuple) or len(part) != 2
            or part[0] not in {"project_id", "task_id"}
            or not isinstance(part[1], str)
            or not part[1] or len(part[1]) > 64
            for part in query_scope
        )
    ):
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
            reason="invalid_query_scope",
        )
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    prefix = f"{attribute}: "
    live: list[tuple[str, str, EvidenceFactSemantics | None]] = []
    expired_ids: list[str] = []
    future_ids: list[str] = []
    conflict_ids: list[str] = []
    excluded_scoped_ids: list[str] = []

    for evidence in context.evidence:
        if (
            evidence.source is not EvidenceSource.MEMORY
            or evidence.scope is None
            or evidence.scope.tenant_id != tenant_id
            or evidence.scope.user_id != user_id
            or not evidence.content.startswith(prefix)
        ):
            continue
        value = evidence.content[len(prefix):].strip()
        if not value or len(value) > 120 or "\n" in value:
            continue
        semantics = getattr(evidence, "fact_semantics", None)
        projected = semantics if isinstance(semantics, EvidenceFactSemantics) else None
        qualifiers = dict(projected.semantic_scope) if projected else {}
        context_keys = {"project_id", "task_id", "task_type", "location", "scope"}
        source_context = {
            key: val for key, val in qualifiers.items()
            if key in context_keys and val not in {"global", "user"}
        }
        if query_scope:
            # Only evidence independently typed by the governed profile
            # projection may satisfy a scoped question. No free-text matching.
            if (
                not projected
                or any(qualifiers.get(key) != value for key, value in query_scope)
                or any(key not in dict(query_scope) for key in source_context)
            ):
                excluded_scoped_ids.append(evidence.evidence_id)
                continue
        elif (
            source_context
            or (projected and projected.cardinality is FactCardinality.SCOPED_SINGLETON)
        ):
            excluded_scoped_ids.append(evidence.evidence_id)
            continue
        effective_from = evidence.temporal.effective_from
        if effective_from is not None:
            if effective_from.tzinfo is None:
                effective_from = effective_from.replace(tzinfo=timezone.utc)
            if effective_from > current:
                future_ids.append(evidence.evidence_id)
                continue
        expired = False
        for deadline in (evidence.temporal.expires_at, evidence.temporal.effective_until):
            if deadline is not None:
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
                if deadline <= current:
                    expired = True
                    break
        if expired:
            expired_ids.append(evidence.evidence_id)
            continue
        if evidence.contradiction.status in {
            EvidenceContradictionStatus.CONFIRMED,
            EvidenceContradictionStatus.POSSIBLE,
        }:
            conflict_ids.append(evidence.evidence_id)
            continue
        live.append((evidence.evidence_id, value, projected))

    if conflict_ids:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.CONTRADICTORY, attribute,
            evidence_ids=tuple(conflict_ids), reason="flagged_contradiction",
        )
    if _profile_batch_incomplete(context) or (degraded and not (
        live
        and _profile_sources_completed(context)
        and all(item[2] is not None and item[2].attribute == attribute for item in live)
    )):
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
            evidence_ids=tuple(item[0] for item in live),
            reason="incomplete_memory_retrieval",
        )
    if live:
        if cardinality is None:
            # Only typed, source-validated profile projections can teach
            # runtime about SET or scoped cardinality. Ordinary snippets
            # and legacy rows retain the conservative singleton behavior.
            projected = [item[2] for item in live if item[2] is not None]
            if projected:
                if (
                    len(projected) != len(live)
                    or any(item.attribute != attribute for item in projected)
                    or len({item.cardinality for item in projected}) != 1
                    or len({item.semantic_scope for item in projected}) != 1
                ):
                    return EvidenceSufficiency(
                        EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
                        evidence_ids=tuple(item[0] for item in live),
                        reason="mixed_or_unverified_profile_semantics",
                    )
                cardinality = projected[0].cardinality
                # A scoped fact cannot answer a global question merely
                # because it was the only value retrieved. Query-scope
                # matching needs a separately governed, typed query intent.
                # Until available, never globalize project/task/location
                # preferences or scoped singletons.
                scope = dict(projected[0].semantic_scope)
                if (
                    not query_scope and (
                        cardinality is FactCardinality.SCOPED_SINGLETON
                        or any(
                            scope.get(key) and scope[key] not in {"global", "user"}
                            for key in ("scope", "project_id", "task_id", "task_type", "location")
                        )
                    )
                ):
                    return EvidenceSufficiency(
                        EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
                        evidence_ids=tuple(item[0] for item in live),
                        reason="scoped_fact_requires_query_scope",
                    )
            else:
                cardinality = FactCardinality.SINGLETON
        if cardinality is FactCardinality.SET:
            distinct: dict[str, str] = {}
            for _evidence_id, value, _semantics in live:
                distinct.setdefault(value.casefold(), value)
            return EvidenceSufficiency(
                EvidenceSufficiencyStatus.SUPPORTED_SET, attribute,
                evidence_ids=tuple(item[0] for item in live),
                values=tuple(distinct.values()),
                reason="authorized_set_memory_evidence",
            )
        values = {value.casefold() for _, value, _semantics in live}
        if len(values) > 1:
            return EvidenceSufficiency(
                EvidenceSufficiencyStatus.CONTRADICTORY, attribute,
                evidence_ids=tuple(item[0] for item in live), reason="conflicting_values",
            )
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.SUPPORTED, attribute,
            value=live[0][1],
            evidence_ids=tuple(item[0] for item in live),
            reason="authorized_memory_evidence",
        )
    if excluded_scoped_ids:
        return EvidenceSufficiency(
            (
                EvidenceSufficiencyStatus.MISSING if query_scope
                else EvidenceSufficiencyStatus.AMBIGUOUS
            ), attribute,
            evidence_ids=tuple(excluded_scoped_ids),
            reason=(
                "no_matching_scoped_evidence" if query_scope
                else "scoped_fact_requires_query_scope"
            ),
        )
    if expired_ids:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.EXPIRED, attribute,
            evidence_ids=tuple(expired_ids), reason="no_current_evidence",
        )
    if future_ids:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.MISSING, attribute,
            evidence_ids=tuple(future_ids), reason="evidence_not_yet_effective",
        )
    return EvidenceSufficiency(
        EvidenceSufficiencyStatus.MISSING, attribute, reason="no_matching_evidence",
    )


def _bound_denial_turns(
    ordered_user_texts: list[str],
    attribute: str | None,
) -> list[int]:
    """Turn indices of denials bound to the attribute via the canonical owner.

    Reconciles the open review finding: binding previously reimplemented a
    raw structured-attribute lookup that missed the canonical "My name"
    continuation special case and misbound denials after scoped or
    historical questions. The canonical
    ``profile_attribute.negated_state_continuation_attribute`` owns the
    vocabulary, normalization, previous-turn binding (including the bare
    "My name" → preferred_name continuation), and scoped/historical/
    truncated reference barriers — it is evaluated over each bounded
    ordered transcript prefix so every denial binds exactly as the CORTEX
    acknowledgment path binds it.
    """
    from ai_karen_engine.core.intelligence.profile_attribute import (
        negated_state_continuation_attribute,
    )

    denial_turns: list[int] = []
    if not attribute:
        return denial_turns
    for index, text in enumerate(ordered_user_texts):
        prefix = [
            {"role": "user", "content": previous}
            for previous in ordered_user_texts[: index + 1]
        ]
        try:
            resolved = negated_state_continuation_attribute(text, prefix)
        except Exception:
            resolved = None
        if resolved == attribute:
            denial_turns.append(index)
    return denial_turns


def evaluate_conversation_personal_evidence(
    context: CognitiveContext | None, *, tenant_id: str, user_id: str,
    attribute: str | None,
    cardinality: FactCardinality = FactCardinality.SINGLETON,
) -> EvidenceSufficiency:
    """Evaluate authorized conversation facts with trusted expected cardinality.

    The caller may provide SET only after current saved evidence independently
    proves that cardinality. Conversation text never grants itself SET policy.
    """
    if not attribute:
        return EvidenceSufficiency(EvidenceSufficiencyStatus.AMBIGUOUS, None)
    if (
        context is None or context.tenant_id != tenant_id or context.user_id != user_id
        or EvidenceSource.CONVERSATION.value not in context.authorized_sources
        or EvidenceSource.CONVERSATION.value in context.denied_sources
        or EvidenceSource.CONVERSATION.value in context.unresolved_sources
    ):
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.MISSING, attribute, reason="conversation_unavailable",
        )
    from ai_karen_engine.core.memory.signals.semantic_classifier import (
        classify_explicit_user_memory, is_direct_profile_correction,
    )
    # Ordered user turns for discourse binding (KPERSONAL-02/A2): a
    # negated-state continuation bound to a preceding user question about
    # this attribute rejects the CURRENT saved value even though it
    # carries no replacement. Assistant turns never break user-turn
    # continuity, and assistant restatements never establish facts.
    ordered_user_texts: list[str] = []
    ordered_user_evidence_ids: list[str] = []
    for item in context.evidence:
        if (
            item.source is not EvidenceSource.CONVERSATION
            or item.scope is None or item.scope.tenant_id != tenant_id
            or item.scope.user_id != user_id
            or item.scope.conversation_id != context.requirements.conversation_id
            or item.metadata.get("role") != "user"
        ):
            continue
        ordered_user_texts.append(item.content.strip())
        ordered_user_evidence_ids.append(item.evidence_id)
    facts: list[tuple[str, str, bool]] = []
    fact_turn_indices: list[int] = []
    for turn_index, user_text in enumerate(ordered_user_texts):
        # Classification, not a first-token guess, establishes first-person
        # attribution. This also admits "Black is my favorite color" while
        # rejecting reported speech and quotes via the shared interpreter.
        # Admit only an anchored direct-fact match after the canonical
        # correction preamble, never an embedded report or uncertain claim.
        if len(user_text) > 500 or (
            not user_text.casefold().startswith(
                ("my ", "i ", "i'm ", "i’ve ", "i've ", "call me ")
            )
            and not attribute.startswith("favorite_")
            and not is_direct_profile_correction(user_text, attribute)
        ):
            continue
        for signal in classify_explicit_user_memory(user_text):
            value = signal.metadata.get("normalized_value")
            if (
                signal.metadata.get("attribute") == attribute
                and signal.metadata.get("explicit_user_statement") is True
                and signal.metadata.get("assertion_modality", "asserted") == "asserted"
                and (
                    signal.metadata.get("retention_scope") != "session"
                    or (
                        # A clear but not provably durable first-person
                        # relation is still admissible as *conversation*
                        # evidence. It is not a successful long-term save.
                        signal.metadata.get("source") == "explicit_open_relation"
                        and not signal.metadata.get("temporal_scope")
                    )
                )
                and isinstance(value, str) and 0 < len(value.strip()) <= 120
            ):
                facts.append((
                    ordered_user_evidence_ids[turn_index],
                    value.strip(),
                    signal.metadata.get("explicit_correction") is True
                    and signal.metadata.get("source") in {
                        "explicit_semantic_rule", "explicit_general_fact_rule",
                        "explicit_open_relation",
                    },
                ))
                fact_turn_indices.append(turn_index)
    # KPERSONAL-02/A2: a negated-state continuation bound to a preceding
    # user question about this attribute rejects the CURRENT value. When a
    # bound denial is later than the most recent asserted value (or no
    # value was ever asserted), the current value is disputed — unknown
    # replacement stays unknown, and nothing is deleted here.
    bound_denial_turns = _bound_denial_turns(ordered_user_texts, attribute)
    current_value_turn = fact_turn_indices[-1] if facts else -1
    if any(turn > current_value_turn for turn in bound_denial_turns):
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
            reason="saved_current_value_rejected_in_conversation",
        )
    if not facts:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.MISSING, attribute,
            reason="no_user_assertion_in_conversation",
        )
    # Only a directly classified, explicit self-correction may supersede
    # older conversation assertions. Recency alone is not reconciliation.
    # Preserve the raw conversation; this merely selects sufficient evidence.
    last_correction = max(
        (index for index, fact in enumerate(facts) if fact[2]),
        default=0,
    )
    current_facts = facts[last_correction:]
    if cardinality is FactCardinality.SET and any(fact[2] for fact in facts):
        # A direct correction can replace or narrow a set, not merely add a
        # compatible value. Only governed belief projection may settle this.
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.AMBIGUOUS, attribute,
            evidence_ids=tuple(fid for fid, _, _ in facts),
            reason="set_correction_requires_reconciliation",
        )
    if cardinality is FactCardinality.SET:
        distinct: dict[str, str] = {}
        for _fid, value, _correction in current_facts:
            distinct.setdefault(value.casefold(), value)
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.SUPPORTED_SET, attribute,
            evidence_ids=tuple(fid for fid, _, _ in current_facts),
            values=tuple(distinct.values()),
            reason="authorized_conversation_set_not_durable",
        )
    if len({value.casefold() for _, value, _ in current_facts}) > 1:
        return EvidenceSufficiency(
            EvidenceSufficiencyStatus.CONTRADICTORY, attribute,
            evidence_ids=tuple(fid for fid, _, _ in current_facts),
            reason="unresolved_conversation_conflict",
        )
    return EvidenceSufficiency(
        EvidenceSufficiencyStatus.SUPPORTED, attribute,
        value=current_facts[-1][1],
        evidence_ids=tuple(fid for fid, _, _ in current_facts),
        reason="authorized_conversation_assertion_not_durable",
    )
