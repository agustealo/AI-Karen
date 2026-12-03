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
    assert len(_EVIDENCE_FIRST_INSTRUCTION) <= 6100
