"""Real transcript-to-recall regression: evidence is not durable memory."""

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.context.contracts import (
    ContextEvidence, ContextRequirements, EvidenceScope, EvidenceSource,
)
from ai_karen_engine.core.intelligence.profile_attribute import (
    requested_profile_attribute,
)
from ai_karen_engine.core.memory.signals.semantic_classifier import (
    is_personal_memory_recall_query,
)
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.evidence_sufficiency import (
    EvidenceSufficiencyStatus, evaluate_conversation_personal_evidence,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision


def ctx(*messages, enabled=True, denied=False, unresolved=False):
    requirements = ContextRequirements(
        request_id="request", correlation_id="correlation",
        tenant_id="tenant", user_id="user", conversation_id="conversation",
    )
    items = [
        ContextEvidence(
            evidence_id=str(index), source=EvidenceSource.CONVERSATION,
            content=body, scope=EvidenceScope(
                tenant_id="tenant", user_id="user",
                conversation_id="conversation",
            ), metadata={"role": role},
        )
        for index, (role, body) in enumerate(messages)
    ]
    return SimpleNamespace(
        tenant_id="tenant", user_id="user", requirements=requirements,
        authorized_sources=["conversation"] if enabled else [],
        denied_sources=["conversation"] if denied else [],
        unresolved_sources=["conversation"] if unresolved else [],
        evidence=items,
    )


def response(attribute, context):
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_attribute": attribute},
    )
    decision.cognitive_context = context
    return ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )


def _context_with_saved_memory(*messages, saved=(("residence_location", "Detroit"),), memory_incomplete=False):
    """Conversation context plus saved memory evidence (A2 sequence).

    `memory_incomplete` reproduces a partial saved-retrieval outage: the
    memory source is authorized but its profile batch is incomplete, so
    `evaluate_personal_evidence` reports incomplete_memory_retrieval for
    every attribute."""
    requirements = ContextRequirements(
        request_id="request", correlation_id="correlation",
        tenant_id="tenant", user_id="user", conversation_id="conversation",
    )
    items = []
    if not memory_incomplete:
        for index, (attribute, value) in enumerate(saved):
            items.append(ContextEvidence(
                evidence_id=f"saved-{attribute}", source=EvidenceSource.MEMORY,
                content=f"{attribute}: {value}",
                scope=EvidenceScope(tenant_id="tenant", user_id="user"),
            ))
    for index, (role, body) in enumerate(messages):
        items.append(ContextEvidence(
            evidence_id=f"conv-{index}", source=EvidenceSource.CONVERSATION,
            content=body, scope=EvidenceScope(
                tenant_id="tenant", user_id="user",
                conversation_id="conversation",
            ), metadata={"role": role},
        ))
    context = SimpleNamespace(
        tenant_id="tenant", user_id="user", requirements=requirements,
        authorized_sources=["conversation", "memory"],
        denied_sources=[], unresolved_sources=[],
        evidence=items,
    )
    if memory_incomplete:
        context.metadata = {
            "memory_recall_status": "success",
            "memory_retrieval_health": {"source_health": [{
                "retriever": "PostgresProfileRecallRetriever",
                "status": "success",
                "candidate_count": 1,
                "candidate_batch_complete": False,
            }]},
        }
    return context


# ---- A2: rejected-belief continuity (KPERSONAL-02 / KCOG-CTX-04) ----


def test_rejected_saved_residence_is_not_reasserted_as_current_truth():
    """Mandatory A2 sequence: saved residence is answered, rejected with
    "Not anymore.", then asked for again. The specifically rejected value
    must never be repeated as verified current truth; the honest response
    requests the replacement without fabricating one, deleting anything,
    or claiming persistence."""
    dialogue = _context_with_saved_memory(
        ("user", "Where do I live?"),
        ("assistant", "You live in Detroit."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
    )
    answer, meta = response("residence_location", dialogue)
    assert answer is not None
    assert "Detroit" not in answer, (
        "the specifically rejected value must not be reasserted"
    )
    assert "changed" in answer.casefold() or "no longer" in answer.casefold()
    assert meta["evidence_reason"] == "saved_current_value_rejected_in_conversation"
    assert meta["evidence_sufficiency"] != "supported"
    assert not meta.get("_grounded_memory_ids"), (
        "nothing is asserted from saved memory, so no memory grounding"
    )


def test_denial_with_explicit_replacement_keeps_contradiction_contract():
    """When the conversation carries a supported replacement, the existing
    saved-vs-conversation disagreement contract answers — no silent
    overwrite in either direction."""
    dialogue = _context_with_saved_memory(
        ("user", "Where do I live?"),
        ("assistant", "You live in Detroit."),
        ("user", "Not anymore."),
        ("user", "I live in Chicago now."),
        ("user", "Where do I live?"),
    )
    answer, meta = response("residence_location", dialogue)
    assert "disagree" in answer.casefold()
    assert meta["evidence_sufficiency"] == "contradictory"


def test_unbound_denial_does_not_dispute_unrelated_saved_fact():
    """A denial bound to an unrelated preceding question must not dispute
    the saved residence — only the bound attribute is affected."""
    dialogue = _context_with_saved_memory(
        ("user", "Tell me about Einstein."),
        ("assistant", "He developed relativity."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
    )
    answer, meta = response("residence_location", dialogue)
    assert "Detroit" in answer
    assert meta["evidence_sufficiency"] == "supported"


def test_identity_summary_excludes_rejected_saved_value():
    """The broad summary path inherits the same protection: the rejected
    residence is not synthesized into the identity summary while
    unaffected saved facts remain."""
    dialogue = _context_with_saved_memory(
        ("user", "Where do I live?"),
        ("assistant", "You live in Detroit."),
        ("user", "Not anymore."),
        ("user", "What do you know about me?"),
        saved=(("preferred_name", "Alice"), ("residence_location", "Detroit")),
    )
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Alice" in answer
    assert "Detroit" not in answer, (
        "the rejected value must not survive through the summary path"
    )


def test_bare_name_fragment_denial_suppresses_saved_preferred_name():
    """Reconciles the open P1 review finding: the fragment "My name"
    followed by "Not anymore." is acknowledged as a denial by CORTEX
    (canonical "My name" → preferred_name continuation) and must equally
    suppress the rejected preferred_name value on recall. Binding is the
    canonical owner's — the evaluator must not miss it."""
    dialogue = _context_with_saved_memory(
        ("user", "My name"),
        ("assistant", "Which name do you mean?"),
        ("user", "Not anymore."),
        ("user", "What is my name?"),
        saved=(("preferred_name", "Karen"),),
    )
    result = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="preferred_name",
    )
    assert result.status is EvidenceSufficiencyStatus.AMBIGUOUS
    assert result.reason == "saved_current_value_rejected_in_conversation"
    answer, meta = response("preferred_name", dialogue)
    assert "Karen" not in answer


def test_scoped_prior_question_denial_does_not_bind():
    """Reconciles the open P1 review finding: a denial after a scoped or
    historical question must not bind — the canonical binding refuses
    scoped/historical antecedents, so an attribute-only denial cannot
    reject a scoped or historical value."""
    dialogue = _context_with_saved_memory(
        ("user", "Where do I live for project alpha?"),
        ("assistant", "Scoped answers need an exact project reference."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
        saved=(("residence_location", "Detroit"),),
    )
    result = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="residence_location",
    )
    assert result.status is EvidenceSufficiencyStatus.MISSING
    assert result.reason == "no_user_assertion_in_conversation"


def test_conversation_evaluator_flags_bound_denial_as_disputed():
    """Canonical owner: the conversation-evidence evaluator itself marks a
    bound denial as disputed current value."""
    dialogue = ctx(
        ("user", "Where do I live?"),
        ("assistant", "You live in Detroit."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
    )
    result = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="residence_location",
    )
    assert result.status is EvidenceSufficiencyStatus.AMBIGUOUS
    assert result.reason == "saved_current_value_rejected_in_conversation"


def test_unbound_denial_keeps_missing_status():
    dialogue = ctx(
        ("user", "Tell me about Einstein."),
        ("assistant", "He developed relativity."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
    )
    result = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="residence_location",
    )
    assert result.status is EvidenceSufficiencyStatus.MISSING
    assert result.reason == "no_user_assertion_in_conversation"


# ---- IDCONT-01 (R01/R02): identity recall during degraded saved retrieval ----


def _incident_transcript_context():
    """The owner-reported transcript as a synthetic owned conversation:
    broad recall answered with an incomplete-retrieval disclosure, then the
    user self-identifies, then broad recall again."""
    return _context_with_saved_memory(
        ("user", "Who am I?"),
        ("assistant",
         "I couldn't complete saved-memory retrieval, so I can't verify "
         "your identity details right now."),
        ("user", "I am Zeus, thats my name"),
        ("assistant", "Glad to hear that you're Zeus!"),
        ("user", "Who am I?"),
        memory_incomplete=True,
    )


def test_incident_r01_second_broad_recall_attributes_stated_name():
    """R01: after the user states their name during a saved-retrieval
    outage, the repeated broad recall attributes the name to what the user
    said in this conversation and discloses the incomplete saved retrieval
    — it must not repeat the outage sentence unchanged."""
    dialogue = _incident_transcript_context()
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Zeus" in answer, (
        "the stated name must be attributed to the conversation"
    )
    assert "in this conversation" in answer.casefold()
    assert "couldn't complete saved-memory retrieval" in answer.casefold(), (
        "the partial-retrieval disclosure remains truthful"
    )
    assert meta["response_source"] == "authorized_conversation_evidence"
    assert meta["evidence_sufficiency"] == "ambiguous"
    assert meta["evidence_reason"] == "incomplete_memory_retrieval"
    assert not meta.get("_grounded_memory_ids"), (
        "conversation-attributed facts ground no durable memory ids"
    )
    assert meta["actual_provider"] is None and meta["actual_model"] is None


def test_incident_r02_direct_name_recall_after_assertion():
    """R02: direct name recall after the assertion uses the same source
    semantics — conversation-attributed name with the incomplete-retrieval
    disclosure."""
    dialogue = _context_with_saved_memory(
        ("user", "I am Zeus, thats my name"),
        ("assistant", "Glad to hear that you're Zeus!"),
        ("user", "What is my name?"),
        memory_incomplete=True,
    )
    answer, meta = response("preferred_name", dialogue)
    assert "Zeus" in answer
    assert "in this conversation" in answer.casefold()
    assert "couldn't complete saved-memory retrieval" in answer.casefold()
    assert meta["response_source"] == "authorized_conversation_evidence"


def test_incident_r03_no_name_and_memory_unavailable_stays_honest():
    """R03: without any stated name and unavailable saved recall, the
    response stays honestly unavailable — no guessed or invented name."""
    dialogue = _context_with_saved_memory(
        ("user", "Who am I?"),
        ("assistant",
         "I couldn't complete saved-memory retrieval, so I can't verify "
         "your identity details right now."),
        ("user", "Who am I?"),
        memory_incomplete=True,
    )
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Zeus" not in answer
    assert "couldn't complete saved-memory retrieval" in answer.casefold()
    assert meta["evidence_sufficiency"] == "ambiguous"


def test_incident_r04_healthy_saved_recall_keeps_existing_eligibility():
    """R04: with healthy saved evidence, the broad summary keeps its
    verified-saved path and the existing finality fence — a matching
    recent assertion adds no duplicate fact and no weaker source."""
    dialogue = _context_with_saved_memory(
        ("user", "My name is Karen."),
        ("assistant", "Noted."),
        ("user", "Who am I?"),
        saved=(("preferred_name", "Karen"),),
    )
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Karen" in answer
    assert "Karen" in answer and answer.count("Karen") <= 2, (
        "no duplicated fact statement"
    )
    assert meta["response_source"] == "authorized_memory_evidence"
    assert meta["evidence_sufficiency"] == "supported"
    assert meta["_grounded_memory_ids"], (
        "the verified saved claim keeps its finality fence ids"
    )


def test_unbound_denial_keeps_missing_status():
    dialogue = ctx(
        ("user", "Tell me about Einstein."),
        ("assistant", "He developed relativity."),
        ("user", "Not anymore."),
        ("user", "Where do I live?"),
    )
    result = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="residence_location",
    )
    assert result.status is EvidenceSufficiencyStatus.MISSING
    assert result.reason == "no_user_assertion_in_conversation"


def test_user_favorite_is_answered_from_same_conversation_without_fake_save():
    dialogue = ctx(
        ("user", "My favorite color is black."),
        ("assistant", "My favorite color is green."),
        ("user", "What my fav color?"),
    )
    answer, meta = response("favorite_color", dialogue)
    assert "black" in answer.casefold()
    assert "green" not in answer.casefold()
    assert "in this conversation" in answer
    assert meta["response_source"] == "authorized_conversation_evidence"
    assert meta["evidence_reason"] == "authorized_conversation_assertion_not_durable"
    assert meta["actual_provider"] is None


def test_user_name_is_usable_even_when_durable_memory_is_missing():
    answer, meta = response(
        "preferred_name", ctx(
            ("assistant", "Your name must be Hector."),
            ("user", "My name is Zeus"),
            ("user", "Whats my name?"),
        ),
    )
    assert "Zeus" in answer
    assert "Hector" not in answer
    assert meta["evidence_sufficiency"] == "supported"


def test_confirmed_self_name_correction_supersedes_previous_conversation_assertion():
    answer, meta = response(
        "preferred_name", ctx(
            ("user", "My name is Alice"),
            ("user", "correction: i am andrea thats my name"),
            ("user", "Whats my name?"),
        ),
    )
    assert "andrea" in answer.casefold()
    assert "alice" not in answer.casefold()
    assert meta["evidence_sufficiency"] == "supported"
    assert meta["response_source"] == "authorized_conversation_evidence"


@pytest.mark.parametrize("question,attribute", [
    ("what my fav color?", "favorite_color"),
    ("What's my favorite color?", "favorite_color"),
    ("Whats my name?", "preferred_name"),
])
def test_variants_route_to_semantic_recall_not_model_guessing(question, attribute):
    assert is_personal_memory_recall_query(question)
    assert requested_profile_attribute(question) == attribute


def test_conversation_role_and_authorization_are_mandatory():
    for state in (
        ctx(("assistant", "My name is Zeus")),
        ctx(("user", "My name is Zeus"), enabled=False),
        ctx(("user", "My name is Zeus"), denied=True),
        ctx(("user", "My name is Zeus"), unresolved=True),
    ):
        result = evaluate_conversation_personal_evidence(
            state, tenant_id="tenant", user_id="user",
            attribute="preferred_name",
        )
        assert result.status is EvidenceSufficiencyStatus.MISSING


def test_wrong_tenant_user_or_conversation_does_not_cross_boundary():
    state = ctx(("user", "My name is Zeus"))
    assert evaluate_conversation_personal_evidence(
        state, tenant_id="other", user_id="user",
        attribute="preferred_name",
    ).status is EvidenceSufficiencyStatus.MISSING
    assert evaluate_conversation_personal_evidence(
        state, tenant_id="tenant", user_id="other",
        attribute="preferred_name",
    ).status is EvidenceSufficiencyStatus.MISSING
    state.evidence[0].scope = EvidenceScope(
        tenant_id="tenant", user_id="user",
        conversation_id="someone-else",
    )
    assert evaluate_conversation_personal_evidence(
        state, tenant_id="tenant", user_id="user",
        attribute="preferred_name",
    ).status is EvidenceSufficiencyStatus.MISSING


def test_conflicting_user_facts_never_select_an_arbitrary_winner():
    answer, meta = response(
        "favorite_color", ctx(
            ("user", "My favorite color is green"),
            ("user", "My favorite color is black"),
        ),
    )
    assert "conflicting" in answer
    assert meta["evidence_sufficiency"] == "contradictory"


def test_narrative_and_other_topics_do_not_create_dietary_preferences():
    answer, meta = response(
        "favorite_food", ctx(
            ("assistant", "You eat omega-3 foods."),
            ("user", "My favorite color is black"),
        ),
    )
    assert meta["evidence_sufficiency"] == "missing"
    assert "omega" not in answer.casefold()


def test_quote_is_not_promoted_as_user_assertion():
    item = ctx(("user", '"My name is Zeus" is what that character said'))
    found = evaluate_conversation_personal_evidence(
        item, tenant_id="tenant", user_id="user",
        attribute="preferred_name",
    )
    assert found.status is EvidenceSufficiencyStatus.MISSING


def test_broad_identity_summary_can_use_same_user_conversation():
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = ctx(
        ("user", "My name is Zeus"),
        ("assistant", "Your name is John"),
    )
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Zeus" in answer
    assert "John" not in answer
    assert meta["response_source"] == "authorized_conversation_evidence"


def test_reverse_favorite_is_user_attributed_without_inventing_a_save():
    answer, meta = response("favorite_film_director", ctx(
        ("user", "Ava DuVernay is my favorite film director."),
        ("assistant", "You definitely love everyone."),
    ))
    assert "Ava DuVernay" in answer
    assert meta["response_source"] == "authorized_conversation_evidence"


def test_hedged_temporary_and_quoted_favorites_are_not_asserted_as_permanent():
    for statement in (
        "I think my favorite music genre is reggae.",
        "My favorite music genre this week is reggae.",
        'She said "my favorite music genre is reggae".',
    ):
        result = evaluate_conversation_personal_evidence(
            ctx(("user", statement)), tenant_id="tenant", user_id="user",
            attribute="favorite_music_genre",
        )
        assert result.status is EvidenceSufficiencyStatus.MISSING, statement


def test_favorite_query_is_not_equated_to_an_unrelated_domain():
    answer, meta = response("favorite_music_genre", ctx(
        ("user", "My favorite song is Sunshine."),
        ("user", "What's my favorite music genre?"),
    ))
    assert meta["evidence_sufficiency"] == "missing"
    assert "Sunshine" not in answer


def test_explicit_user_correction_reconciles_conversation_evidence():
    dialogue = ctx(
        ("user", "My favorite color is red."),
        ("user", "Actually my favorite color is blue."),
    )
    resolved = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="favorite_color",
    )
    assert resolved.status is EvidenceSufficiencyStatus.SUPPORTED
    assert resolved.value == "blue"
    assert resolved.reason == "authorized_conversation_assertion_not_durable"

    answer, metadata = response("favorite_color", dialogue)
    assert "blue" in answer.casefold()
    assert "red" not in answer.casefold()
    assert metadata["response_source"] == "authorized_conversation_evidence"


def test_conversation_change_without_explicit_correction_remains_unresolved():
    dialogue = ctx(
        ("user", "My favorite color is red."),
        ("user", "My favorite color is blue."),
    )
    resolved = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user",
        attribute="favorite_color",
    )
    assert resolved.status is EvidenceSufficiencyStatus.CONTRADICTORY
    answer, _ = response("favorite_color", dialogue)
    assert "conflicting" in answer.casefold()
    assert "blue" not in answer.casefold()


@pytest.mark.parametrize("attribute,earlier,correction,expected", [
    ("preferred_name", "My name is Alice.", "Actually my name is Alex.", "Alex"),
    ("employer", "I work at GM.", "Correction: I work at Ford.", "Ford"),
    ("residence_location", "I live in Chicago.", "To correct myself, I live in Detroit.", "Detroit"),
])
def test_canonical_nonfavorite_correction_is_not_lost_at_conversation_admission(
    attribute, earlier, correction, expected,
):
    from ai_karen_engine.core.memory.signals.semantic_classifier import (
        classify_explicit_user_memory,
    )

    signals = [
        signal for signal in classify_explicit_user_memory(correction)
        if signal.metadata.get("attribute") == attribute
    ]
    assert len(signals) == 1
    assert signals[0].metadata.get("explicit_correction") is True
    dialogue = ctx(("user", earlier), ("user", correction))
    resolved = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user", attribute=attribute,
    )
    assert resolved.status is EvidenceSufficiencyStatus.SUPPORTED
    assert resolved.value == expected
    assert resolved.evidence_ids == ("1",)
    answer, meta = response(attribute, dialogue)
    assert expected in answer
    assert meta["response_source"] == "authorized_conversation_evidence"
    assert meta["evidence_count"] == 1


@pytest.mark.parametrize("utterance", [
    "Actually she said my name is Alex.",
    "Actually my manager said my name is Alex.",
    "Actually I said my name is Alex.",
    "Actually my colleague told me my name is Alex.",
    "Actually I wonder if my name is Alex.",
    "Actually my name is Alex?",
    "Actually my name is not Bob.",
    "Correction: my name is NOT Bob.",
    "Actually my name is Alex my colleague told me my name is Bob.",
    'Actually "my name is Alex" is the quote.',
    "Correction: they say my name is Alex.",
])
def test_untrusted_correction_preambles_do_not_replace_identity(utterance):
    dialogue = ctx(("user", "My name is Alice."), ("user", utterance))
    resolved = evaluate_conversation_personal_evidence(
        dialogue, tenant_id="tenant", user_id="user", attribute="preferred_name",
    )
    assert resolved.status is EvidenceSufficiencyStatus.SUPPORTED
    assert resolved.value == "Alice"
    assert resolved.evidence_ids == ("0",)


def test_explicit_identity_correction_does_not_silently_override_saved_conflict():
    dialogue = ctx(("user", "My name is Alice."), ("user", "Actually my name is Alex."))
    dialogue.authorized_sources.append("memory")
    dialogue.evidence.append(ContextEvidence(
        evidence_id="saved-name", source=EvidenceSource.MEMORY,
        content="preferred_name: Alice",
        scope=EvidenceScope(tenant_id="tenant", user_id="user"),
    ))
    answer, meta = response("preferred_name", dialogue)
    assert meta["evidence_sufficiency"] == "contradictory"
    assert meta["evidence_reason"] == "saved_and_conversation_disagree"
    assert "Alice" not in answer and "Alex" not in answer

    # Once the canonical saved projection agrees, current recall may assert it.
    dialogue.evidence[-1].content = "preferred_name: Alex"
    answer, meta = response("preferred_name", dialogue)
    assert "Alex" in answer and "Alice" not in answer
    assert meta["evidence_sufficiency"] == "supported"


@pytest.mark.parametrize("attribute,earlier,utterance,expected", [
    ("employer", "I work at GM.", "Correction: I wonder if I work at Ford.", "GM"),
    ("employer", "I work at GM.", "Actually I work at not Ford.", "GM"),
    ("employer", "I work at GM.", "Actually I work at Ford my colleague told me I work at Tesla.", "GM"),
    ("residence_location", "I live in Chicago.", "Actually my colleague told me I live in Detroit.", "Chicago"),
])
def test_nested_nonfavorite_correction_cannot_override_direct_fact(attribute, earlier, utterance, expected):
    resolved = evaluate_conversation_personal_evidence(
        ctx(("user", earlier), ("user", utterance)),
        tenant_id="tenant", user_id="user", attribute=attribute,
    )
    assert resolved.status is EvidenceSufficiencyStatus.SUPPORTED
    assert resolved.value == expected
    assert resolved.evidence_ids == ("0",)


@pytest.mark.parametrize("utterance", [
    "Actually I live in not Boston.",
    "Actually I live in Detroit. My colleague told me I live in Boston.",
    "Actually I live in Detroit; my colleague told me I live in Boston.",
    "Actually I live in Detroit and my colleague told me I live in Boston.",
    "Actually I live in Detroit my colleague told me I'm based in Boston.",
    "Actually I live in Detroit\nmy colleague told me I'm based in Boston.",
    "Actually I live in Detroit I reside in Boston.",
])
def test_compound_correction_cannot_admit_nested_location_claim(utterance):
    resolved = evaluate_conversation_personal_evidence(
        ctx(("user", "I live in Chicago."), ("user", utterance)),
        tenant_id="tenant", user_id="user", attribute="residence_location",
    )
    assert resolved.status is EvidenceSufficiencyStatus.SUPPORTED
    assert resolved.value == "Chicago"
    assert resolved.evidence_ids == ("0",)


@pytest.mark.parametrize("utterance", [
    "Actually my name is not Bob.",
    "Correction: my name is not Bob.",
])
def test_negative_identity_correction_is_not_positive_evidence(utterance):
    missing = evaluate_conversation_personal_evidence(
        ctx(("user", utterance)), tenant_id="tenant", user_id="user",
        attribute="preferred_name",
    )
    assert missing.status is EvidenceSufficiencyStatus.MISSING

    dialogue = ctx(("user", "My name is Alice."), ("user", utterance))
    dialogue.authorized_sources.append("memory")
    dialogue.evidence.append(ContextEvidence(
        evidence_id="saved-name", source=EvidenceSource.MEMORY,
        content="preferred_name: Alice",
        scope=EvidenceScope(tenant_id="tenant", user_id="user"),
    ))
    answer, metadata = response("preferred_name", dialogue)
    assert metadata["evidence_sufficiency"] == "supported"
    assert "Alice" in answer and "Bob" not in answer


@pytest.mark.parametrize("claims", [
    ("My name is Alice", "My name is Bob"),
    ("My name is Alice", "My name is Carol"),
])
def test_identity_summary_never_asserts_saved_name_over_conversation_conflict(claims):
    dialogue = ctx(*[("user", claim) for claim in claims])
    dialogue.authorized_sources.append("memory")
    dialogue.evidence.extend([
        ContextEvidence(
            evidence_id="saved-name", source=EvidenceSource.MEMORY,
            content="preferred_name: Alice",
            scope=EvidenceScope(tenant_id="tenant", user_id="user"),
        ),
        ContextEvidence(
            evidence_id="saved-birthplace", source=EvidenceSource.MEMORY,
            content="birthplace: Detroit",
            scope=EvidenceScope(tenant_id="tenant", user_id="user"),
        ),
    ])
    direct, direct_meta = response("preferred_name", dialogue)
    assert direct_meta["evidence_sufficiency"] == "contradictory"
    assert "Alice" not in direct

    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Alice" not in answer
    assert "Bob" not in answer and "Carol" not in answer
    assert "Detroit" in answer
    assert meta["evidence_count"] == 1
    assert meta["response_source"] == "authorized_memory_evidence"

    # If the disputed name is all we know, do not fabricate a summary.
    dialogue.evidence.pop()
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Alice" not in answer
    assert meta["evidence_count"] == 0
    assert meta["evidence_sufficiency"] == "missing"


def test_identity_summary_preserves_matching_saved_and_recent_singleton():
    dialogue = ctx(("user", "My name is Alice"))
    dialogue.authorized_sources.append("memory")
    dialogue.evidence.append(ContextEvidence(
        evidence_id="saved-name", source=EvidenceSource.MEMORY,
        content="preferred_name: Alice",
        scope=EvidenceScope(tenant_id="tenant", user_id="user"),
    ))
    decision = ExecutionDecision(
        intent="memory.recall",
        policy_constraints={"personal_evidence_identity_summary_requested": True},
    )
    decision.cognitive_context = dialogue
    answer, meta = ChatRuntime._grounded_personal_response(
        decision, tenant_id="tenant", user_id="user",
    )
    assert "Alice" in answer
    assert meta["evidence_sufficiency"] == "supported"
    assert meta["evidence_count"] == 1
