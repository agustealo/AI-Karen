"""Combined identity assertions remain factual and use the governed write gate."""
from ai_karen_engine.core.memory.signals.semantic_classifier import (
    classify_explicit_user_memory, is_explicit_memory_save_request,
)


def test_combined_name_and_save_request_is_not_a_long_name():
    utterance = "My name is Zeus remember it!"
    signals = classify_explicit_user_memory(utterance)
    names = [s for s in signals if s.metadata.get("attribute") == "preferred_name"]
    assert len(names) == 1
    assert names[0].metadata["normalized_value"] == "Zeus"
    assert is_explicit_memory_save_request(utterance)


# ---- IDCONT-02 (R12): confirmed self-name construction ----


def test_confirmed_self_name_construction_recognized():
    """R12: "I am Zeus, thats my name" — the unambiguous self-designation
    plus explicit name-confirming phrase — emits exactly one explicit
    preferred_name signal, across apostrophe omission, punctuation and
    multi-word names, preserving the user's own casing."""
    expectations = {
        "I am Zeus, thats my name": "Zeus",
        "I am Zeus, that's my name": "Zeus",
        "I am Zeus. That is my name.": "Zeus",
        "I'm Zeus, thats my name!": "Zeus",
        "I am Zeus Johnson, thats my name": "Zeus Johnson",
        "i am zeus, thats my name": "zeus",
    }
    for utterance, expected in expectations.items():
        signals = classify_explicit_user_memory(utterance)
        names = [
            s for s in signals if s.metadata.get("attribute") == "preferred_name"
        ]
        assert len(names) == 1, utterance
        assert names[0].metadata["normalized_value"] == expected, utterance
        assert names[0].metadata["explicit_user_statement"] is True
        assert names[0].metadata["retention_scope"] == "user_profile"
        # The construction is not itself an explicit save request.
        assert not is_explicit_memory_save_request(utterance), utterance


def test_confirmed_self_name_is_a_direct_preferred_name_attribution():
    """The construction counts as a direct preferred_name attribution under
    the correction-framing gate, preserving existing provenance rules.
    (A comma inside the clause remains a structured-correction matter —
    pre-existing atomicity contract, unchanged here.)"""
    from ai_karen_engine.core.memory.signals.semantic_classifier import (
        is_direct_profile_correction,
    )

    assert is_direct_profile_correction(
        "correction: i am andrea thats my name", "preferred_name"
    ) is True
    assert is_direct_profile_correction(
        "I am Andrea, thats my name", "preferred_name"
    ) is False, (
        "an assertion without correction framing is classification, "
        "not a structured correction"
    )


def test_correction_framed_confirmed_self_name_emits_correction_signal():
    for utterance, expected in (
        ("correction: i am andrea thats my name", "andrea"),
        ("Actually I am Andrea thats my name", "Andrea"),
        ("To correct myself: I am Andrea Smith that's my name", "Andrea Smith"),
    ):
        names = [
            signal for signal in classify_explicit_user_memory(utterance)
            if signal.metadata.get("attribute") == "preferred_name"
        ]
        assert len(names) == 1, utterance
        assert names[0].metadata["normalized_value"] == expected
        assert names[0].metadata["explicit_correction"] is True
        assert not is_explicit_memory_save_request(utterance)
    for utterance in (
        "correction: i am not Andrea thats my name",
        'correction: I said "I am Andrea thats my name"',
        "correction: i am Andrea and someone else thats my name",
        "correction: i am Andrea, thats my name",
    ):
        assert not any(
            signal.metadata.get("attribute") == "preferred_name"
            for signal in classify_explicit_user_memory(utterance)
        ), utterance


def test_unconfirmed_and_hedged_self_statements_are_not_names():
    """R13: bare states, occupations, negatives and hedged claims never
    become asserted preferred_name evidence."""
    for utterance in (
        "I am tired",
        "I am a developer",
        "I am here",
        "I am not Zeus, thats my name",
        "Maybe I am Zeus, thats my name",
        "I might be Zeus, thats my name",
    ):
        signals = classify_explicit_user_memory(utterance)
        names = [
            s for s in signals if s.metadata.get("attribute") == "preferred_name"
        ]
        assert names == [], utterance


def test_roleplay_and_reported_speech_blocked_for_confirmed_construction():
    """R09: roleplay framing, reported speech and quotes never admit a user
    name, even with the confirming phrase present."""
    for utterance in (
        "Pretend I am Zeus, thats my name",
        "She said I am Zeus, thats my name",
        'My friend said "I am Zeus, thats my name"',
    ):
        signals = classify_explicit_user_memory(utterance)
        names = [
            s for s in signals if s.metadata.get("attribute") == "preferred_name"
        ]
        assert names == [], utterance


def test_combined_name_and_save_request_is_not_a_long_name():
    utterance = "My name is Zeus remember it!"
    signals = classify_explicit_user_memory(utterance)
    names = [s for s in signals if s.metadata.get("attribute") == "preferred_name"]
    assert len(names) == 1
    assert names[0].metadata["normalized_value"] == "Zeus"
    assert is_explicit_memory_save_request(utterance)


def test_identity_statement_alone_does_not_force_a_save_receipt():
    assert not is_explicit_memory_save_request("My name is Zeus.")
    assert not is_explicit_memory_save_request("My name is Zeus remember something else")
