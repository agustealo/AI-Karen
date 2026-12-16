"""Deterministic conversational-context interpretation for Intelligence.

Phase B (KCOG-CTX-01): the canonical chat path previously analyzed each
utterance in isolation. This module gives ``IntelligenceRuntime.analyze``
a bounded, attributable view of the surrounding conversation so the
already-declared ``SemanticInterpretation`` fields can be populated
without inventing meaning.

Contract:

- Context comes from the server-side execution request (the same
  ``request.messages`` the CORTEX executive and evidence resolver already
  consume). Client-supplied identity claims and transport metadata are
  never authority; only turn roles/content are read.
- Raw conversation text is used transiently for resolution and is never
  copied into features, receipts, logs, or persisted payloads — summaries
  carry counts and flags only.
- Unknown subject, temporal reference, or attribute stays unknown.
  Assistant-generated claims never establish facts about the user; the
  underlying resolvers enforce this fail-closed.
- Nothing here grants memory access, executes recall, or authorizes an
  action. Interpretation signals are advisory; RuntimePolicy owns
  authorization.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Bounded context: recent turns only, hard size caps. These bounds exist to
# keep analysis latency and payload exposure deterministic, not to hide data
# from authorized resolvers.
MAX_CONTEXT_TURNS = 12
MAX_CONTEXT_TURN_CHARS = 480
MAX_CONTEXT_TOTAL_CHARS = 4000

_USER_ROLES = frozenset({"user", "human"})
_ASSISTANT_ROLES = frozenset({"assistant", "ai", "system"})

# Closed temporal vocabulary. Only explicit conversational cues populate the
# reference; durations and implicit tense stay unresolved rather than guessed.
_TEMPORAL_HISTORICAL = re.compile(
    r"\b(?:yesterday|previously|before\s+that|back\s+then|"
    r"last\s+(?:year|month|week|night|time)|"
    r"(?:used\s+to|in\s+the\s+past))\b",
    re.IGNORECASE,
)
_TEMPORAL_FUTURE = re.compile(
    r"\b(?:tomorrow|next\s+(?:year|month|week|time|step)|"
    r"(?:going\s+to|plan(?:ning)?\s+to|will|shall)\s+\w+|"
    r"in\s+the\s+future)\b",
    re.IGNORECASE,
)
_TEMPORAL_CURRENT = re.compile(
    r"\b(?:right\s+now|currently|at\s+the\s+moment|these\s+days|"
    r"this\s+(?:year|month|week)|nowadays|as\s+of\s+(?:now|late|today))\b",
    re.IGNORECASE,
)

TEMPORAL_REFERENCE_VALUES = ("historical", "future", "current")

# KCOG-CTX-03: whitespace controls that carry a semantic boundary. Newline,
# carriage return, and the other supported line/segment separators become a
# single space during normalization so words never concatenate across a
# break ("Where do I\nlive?" must not become "Where do Ilive?", which
# silently flips a conflicting two-attribute question into a single-attribute
# match). Malicious non-whitespace controls are removed outright, never
# substituted: a removed control must not forge a word boundary, so if
# removal would concatenate words, downstream resolution abstains instead.
_WHITESPACE_CONTROLS = frozenset("\n\r\v\f\x1c\x1d\x1e\x1f\x85\u2028\u2029")

# First-person TOPIC deixis. Dative constructions ("tell me", "show me")
# address the user without making the user the topic; "What can you tell me
# about" is incomplete with no resolvable topic subject.
_FIRST_PERSON_TOPIC = re.compile(
    r"\b(?:i|i'm|im|i've|ive|i'll|ill|my|mine|myself|we|our|ours)\b",
    re.IGNORECASE,
)
_DATIVE_ME = re.compile(
    r"\b(?:tell|show|give|send|bring|hand|pass|read|say|ask)\s+me\b",
    re.IGNORECASE,
)
_BARE_ME = re.compile(r"\bme\b", re.IGNORECASE)


def _has_topic_first_person(text: str) -> bool:
    if _FIRST_PERSON_TOPIC.search(text):
        return True
    return bool(_BARE_ME.search(text)) and not _DATIVE_ME.search(text)

SUBJECT_USER = "user"


def bounded_conversation_context(
    messages: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Return the bounded recent user/assistant turns for interpretation.

    Non-dict entries, unknown roles, empty content, and oversize turns are
    dropped or truncated. A user turn made incomplete by control-character
    removal retains the existing truncation marker, including an empty turn.
    The original message objects are never retained.

    KCOG-CTX-01 correction: the total character budget is applied
    **newest-first**. The most recent turns are the ones reference resolution
    depends on ("What is it?" resolves against the immediately preceding user
    turn, not the oldest surviving one); when the budget is exhausted, the
    OLDER turns are the ones dropped. The current (newest) turn is always
    preserved — it is never dropped and a previous message is never left in
    its place. Chronological order is restored after the budget is applied.
    """
    if not messages:
        return []
    # Normalize every candidate turn first (role, content, control
    # characters, per-turn truncation) so budgeting decisions operate on the
    # same content that will be returned.
    normalized: list[dict[str, Any]] = []
    for item in messages[-MAX_CONTEXT_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().casefold()
        if role not in _USER_ROLES and role not in _ASSISTANT_ROLES:
            continue
        content = str(item.get("content") or "")
        # The existing truncation marker is also an incomplete-evidence
        # barrier when sanitization removes non-whitespace control characters.
        # Otherwise a conflicting question can become falsely unambiguous
        # (or a control-only user turn can disappear and expose an older turn).
        incomplete = item.get("truncated") is True
        removed_control = any(
            unicodedata.category(char) == "Cc"
            and char not in _WHITESPACE_CONTROLS
            and char != "\t"
            for char in content
        )
        if not content.strip() and not (incomplete or removed_control):
            continue
        content = "".join(
            " "
            if char in _WHITESPACE_CONTROLS
            else char
            if unicodedata.category(char) != "Cc" or char == "\t"
            else ""
            for char in content
        ).strip()
        if not content and not (incomplete or removed_control):
            continue
        # Keep even an empty incomplete turn, and preserve its marker on
        # repeated normalization. It is not evidence for an older reference.
        truncated = incomplete or removed_control or len(content) > MAX_CONTEXT_TURN_CHARS
        content = content[:MAX_CONTEXT_TURN_CHARS]
        turn: dict[str, Any] = {"role": role, "content": content}
        if truncated:
            turn["truncated"] = True
        normalized.append(turn)
    if not normalized:
        return []
    # Apply the total budget newest-first: the current turn (last) is
    # processed first and is always included — a single turn is capped at
    # MAX_CONTEXT_TURN_CHARS which is far below MAX_CONTEXT_TOTAL_CHARS, so
    # the guard below can only ever exclude older turns. If a required
    # immediate prior reference still cannot fit, the downstream resolvers
    # abstain (they only bind against the immediately preceding user turn);
    # an older subject is never silently substituted.
    bounded: list[dict[str, Any]] = []
    total = 0
    for item in reversed(normalized):
        if bounded and total + len(item["content"]) > MAX_CONTEXT_TOTAL_CHARS:
            break  # older turns are the ones dropped, newest are kept
        total += len(item["content"])
        bounded.append(item)
    bounded.reverse()  # restore chronological order
    return bounded


def conversation_context_summary(
    bounded: list[dict[str, Any]],
) -> dict[str, Any]:
    """Counts and flags only — raw conversation text never enters features."""
    return {
        "context_turns": len(bounded),
        "context_user_turns": sum(
            1 for item in bounded if item["role"] in _USER_ROLES
        ),
        "has_prior_context": any(
            item["role"] in _USER_ROLES for item in bounded[:-1]
        ) if bounded else False,
    }


def infer_temporal_reference(text: str) -> str | None:
    """Resolve only explicit temporal cues into the closed vocabulary.

    Multiple conflicting cues stay unresolved: a contradictory utterance is
    not resolvable by a deterministic rule, and guessing would fabricate
    temporality that memory formation would then have to distrust.
    """
    normalized = str(text or "")
    historical = bool(_TEMPORAL_HISTORICAL.search(normalized))
    future = bool(_TEMPORAL_FUTURE.search(normalized))
    current = bool(_TEMPORAL_CURRENT.search(normalized))
    if historical and not (future or current):
        return "historical"
    if future and not (historical or current):
        return "future"
    if current and not (historical or future):
        return "current"
    return None


def infer_interpretation_subject(
    text: str,
    *,
    resolved_attribute: str | None,
) -> str | None:
    """Attributable subject continuity for the interpretation receipt.

    ``user`` requires first-person personal deixis or a resolved personal
    attribute; questions about other subjects, code, or documents stay
    unknown. There is deliberately no assistant/other subject inference:
    assistant statements never establish user facts, and third-person
    references require governed entity resolution that does not exist yet.
    """
    normalized = str(text or "")
    if resolved_attribute is not None:
        return SUBJECT_USER
    if _has_topic_first_person(normalized):
        return SUBJECT_USER
    return None


def candidate_interpretations_for(
    *,
    resolved_attribute: str | None,
    intent_label: str | None,
    intent_calibrated: bool,
    intent_confidence: float | None,
) -> tuple[str, ...]:
    """Disclose a memory-recall alternative for uncalibrated personal cues.

    When a personal attribute resolves from context but the intent signal is
    an uncalibrated similarity/heuristic result, the recall interpretation is
    disclosed as a candidate instead of silently overriding the label. CORTEX
    remains the recall decision owner; this only makes the alternative visible.
    """
    if resolved_attribute is None:
        return ()
    if intent_calibrated and (
        intent_confidence is not None and intent_confidence > 0.0
    ):
        return ()
    if intent_label == "memory.recall":
        return ()
    return ("memory.recall",)


__all__ = [
    "MAX_CONTEXT_TURNS",
    "MAX_CONTEXT_TURN_CHARS",
    "MAX_CONTEXT_TOTAL_CHARS",
    "SUBJECT_USER",
    "TEMPORAL_REFERENCE_VALUES",
    "bounded_conversation_context",
    "conversation_context_summary",
    "infer_temporal_reference",
    "infer_interpretation_subject",
    "candidate_interpretations_for",
]
