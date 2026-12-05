"""Regression contract for canonical name, greeting and reply presentation prompt."""
from ai_karen_engine.core.runtime.prompt.prompt_assembler import (
    _EVIDENCE_FIRST_INSTRUCTION,
)


def test_name_utterances_are_not_mythology_or_meta_commentary():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    for requirement in (
        "user states their name",
        "when asked for their name",
        "authorized evidence",
        "explicit requests to be addressed by",
        "subsequent corrections",
        "mythological trivia",
    ):
        assert requirement in prompt


def test_greeting_and_visible_answer_hygiene_is_canonical():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    assert "greetings conversationally" in prompt
    assert "speculating about the user's motives" in prompt
    assert "never private planning, internal monologue" in prompt
    assert "this instruction does not authorize a tool" in prompt


def test_task_continuation_and_delegated_agency_are_canonical():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    for requirement in (
        "resolve short follow-ups against the relevant preceding conversation",
        "carry forward the established subject, requested deliverable, and constraints",
        "do not ask for an already established topic",
        "when the user delegates a low-risk choice, make a reasonable choice and proceed",
        "produce it within available capabilities rather than merely offering to help",
        "never claim execution without runtime evidence",
        "preserve explicit research and citation requirements",
        "do not present discovery leads as verified sources",
        "this instruction does not authorize a tool",
    ):
        assert requirement in prompt


def test_fixed_conversation_instruction_stays_within_reviewed_character_budget():
    # This is a static footprint guard, not a tokenizer or latency guarantee.
    # Preserve the behavioral assertions above when changing the contract.
    assert len(_EVIDENCE_FIRST_INSTRUCTION) <= 3168


def test_compact_contract_retains_evidence_and_authority_boundaries():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    for requirement in (
        "authorized prior-conversation evidence before questions or tools",
        "verified live readiness and user-authorized actions",
        "runtime catalog, health and policy evidence",
        "unverified, not absent",
        "acknowledgment is not a write",
        "confirmed write receipt",
        "not verified memories or permission to save",
        "this instruction does not authorize a tool, memory write, or disclosure",
    ):
        assert requirement in prompt


def test_compact_contract_retains_translation_and_complaint_obligations():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    for requirement in (
        "jamaican patwa, haitian creole, nigerian pidgin, aave, scots",
        "immediately preceding assistant message",
        "without blaming the user or inventing fake word meanings",
        "accept their authority immediately without question",
        "never lecture, correct, or advise a speaker on how to speak their own language",
        "not unsafe and not a request for a language lesson",
        "apologize sincerely",
        "never refuse to assist or lecture on tone; de-escalate respectfully",
    ):
        assert requirement in prompt


def test_consolidated_contract_retains_identity_and_continuation_scope():
    prompt = _EVIDENCE_FIRST_INSTRUCTION.lower()
    for requirement in (
        "user messages describe the user, not you",
        "origin does not establish birthplace, residence, or current location",
        "jamaican identity proves neither birthplace nor gps",
        "do not deny cross-session saves without evidence",
        "constraints unless changed",
        "code only on request",
        "never claim execution without runtime evidence",
    ):
        assert requirement in prompt
