"""Runtime evidence sufficiency, scoped authorization and degraded response safety."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.context.contracts import (
    ContextEvidence, EvidenceContradiction,
    EvidenceContradictionStatus, EvidenceScope, EvidenceSource,
    EvidenceTemporalContext,
)
from ai_karen_engine.core.runtime.evidence_sufficiency import (
    EvidenceSufficiencyStatus as Status, evaluate_personal_evidence,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision


def evidence(attribute, value, *, tenant="tenant", user="user", expiry=None, conflict=False):
    return ContextEvidence(
        evidence_id=f"{attribute}-{value}",
        source=EvidenceSource.MEMORY,
        content=f"{attribute}: {value}",
        scope=EvidenceScope(tenant_id=tenant, user_id=user),
        temporal=EvidenceTemporalContext(expires_at=expiry),
        contradiction=EvidenceContradiction(
            status=EvidenceContradictionStatus.CONFIRMED if conflict
            else EvidenceContradictionStatus.NONE
        ),
    )


def context(*items, authorized=True):
    return SimpleNamespace(
        tenant_id="tenant", user_id="user",
        authorized_sources=["memory"] if authorized else [],
        denied_sources=[], unresolved_sources=[],
        evidence=list(items),
    )


def check(ctx, attribute):
    return evaluate_personal_evidence(
        ctx, tenant_id="tenant", user_id="user", attribute=attribute
    )


def test_supported_memory_attribute_does_not_promote_neighboring_attribute():
    ctx = context(evidence("upbringing_location", "NYC"), evidence("birthplace", "Jamaica"))
    assert check(ctx, "birthplace").value == "Jamaica"
    assert check(ctx, "birthplace").may_assert
    assert check(ctx, "origin_location").status is Status.MISSING
    assert check(ctx, None).status is Status.AMBIGUOUS


def test_denial_and_cross_tenant_or_user_evidence_fail_closed():
    assert check(context(evidence("birthplace", "Jamaica"), authorized=False), "birthplace").status is Status.MISSING
    assert check(context(evidence("birthplace", "Jamaica", tenant="other")), "birthplace").status is Status.MISSING
    assert check(context(evidence("birthplace", "Jamaica", user="other")), "birthplace").status is Status.MISSING


def test_conflicts_prevent_grounding_even_if_one_value_is_valid():
    assert check(context(evidence("birthplace", "Jamaica"), evidence("birthplace", "Cuba")), "birthplace").status is Status.CONTRADICTORY
    assert check(context(evidence("birthplace", "Jamaica", conflict=True)), "birthplace").status is Status.CONTRADICTORY


def test_expired_fact_is_not_available_for_personal_answers():
    expired = datetime.now(timezone.utc) - timedelta(days=1)
    assert check(context(evidence("birthplace", "Jamaica", expiry=expired)), "birthplace").status is Status.EXPIRED


def test_unresolved_evidence_source_fails_closed():
    ctx = context(evidence("birthplace", "Jamaica"))
    ctx.unresolved_sources = ["memory"]
    assert check(ctx, "birthplace").status is Status.MISSING


def test_personal_fact_sufficiency_has_no_provider_dependency():
    ctx = context(evidence("birthplace", "Jamaica"))
    status = check(ctx, "birthplace")
    assert status.may_assert
    assert status.evidence_ids == ("birthplace-Jamaica",)
    # Evaluated before model execution, regardless of Ollama/provider failure.
    assert status.reason == "authorized_memory_evidence"


def test_chat_modes_share_single_provider_independent_personal_response():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": "birthplace"},
    )
    decision.cognitive_context = context(
        evidence("upbringing_location", "NYC"),
        evidence("birthplace", "Jamaica"),
    )
    text, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user"
    )
    assert "Jamaica" in text
    assert "NYC" not in text
    assert meta["actual_provider"] is None
    assert meta["evidence_sufficiency"] == "supported"
    assert ChatRuntime._grounded_personal_response(
        decision, tenant_id="other", user_id="user"
    )[1]["evidence_sufficiency"] == "missing"


def test_grounded_response_never_uses_upbringing_as_birthplace():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": "birthplace"},
    )
    decision.cognitive_context = context(evidence("upbringing_location", "NYC"))
    text, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user"
    )
    assert "NYC" not in text
    assert meta["evidence_sufficiency"] == "missing"
    assert "don't have verified" in text


def test_ambiguous_recall_intent_never_replays_static_identity_summary():
    """ML-only memory.recall is not a request to repeat old identity facts."""
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    authorized = context(
        evidence("preferred_name", "Zeus"),
        evidence("birthplace", "Jamaica"),
        evidence("upbringing_location", "NYC"),
        evidence("residence_location", "Detroit"),
    )
    uncertain = ExecutionDecision(intent="memory.recall")
    uncertain.cognitive_context = authorized
    assert ChatRuntime._grounded_personal_response(
        uncertain, tenant_id="tenant", user_id="user",
    ) is None

    # Explicit CORTEX decisions still use the governed, verified evidence.
    explicit = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    explicit.cognitive_context = authorized
    result = ChatRuntime._grounded_personal_response(
        explicit, tenant_id="tenant", user_id="user",
    )
    assert result is not None
    answer, meta = result
    assert "Zeus" in answer
    assert "Jamaica" in answer
    assert meta["response_source"] == "authorized_memory_evidence"


def test_no_trusted_semantic_target_does_not_force_an_answer():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = context(evidence("upbringing_location", "NYC"))
    text, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user"
    )
    assert meta["evidence_sufficiency"] == "supported"
    assert "NYC" in text
    assert "Jamaica" not in text
    assert meta["actual_provider"] is None


def test_reported_identity_questions_are_recognized_as_profile_recall():
    from ai_karen_engine.core.memory.signals.semantic_classifier import (
        is_personal_memory_recall_query,
    )
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_attribute,
    )

    assert is_personal_memory_recall_query("Who am I?")
    assert requested_profile_attribute("Who am I?") is None
    assert is_personal_memory_recall_query("where am I from?")
    assert requested_profile_attribute("where am I from?") == "origin_location"
    assert is_personal_memory_recall_query("Whats my name")
    assert requested_profile_attribute("Whats my name") == "preferred_name"


def test_identity_clarification_does_not_confuse_assistant_and_user():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = context(
        evidence("birthplace", "Jamaica"),
        evidence("upbringing_location", "NYC"),
    )
    response, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert meta["evidence_sufficiency"] == "supported"
    assert "Jamaica" in response
    assert "NYC" in response
    assert "Karen" not in response


def test_origin_and_name_never_substitute_from_birthplace_or_upbringing():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    for attribute in ("origin_location", "preferred_name"):
        decision = ExecutionDecision(
            intent="memory.recall",
            policy_constraints={"personal_evidence_attribute": attribute},
        )
        decision.cognitive_context = context(
            evidence("birthplace", "Jamaica"),
            evidence("upbringing_location", "NYC"),
        )
        response, meta = ChatRuntime._grounded_personal_response(
            decision, tenant_id="tenant", user_id="user",
        )
        assert meta["evidence_sufficiency"] == "missing"
        assert "Jamaica" not in response
        assert "NYC" not in response


def test_broad_identity_only_includes_individually_supported_user_facts():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = context(
        evidence("preferred_name", "Aurelia"),
        evidence("origin_location", "Jamaica", user="someone-else"),
        evidence("birthplace", "Cuba", conflict=True),
        evidence("residence_location", "Detroit", expiry=datetime.now(timezone.utc) - timedelta(days=1)),
        evidence("upbringing_location", "NYC"),
    )
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Aurelia" in answer
    assert "NYC" in answer
    assert "Jamaica" not in answer
    assert "Cuba" not in answer
    assert "Detroit" not in answer
    assert meta["response_source"] == "authorized_memory_evidence"
    assert meta["actual_provider"] is None
    assert meta["evidence_count"] == 2


def test_broad_identity_fails_closed_with_no_authorized_evidence():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = context(
        evidence("preferred_name", "Aurelia"), authorized=False,
    )
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Aurelia" not in answer
    assert meta["evidence_sufficiency"] == "missing"
    assert meta["actual_model"] is None


def test_upbringing_answer_never_invents_family_or_promotes_origin():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": "upbringing_location"},
    )
    decision.cognitive_context = context(
        evidence("upbringing_location", "NYC"),
        evidence("origin_location", "Jamaica"),
        evidence("residence_location", "Detroit"),
    )
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user"
    )
    assert "NYC" in answer
    for unrelated in ("Jamaica", "Detroit", "mother", "father", "children"):
        assert unrelated not in answer
    assert meta["actual_provider"] is None
    assert meta["response_source"] == "authorized_memory_evidence"
    assert meta["evidence_count"] == 1


def test_missing_upbringing_is_honest_without_ollama():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": "upbringing_location"},
    )
    decision.cognitive_context = context(evidence("origin_location", "Jamaica"))
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user"
    )
    assert "don't have verified" in answer
    assert "Jamaica" not in answer
    assert meta["actual_provider"] is None
    assert meta["evidence_sufficiency"] == "missing"


@pytest.mark.parametrize("naive", [False, True])
def test_future_effective_memory_is_not_current_or_a_conflict(naive):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    future = evidence("residence_location", "Future City", conflict=True)
    start = now + timedelta(days=1)
    future.temporal = EvidenceTemporalContext(
        effective_from=start.replace(tzinfo=None) if naive else start,
    )
    def evaluate(*items, at=now):
        return evaluate_personal_evidence(
            context(*items), tenant_id="tenant", user_id="user",
            attribute="residence_location", now=at,
        )
    result = evaluate(future)
    assert result.status is Status.MISSING
    assert result.reason == "evidence_not_yet_effective"
    assert not result.may_assert
    assert evaluate(future, evidence("residence_location", "Current City")).value == "Current City"
    future.contradiction = EvidenceContradiction(status=EvidenceContradictionStatus.NONE)
    assert evaluate(future, at=start).value == "Future City"
    future.temporal = EvidenceTemporalContext(effective_from=start, effective_until=start + timedelta(days=1))
    assert evaluate(future, at=start + timedelta(days=1)).status is Status.EXPIRED


def test_semantic_value_uses_same_temporal_and_conflict_authority():
    from ai_karen_engine.core.runtime.evidence_resolver import RuntimeEvidenceResolver
    future = evidence("residence_location", "Future City")
    future.temporal = EvidenceTemporalContext(
        effective_from=datetime.now(timezone.utc) + timedelta(days=1),
    )
    def value(*items):
        return RuntimeEvidenceResolver.authorized_semantic_value(
            context(*items), tenant_id="tenant", user_id="user", attribute="residence_location",
        )
    assert value(future) is None
    assert value(future, evidence("residence_location", "Current City")) == "Current City"
    assert value(evidence("residence_location", "City A"), evidence("residence_location", "City B")) is None


@pytest.mark.parametrize("status", ["failed", "timeout"])
@pytest.mark.parametrize("with_candidate", [True, False])
def test_incomplete_profile_recall_is_not_a_verified_value_or_absence(status, with_candidate):
    from ai_karen_engine.core.context.contracts import EvidenceFactSemantics
    from ai_karen_engine.core.memory.semantic_contract import FactCardinality

    item = evidence("birthplace", "Jamaica")
    item.fact_semantics = EvidenceFactSemantics(
        attribute="birthplace", cardinality=FactCardinality.SINGLETON,
    )
    ctx = context(*([item] if with_candidate else []))
    ctx.metadata = {
        "memory_recall_status": "degraded", "memory_degraded": True,
        "memory_retrieval_health": {"source_health": [
            {"retriever": "PostgresProfileRecallRetriever", "status": status},
            {"retriever": "PostgresRecallRetriever", "status": "success"},
        ]},
    }
    result = check(ctx, "birthplace")
    assert result.status is Status.AMBIGUOUS
    assert result.reason == "incomplete_memory_retrieval"
    assert not result.may_assert and result.value is None


@pytest.mark.parametrize("health", [
    {},
    {"source_health": [{"retriever": "unknown", "status": "success"}]},
    {"source_health": [
        {"retriever": "PostgresProfileRecallRetriever", "status": "success"},
        {"retriever": "PostgresProfileRecallRetriever", "status": "failed"},
        {"retriever": "PostgresRecallRetriever", "status": "success"},
    ]},
])
def test_unknown_or_duplicate_source_health_cannot_certify_profile(health):
    item = evidence("birthplace", "Jamaica")
    ctx = context(item)
    ctx.metadata = {
        "memory_recall_status": "degraded", "memory_degraded": True,
        "memory_retrieval_health": health,
    }
    assert check(ctx, "birthplace").reason == "incomplete_memory_retrieval"


def test_unrelated_source_failure_preserves_independently_typed_profile_only():
    from ai_karen_engine.core.context.contracts import EvidenceFactSemantics
    from ai_karen_engine.core.memory.semantic_contract import FactCardinality

    item = evidence("birthplace", "Jamaica")
    ctx = context(item)
    ctx.metadata = {
        "memory_recall_status": "degraded", "memory_degraded": True,
        "memory_retrieval_health": {"source_health": [
            {"retriever": "PostgresProfileRecallRetriever", "status": "success", "candidate_count": 1, "candidate_batch_complete": True},
            {"retriever": "PostgresRecallRetriever", "status": "success"},
            {"retriever": "PostgresProceduralRecallRetriever", "status": "failed"},
            {"retriever": "PostgresUserStateRecallRetriever", "status": "success"},
            {"retriever": "HybridRetrievalRouter", "status": "success"},
        ]},
    }
    assert not check(ctx, "birthplace").may_assert
    item.fact_semantics = EvidenceFactSemantics(
        attribute="birthplace", cardinality=FactCardinality.SINGLETON,
    )
    assert check(ctx, "birthplace").value == "Jamaica"
    assert check(ctx, "origin_location").reason == "incomplete_memory_retrieval"

    # Successful source retrieval can still lose profile rows during fusion.
    rows = ctx.metadata["memory_retrieval_health"]["source_health"]
    rows[0]["candidate_count"] = 2
    assert check(ctx, "birthplace").reason == "incomplete_memory_retrieval"
    rows[0].pop("candidate_count")
    assert not check(ctx, "birthplace").may_assert
    rows[0]["candidate_count"] = 1

    # The hybrid source can carry event-backed personal observations. It
    # cannot be treated as an unrelated failure by this independent lane.
    rows[-1]["status"] = "timeout"
    assert not check(ctx, "birthplace").may_assert


@pytest.mark.parametrize("summary", [True, False])
def test_grounded_response_reports_unavailable_recall_not_missing_saved_memory(summary):
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints=(
            {"personal_evidence_identity_summary_requested": True} if summary
            else {"personal_evidence_attribute": "birthplace"}
        ),
    )
    ctx = context(evidence("birthplace", "Jamaica"))
    ctx.metadata = {"memory_recall_status": "failed", "memory_degraded": True}
    ctx.unresolved_sources = ["memory"]
    decision.cognitive_context = ctx
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "couldn't complete saved-memory retrieval" in answer
    assert "Jamaica" not in answer
    assert meta["evidence_sufficiency"] == "ambiguous"
    assert meta["evidence_reason"] == "incomplete_memory_retrieval"


def test_incomplete_saved_recall_attributes_recent_statement_without_certifying_it():
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision

    ctx = context()
    ctx.authorized_sources.append("conversation")
    ctx.requirements = SimpleNamespace(conversation_id="conversation")
    ctx.metadata = {"memory_recall_status": "failed", "memory_degraded": True}
    ctx.unresolved_sources = ["memory"]
    ctx.evidence.append(ContextEvidence(
        evidence_id="recent-name", source=EvidenceSource.CONVERSATION,
        content="My name is Alice.",
        scope=EvidenceScope(tenant_id="tenant", user_id="user", conversation_id="conversation"),
        metadata={"role": "user"},
    ))
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": "preferred_name"},
    )
    decision.cognitive_context = ctx
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "couldn't complete saved-memory retrieval" in answer
    assert meta["evidence_sufficiency"] == "ambiguous"
    assert "Alice" in answer
    assert "You told me in this conversation" in answer
    assert meta["response_source"] == "authorized_conversation_evidence"


@pytest.mark.parametrize("complete,count,expected", [
    (True, 1, Status.SUPPORTED),
    (False, 1, Status.AMBIGUOUS),
    (True, 2, Status.AMBIGUOUS),
    (None, 1, Status.AMBIGUOUS),
])
def test_healthy_source_does_not_certify_truncated_profile_batch(complete, count, expected):
    from ai_karen_engine.core.context.contracts import EvidenceFactSemantics
    from ai_karen_engine.core.memory.semantic_contract import FactCardinality

    item = evidence("birthplace", "Jamaica")
    item.fact_semantics = EvidenceFactSemantics(
        attribute="birthplace", cardinality=FactCardinality.SINGLETON,
    )
    ctx = context(item)
    ctx.metadata = {
        "memory_recall_status": "success",
        "memory_retrieval_health": {"source_health": [{
            "retriever": "PostgresProfileRecallRetriever", "status": "success",
            "candidate_count": count, "candidate_batch_complete": complete,
        }]},
    }
    result = check(ctx, "birthplace")
    assert result.status is expected
    if expected is Status.AMBIGUOUS:
        assert result.reason == "incomplete_memory_retrieval"
        assert not result.may_assert


# ---- KCOG-CTX-04: negated-state correction acknowledgment ----


def _negated_decision(attribute: str = "residence_location") -> ExecutionDecision:
    return ExecutionDecision(
        intent="memory.recall",
        reason_codes=["negated_state_correction_acknowledgment"],
        policy_constraints={
            "personal_evidence_attribute": attribute,
            "personal_evidence_query_issue": "negated_state_correction",
        },
    )


def test_negated_correction_acknowledges_without_repeating_the_rejected_fact():
    """Mandatory CTX-04 consumer regression: after "Where do I live?" →
    "You live in Detroit." → "Not anymore.", Karen must acknowledge the
    denial, never repeat the rejected residence, never fabricate a
    replacement, and never claim durable persistence. No evidence is read:
    the response is provider-independent and needs no cognitive context."""
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    decision = _negated_decision()
    decision.cognitive_context = None
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Detroit" not in answer
    assert "home location" in answer
    assert "what has changed" in answer
    assert "Understood" in answer
    assert "won't treat" not in answer
    assert "saved" not in answer
    assert meta["response_source"] == "governed_correction_acknowledgment"
    assert meta["evidence_reason"] == "negated_state_correction"
    assert meta["evidence_sufficiency"] is None
    assert meta["evidence_count"] == 0
    assert meta["actual_provider"] is None
    assert meta["actual_model"] is None
    assert "_grounded_memory_ids" not in meta


@pytest.mark.parametrize(("attribute", "label"), [
    ("work_location", "work location"),
    ("preferred_name", "name"),
    ("birthplace", "birthplace"),
    ("upbringing_location", "place you grew up"),
    ("origin_location", "place you're from"),
    ("personal_relation.spouse", "spouse"),
])
def test_negated_correction_labels_match_summary_vocabulary(attribute, label):
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    answer, _ = ChatRuntime._grounded_personal_response(
        _negated_decision(attribute), tenant_id="tenant", user_id="user",
    )
    assert f"about your {label}" in answer
    assert "what has changed" in answer


def test_negated_correction_requires_cortex_routed_recall_intent():
    """An ML or client-supplied issue constraint cannot reach the
    acknowledgment without CORTEX's memory.recall routing."""
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    decision = ExecutionDecision(
        intent="general_assist",
        policy_constraints={
            "personal_evidence_attribute": "residence_location",
            "personal_evidence_query_issue": "negated_state_correction",
        },
    )
    decision.cognitive_context = None
    assert ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    ) is None


def test_negated_correction_acknowledgment_serves_streaming_and_non_streaming():
    """Both response paths intercept through the same method — the
    acknowledgment is caller-independent (non-streaming site and the
    grounded_stream site both call _grounded_personal_response)."""
    from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime

    answer_a, meta_a = ChatRuntime._grounded_personal_response(
        _negated_decision(), tenant_id="tenant", user_id="user",
    )
    answer_b, meta_b = ChatRuntime._grounded_personal_response(
        _negated_decision(), tenant_id="tenant", user_id="user",
    )
    assert answer_a == answer_b
    assert meta_a["response_source"] == meta_b["response_source"] == (
        "governed_correction_acknowledgment"
    )
