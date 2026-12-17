"""Deterministic semantic memory classification for explicit user statements.

This module owns only memory-candidate semantics. It does not authorize writes,
persist data, rank recall, or infer hidden reasoning. Model-assisted formation
may enrich these candidates later through prompt contracts, but explicit user
statements are classified deterministically first so identity/preferences/goals
remain reliable when NLP models degrade.
"""

from __future__ import annotations

import re

from ai_karen_engine.core.intelligence.profile_attribute import (normalize_personal_query, requested_profile_attribute, is_profile_summary_request)
from ai_karen_engine.core.intelligence.correction_intent import (
    explicit_self_correction_clause, is_atomic_correction_value,
    is_explicit_self_correction,
)
from ai_karen_engine.core.intelligence.preference_relation import extract_favorite_assertion
from ai_karen_engine.core.intelligence.personal_relation import extract_personal_relation

from .general_fact_classifier import classify_general_user_facts, is_direct_general_correction_claim
from .signal_models import MemorySignal


_NON_DURABLE_TURN_FRAMING = re.compile(
    r"^(?:(?:please\s+)?(?:don'?t|do\s+not|never)\s+(?:remember|save|store|keep|record)\b|"
    r"(?:suppose|hypothetically|imagine(?:\s+if)?|what\s+if|pretend(?:\s+that)?|let'?s\s+say)\b|"
    r"if\s+(?:i\s+(?:lived|worked|were|was|moved|had)|my\s+[a-z]+\s+(?:were|was))\b|"
    r"(?:she|he|they|someone|my\s+(?:friend|coworker|colleague|manager|boss|partner|wife|husband|brother|sister))\s+"
    r"(?:said|says|told|claims|thinks|mentioned)\b)",
    re.IGNORECASE,
)

_NAME = re.compile(
    r"(?i)\b(?:my name is|call me)\s+([A-Za-z][A-Za-z' -]{0,60}?)"
    r"(?=\s+(?:and|but)\s+(?:i(?:'m|'ve|'d|'ll|\s)|my\b)|[.!?,;]|$)"
)
# KPERSONAL-02 IDCONT-02: an unambiguous self-designation immediately
# confirmed by an explicit name-confirming phrase. Both parts are
# required: the confirming phrase is what makes the preceding token an
# asserted name, so bare states ("I am tired") and occupations ("I am a
# developer") never match, and the value stays atomic and name-shaped.
_SELF_NAME_WITH_CONFIRMATION = re.compile(
    r"(?i)^\s*i(?:'m|\s+am)\s+"
    r"(?P<name>[A-Za-z][A-Za-z' -]{0,60}?)"
    r"\s*[,.;!]?\s*"
    r"(?:that'?s|thats|that\s+is)\s+my\s+name\s*[.!?,]*\s*$"
)
_GOAL_PATTERNS = (
    re.compile(r"(?i)\bmy goal is\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bi(?:'m| am) trying to\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bi want to\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bi plan to\s+(.+?)(?=[.!?]|$)"),
)
_INTERVIEW = re.compile(
    r"(?i)\b(?:i have|i(?:'ve| have) got|i(?:'m| am) scheduled for)\s+"
    r"(?:an?\s+)?(?:job\s+)?interview\b(.*?)(?=[.!?]|$)"
)
_INTERVIEW_CANCELLED = re.compile(
    r"(?i)\b(?:my\s+)?(?:job\s+)?interview\b.*\b(?:was|is|got)\s+cancel(?:led|ed)\b"
)
_INTERVIEW_DONE = re.compile(
    r"(?i)\b(?:my\s+)?(?:job\s+)?interview\b.*\b(?:is|was)\s+(?:done|over|finished|completed)\b"
)
_JOB_OFFER = re.compile(
    r"(?i)\b(?:i got the job|they offered me the job|i got an? offer)\b"
)
_GOAL_ABANDON = re.compile(
    r"(?i)\bi(?:'m| am| have)?\s*(?:no longer|not)\s+(?:trying to|working on)\s+(.+?)(?=[.!?]|$)"
)
_GOAL_STOPPED = re.compile(
    r"(?i)\bi\s+(?:stopped|quit|gave up)\s+(?:trying to|working on)?\s*(.+?)(?=[.!?]|$)"
)
_OPEN_LOOP_PATTERNS = (
    re.compile(r"(?i)\bi still need to\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bi need to follow up(?: with| on)?\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bi promised to\s+(.+?)(?=[.!?]|$)"),
    re.compile(r"(?i)\bwe still need to\s+(.+?)(?=[.!?]|$)"),
)
_OPEN_LOOP_DONE = re.compile(
    r"(?i)\bi\s+(?:finished|completed|handled|took care of)\s+(.+?)(?=[.!?]|$)"
)


_EXPLICIT_MEMORY_SAVE = re.compile(
    r"^(?:(?:please|can you|could you|i want you to)\s+)?"
    r"(?:remember|save|store)"
    r"(?:\s+(?:for future conversations|for later|long[- ]term|permanently|in (?:your )?memory))?"
    r"\s+(?P<target>this|that(?:\s+(?:my|i)\b.+?)?|my\b.+?|the\b.+?|what i (?:just )?(?:said|told you))"
    r"(?:\s+(?:for future conversations|for later|long[- ]term|permanently|in (?:your )?memory))?[.!?]*$",
    re.IGNORECASE,
)
_MEMORY_SAVE_DEICTIC_TARGETS = {
    "this",
    "that",
    "what i said",
    "what i just said",
    "what i told you",
    "what i just told you",
}
_MEMORY_SAVE_TARGET_STOPWORDS = {
    "my",
    "the",
    "a",
    "an",
    "of",
    "to",
    "for",
    "in",
    "on",
    "about",
    "information",
    "info",
    "fact",
    "facts",
}


def _normalize_save_text(text: str) -> str:
    return " ".join(str(text or "").casefold().replace("’", "'").split())


_PERSONAL_RECALL_QUERY = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?"
    r"(?:who\s+am\s+i|where\s+(?:am|was)\s+i\s+(?:from|born|currently|right now|based)|"
    r"where\s+did\s+i\s+grow\s+up|"
    r"where\s+do\s+i\s+(?:live|work)|"
    r"(?:what\s+is|what's|whats|hats|hat's)\s+my\s+.+|"
    r"what\s+(?:are|was|were)\s+my\s+.+|"
    r"what\s+do\s+you\s+(?:remember|know)\s+about\s+me|"
    r"do\s+you\s+remember\s+my\s+.+|"
    r"what\s+did\s+i\s+tell\s+you\s+about\s+.+|"
    r"i\s+already\s+told\s+you(?:\s+.+)?)"
    r"[?.!]*$",
    re.IGNORECASE,
)


def is_personal_memory_recall_query(text: str) -> bool:
    """Recognize a bounded recall cue; authorization remains with policy."""
    normalized = normalize_personal_query(text)
    return (bool(_PERSONAL_RECALL_QUERY.fullmatch(normalized))
            or is_profile_summary_request(text)
            or requested_profile_attribute(text) is not None)


def is_explicit_memory_save_request(text: str) -> bool:
    """Recognize bounded user-directed save intent, never authorize a write."""
    normalized = _normalize_save_text(text)
    if _EXPLICIT_MEMORY_SAVE.fullmatch(normalized):
        return True
    # Combined first-person identity + save command is explicit user consent,
    # but this signal does not bypass the runtime memory-write policy gate.
    if re.fullmatch(
        r"my name is [a-z][a-z' -]{0,60}?[, ]+remember (?:it|this)[.!?]*",
        normalized,
    ):
        return True
    return False


def explicit_memory_save_target_terms(text: str) -> frozenset[str] | None:
    """Return semantic target terms, or an empty set for deictic save requests."""
    match = _EXPLICIT_MEMORY_SAVE.fullmatch(_normalize_save_text(text))
    if not match:
        return None

    target = " ".join(str(match.group("target") or "").split())
    if target in _MEMORY_SAVE_DEICTIC_TARGETS:
        return frozenset()

    terms = {
        token
        for token in re.findall(r"[a-z0-9]+", target)
        if token not in _MEMORY_SAVE_TARGET_STOPWORDS
    }
    return frozenset(terms)


def memory_save_request_matches_signal(text: str, signal: MemorySignal) -> bool:
    """Match a requested fact to an attribute, not just a shared generic word."""
    target_terms = explicit_memory_save_target_terms(text)
    if target_terms is None:
        return False
    if not target_terms:
        return True

    metadata = signal.metadata or {}
    attribute = str(metadata.get("attribute") or "").casefold()
    attribute_terms = set(
        re.findall(r"[a-z0-9]+", attribute.replace("_", " ").replace(".", " "))
    )
    # Explicit canonical attributes take priority over broad overlapping
    # category words such as "location", "relationship" and "work".
    if attribute and attribute_terms.issubset(target_terms):
        return True

    generic_terms = {"location", "place", "fact", "memory", "information"}
    specific_target_terms = target_terms - generic_terms
    if not specific_target_terms:
        return False

    # A location-qualified request may only select another location
    # attribute if the subtype itself also matches. "residence location"
    # must not match "current location" just because both say location.
    location_attributes = {
        "birthplace",
        "origin_location",
        "upbringing_location",
        "residence_location",
        "work_location",
        "current_location",
    }
    if attribute in location_attributes and "location" in target_terms:
        return False

    semantic_text = " ".join(
        str(value or "")
        for value in (
            signal.text,
            signal.signal_type,
            attribute,
            metadata.get("category"),
            metadata.get("semantic_class"),
            metadata.get("relationship_type"),
            metadata.get("goal_type"),
            metadata.get("event_type"),
        )
    ).casefold()
    semantic_terms = set(
        re.findall(r"[a-z0-9]+", semantic_text.replace("_", " ").replace(".", " "))
    )
    return any(
        requested == semantic
        or (
            min(len(requested), len(semantic)) >= 4
            and (requested.startswith(semantic) or semantic.startswith(requested))
        )
        for requested in specific_target_terms
        for semantic in semantic_terms
    )


def is_direct_profile_correction(text: str, attribute: str) -> bool:
    """Verify direct atomic attribution, not merely a correction preamble."""
    clause = explicit_self_correction_clause(text)
    if clause is None:
        return False
    statement = clause.rstrip(".!").strip()
    # Existing value captures can span sentences under fullmatch. Accept
    # only an atomic clause; compound or punctuated values need a separately
    # attributable structured correction, not an inferred second claim.
    if not statement or re.search(r"[.!?;:,]|\b(?:and|but|or)\b", statement, re.I):
        return False
    if attribute == "preferred_name":
        match = _NAME.fullmatch(statement)
        if match is not None and is_atomic_correction_value(match.group(1)):
            return True
        # IDCONT-02: the confirmed self-name construction is an equally
        # unambiguous direct preferred_name attribution.
        confirmed = _SELF_NAME_WITH_CONFIRMATION.fullmatch(statement)
        return confirmed is not None and is_atomic_correction_value(
            confirmed.group("name")
        )
    return is_direct_general_correction_claim(statement, attribute)


def classify_explicit_user_memory(text: str) -> list[MemorySignal]:
    """Return high-confidence typed candidates from explicit first-person claims."""

    normalized = " ".join(str(text or "").strip().split())
    if not normalized:
        return []
    if _NON_DURABLE_TURN_FRAMING.match(normalized.replace("’", "'")):
        return []

    signals: list[MemorySignal] = []

    name_match = _NAME.search(normalized)
    confirmed_name_match = _SELF_NAME_WITH_CONFIRMATION.fullmatch(normalized)
    if confirmed_name_match is None and is_direct_profile_correction(
        normalized, "preferred_name"
    ):
        # The correction grammar already verifies atomic, self-authored
        # attribution. Reuse its clause rather than classifying a second
        # independent correction grammar or expanding write authorization.
        clause = explicit_self_correction_clause(normalized)
        if clause is not None:
            confirmed_name_match = _SELF_NAME_WITH_CONFIRMATION.fullmatch(clause)
    if name_match or confirmed_name_match:
        # A trailing request to remember the assertion is an instruction,
        # not part of the person's name.
        raw_name = re.sub(
            r"(?i)\s+(?:please\s+)?remember\s+(?:it|this|that)\s*$",
            "",
            (
                name_match.group(1) if name_match
                else confirmed_name_match.group("name")
            ),
        )
        value = _clean_value(raw_name)
        if value and (
            name_match is not None
            or is_atomic_correction_value(value)
        ):
            signals.append(
                MemorySignal(
                    text=f"My name is {value}",
                    signal_type="identity_fact",
                    confidence=0.98,
                    scope="user",
                    metadata={
                        "source": "explicit_semantic_rule",
                        "explicit_user_statement": True,
                        "semantic_class": "identity",
                        "category": "identity",
                        "attribute": "preferred_name",
                        "normalized_value": value,
                        "explicit_correction": is_explicit_self_correction(normalized),
                        "retention_scope": "user_profile",
                    },
                )
            )

    favorite = extract_favorite_assertion(normalized)
    if favorite is not None:
        asserted = favorite.modality == "asserted"
        durable = asserted and favorite.temporal_scope is None
        signals.append(
            MemorySignal(
                text=f"My favorite {favorite.domain} is {favorite.value}",
                signal_type="preference",
                confidence=0.98 if asserted else 0.70,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "preference",
                    "category": "preference",
                    "attribute": favorite.attribute,
                    # The attribute already identifies the preference domain.
                    # Do not insert an additional semantic-scope qualifier:
                    # pre-MI06 favorite_color facts have no "domain" field.
                    "preference_domain": favorite.domain,
                    "normalized_value": favorite.value,
                    "assertion_modality": favorite.modality,
                    "explicit_correction": favorite.explicit_correction,
                    "evidence_text": favorite.evidence_text,
                    # Without a validity window, temporal and uncertain
                    # candidates cannot become unqualified durable facts.
                    "retention_scope": "user_profile" if durable else "session",
                    "stability": (
                        "long_term" if durable
                        else "temporary" if favorite.temporal_scope else "uncertain"
                    ),
                    "temporal_scope": favorite.temporal_scope,
                },
            )
        )

    if _INTERVIEW_CANCELLED.search(normalized):
        signals.append(
            MemorySignal(
                text=normalized,
                signal_type="prospective_transition",
                confidence=0.99,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "prospective_transition",
                    "event_type": "job_interview",
                    "target_state": "cancelled",
                    "transition_reason": "user_reported_cancelled",
                    "retention_scope": "user_profile",
                },
            )
        )
    elif _INTERVIEW_DONE.search(normalized):
        signals.append(
            MemorySignal(
                text=normalized,
                signal_type="prospective_transition",
                confidence=0.98,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "prospective_transition",
                    "event_type": "job_interview",
                    "target_state": "completed",
                    "transition_reason": "user_reported_completed",
                    "retention_scope": "user_profile",
                },
            )
        )
    elif _JOB_OFFER.search(normalized):
        signals.append(
            MemorySignal(
                text=normalized,
                signal_type="prospective_transition",
                confidence=0.99,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "prospective_transition",
                    "event_type": "job_interview",
                    "target_state": "completed",
                    "transition_reason": "job_offer_received",
                    "outcome": "job_offer",
                    "retention_scope": "user_profile",
                },
            )
        )

    goal_abandon = _GOAL_ABANDON.search(normalized) or _GOAL_STOPPED.search(normalized)
    if goal_abandon:
        description = _clean_value(goal_abandon.group(1))
        signals.append(
            MemorySignal(
                text=normalized,
                signal_type="goal_transition",
                confidence=0.98,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "goal_transition",
                    "target_state": "abandoned",
                    "target_description": description or None,
                    "transition_reason": "user_abandoned_goal",
                    "retention_scope": "user_profile",
                },
            )
        )

    open_loop_done = _OPEN_LOOP_DONE.search(normalized)
    if open_loop_done:
        description = _clean_value(open_loop_done.group(1))
        if description:
            signals.append(
                MemorySignal(
                    text=normalized,
                    signal_type="open_loop_transition",
                    confidence=0.97,
                    scope="user",
                    metadata={
                        "source": "explicit_semantic_rule",
                        "explicit_user_statement": True,
                        "semantic_class": "open_loop_transition",
                        "target_state": "completed",
                        "target_description": description,
                        "transition_reason": "user_reported_completed",
                        "retention_scope": "user_profile",
                    },
                )
            )
    else:
        for pattern in _OPEN_LOOP_PATTERNS:
            match = pattern.search(normalized)
            if match:
                description = _clean_value(match.group(1))
                if description:
                    signals.append(
                        MemorySignal(
                            text=normalized,
                            signal_type="open_loop",
                            confidence=0.96,
                            scope="user",
                            metadata={
                                "source": "explicit_semantic_rule",
                                "explicit_user_statement": True,
                                "semantic_class": "open_loop",
                                "loop_type": "unfinished_work",
                                "description": description,
                                "lifecycle_state": "open",
                                "retention_scope": "user_profile",
                            },
                        )
                    )
                break

    interview_match = _INTERVIEW.search(normalized)
    has_prospective_transition = any(
        signal.signal_type == "prospective_transition" for signal in signals
    )
    if interview_match and not has_prospective_transition:
        detail = _clean_value(interview_match.group(1))
        signals.append(
            MemorySignal(
                text=normalized,
                signal_type="prospective_event",
                confidence=0.96,
                scope="user",
                metadata={
                    "source": "explicit_semantic_rule",
                    "explicit_user_statement": True,
                    "semantic_class": "prospective_event",
                    "event_type": "job_interview",
                    "attribute": "job_interview",
                    "temporal_text": detail or None,
                    "retention_scope": "user_profile",
                    "lifecycle_state": "dormant",
                },
            )
        )

    has_goal_transition = any(
        signal.signal_type == "goal_transition" for signal in signals
    )
    for pattern in _GOAL_PATTERNS:
        if has_goal_transition:
            break
        match = pattern.search(normalized)
        if match:
            description = _clean_value(match.group(1))
            if description and not _looks_like_event_duplicate(description, signals):
                signals.append(
                    MemorySignal(
                        text=normalized,
                        signal_type="goal",
                        confidence=0.95,
                        scope="user",
                        metadata={
                            "source": "explicit_semantic_rule",
                            "explicit_user_statement": True,
                            "semantic_class": "goal",
                            "goal_type": "explicit",
                            "description": description,
                            "retention_scope": "user_profile",
                            "lifecycle_state": "active",
                        },
                    )
                )
            break

    signals.extend(classify_general_user_facts(normalized))

    # One relation grammar covers unfamiliar attributes without adding a
    # bespoke category rule. Existing specialized identity/preference signals
    # always retain their established semantics and projection identities.
    relation = extract_personal_relation(normalized)
    if relation is not None and not any(
        signal.signal_type in {"identity_fact", "profile_fact", "preference"}
        and signal.metadata.get("explicit_user_statement") is True
        for signal in signals
    ):
        durable = (
            relation.modality == "asserted"
            and relation.temporal_scope is None
            and relation.durable_hint
        )
        signals.append(MemorySignal(
            text=relation.evidence_text,
            signal_type="profile_fact",
            confidence=0.96 if durable else 0.65,
            scope="user",
            metadata={
                "source": "explicit_open_relation",
                "explicit_user_statement": True,
                "semantic_class": "personal_relation",
                "category": "personal_relation",
                "attribute": relation.attribute,
                "relation_predicate": relation.predicate,
                "normalized_value": relation.value,
                "assertion_modality": relation.modality,
                "explicit_correction": relation.explicit_correction,
                "temporal_scope": relation.temporal_scope,
                "evidence_text": relation.evidence_text,
                "retention_scope": "user_profile" if durable else "session",
                "stability": (
                    "long_term" if durable else
                    "temporary" if relation.temporal_scope else
                    "uncertain" if relation.modality != "asserted" else
                    "unverified_durability"
                ),
            },
        ))
    return _dedupe(signals)


def _dedupe(signals: list[MemorySignal]) -> list[MemorySignal]:
    seen: set[tuple[str, str, str]] = set()
    result: list[MemorySignal] = []
    for signal in signals:
        key = (
            signal.signal_type,
            str(signal.metadata.get("attribute") or ""),
            str(
                signal.metadata.get("normalized_value")
                or signal.metadata.get("description")
                or signal.text
            ).casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(signal)
    return result


def _clean_value(value: str) -> str:
    return " ".join(str(value or "").strip(" \t\n\r.,;:!?").split())


def _looks_like_event_duplicate(
    description: str,
    existing: list[MemorySignal],
) -> bool:
    if not any(signal.signal_type == "prospective_event" for signal in existing):
        return False
    lowered = description.casefold()
    return "interview" in lowered


__all__ = [
    "classify_explicit_user_memory",
    "explicit_memory_save_target_terms",
    "is_explicit_memory_save_request",
    "memory_save_request_matches_signal",
    "is_personal_memory_recall_query",
]
