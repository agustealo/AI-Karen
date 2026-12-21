"""Domain-neutral classification of explicit user facts.

This module handles high-confidence first-person statements that are useful for
longitudinal personalization across work, family, relationships, projects,
skills, routines, interests, and travel. It does not persist anything and it
does not infer hidden traits from weak evidence.
"""

from __future__ import annotations

import re

from ai_karen_engine.core.intelligence.correction_intent import (
    is_atomic_correction_value, is_explicit_self_correction,
)

from .signal_models import MemorySignal


_NON_DURABLE_FRAMING = re.compile(
    r"^(?:(?:please\s+)?(?:don'?t|do\s+not|never)\s+(?:remember|save|store|keep|record)\b|"
    r"(?:suppose|hypothetically|imagine(?:\s+if)?|what\s+if|pretend(?:\s+that)?|let'?s\s+say)\b|"
    r"if\s+(?:i\s+(?:lived|worked|were|was|moved|had)|my\s+[a-z]+\s+(?:were|was))\b|"
    r"(?:she|he|they|someone|my\s+(?:friend|coworker|colleague|manager|boss|partner|wife|husband|brother|sister))\s+"
    r"(?:said|says|told|claims|thinks|mentioned)\b)",
    re.IGNORECASE,
)
_COORD_STOP = r"(?=\s+(?:and|but)\s+(?:i(?:'m|'ve|'d|'ll|\s)|my\b)|[.!?]|$)"
_COORD_COMMA_STOP = r"(?=\s+(?:and|but)\s+(?:i(?:'m|'ve|'d|'ll|\s)|my\b)|[.!?,;]|$)"

_TIMEZONE_DECLARATION = re.compile(
    r"(?i)\bmy\s+timezone\s+is\s+([A-Za-z][A-Za-z0-9_+\-/]{0,63})\b"
)
_RELATIONSHIP = re.compile(
    r"(?i)\bmy\s+"
    r"(wife|husband|partner|spouse|mother|mom|father|dad|son|daughter|"
    r"brother|sister|manager|boss|coworker|colleague|friend|client)\s+"
    rf"is\s+([A-Za-z][A-Za-z' -]{{0,80}}?){_COORD_COMMA_STOP}"
)
_WORK_AS = re.compile(
    rf"(?i)\bi\s+(?:work|am working)\s+as\s+(?:an?\s+)?(.+?){_COORD_STOP}"
)
_SELF_ROLE = re.compile(
    r"(?i)\bi(?:'m| am)\s+(?:an?\s+)"
    r"((?:licensed\s+|certified\s+|senior\s+|lead\s+|professional\s+)?"
    rf"[A-Za-z][A-Za-z' -]{{1,80}}?){_COORD_COMMA_STOP}"
)
_EMPLOYER = re.compile(
    rf"(?i)\bi\s+work\s+(?:at|for)\s+(.+?){_COORD_STOP}"
)
_BUSINESS = re.compile(
    rf"(?i)\bi\s+(?:own|run|operate)\s+(?:a\s+|an\s+|the\s+)?(.+?){_COORD_STOP}"
)
_SKILLED_IN = re.compile(
    rf"(?i)\bi(?:'m| am)\s+(?:skilled|experienced|proficient)\s+in\s+(.+?){_COORD_STOP}"
)
_KNOW_HOW = re.compile(
    rf"(?i)\bi\s+know\s+how\s+to\s+(.+?){_COORD_STOP}"
)
_ROUTINE = re.compile(
    rf"(?i)\bi\s+(usually|normally|typically)\s+(.+?){_COORD_STOP}"
)
_INTERESTED_IN = re.compile(
    rf"(?i)\bi(?:'m| am)\s+interested\s+in\s+(.+?){_COORD_STOP}"
)
_FOLLOW = re.compile(
    rf"(?i)\bi\s+(?:follow|track|watch)\s+(.+?){_COORD_STOP}"
)
_PROJECT = re.compile(
    rf"(?i)\bi(?:'m| am)\s+(?:working on|building|developing)\s+(.+?){_COORD_STOP}"
)
_TRAVEL = re.compile(
    r"(?i)\bi(?:'m| am)\s+(?:planning\s+(?:a\s+)?trip|traveling|travelling|going)\s+"
    rf"(?:to\s+)?(.+?){_COORD_STOP}"
)


# Temporary travel/current-presence statements are not residence updates.
# Distinguish today's visited place from durable home and origin locations.
_TEMPORARY_PRESENCE = re.compile(
    r"(?i)(?:\bi(?:'m| am)\s+(?:currently\s+|over\s+|currently\s+over\s+)?(?:in|visiting|staying\s+in)|"
    r"\bi(?:'ve| have)\s+been\s+(?:staying\s+in|over\s+in|in)|"
    r"(?:^|[.!?]\s+)(?:i\s+(?:just\s+)?)?(?:just\s+)?(?:landed|arrived)\s+in)\s+"
    r"(?P<place>[A-Z][A-Za-z.' -]{0,70}?)"
    r"(?=\s+(?:on\s+vacation|on\s+holiday|for\s+(?:vacation|a\s+trip|work|a\s+couple|the\s+past|\d+)|"
    r"yesterday\b|today\b|right\s+now\b|currently\b|visiting\b|and\b|but\b)|[,.!?;]|$)"
)

_NON_CURRENT_PRESENCE_CONTEXT = re.compile(
    r"(?i)\b(?:before|once|twice|times|previously|in\s+the\s+past|used\s+to|"
    r"trouble|danger|debt|love|pain|school|college|class|meeting|session|"
    r"software|engineering|development|finance|marketing|sales|business|general|fact)\b"
)

_TEMPORARY_HOME_PRESENCE = re.compile(
    r"(?i)(?:^|[.!?]\s+)(?P<place>[A-Z][A-Za-z.' -]{1,50}?)(?:'s|’s|\s+has)\s+been\s+home\s+for\s+"
    r"(?:the\s+past\s+)?(?:a\s+few|a\s+couple\s+of|several|one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:days?|weeks?|months?)"
)

_CURRENT_LOCATION_CORRECTION_CUE = re.compile(
    r"(?i)\b(?:nah|nope|actually|instead|no\s+longer|not\s+(?:currently\s+)?in\s+[A-Za-z]+)\b"
)

# A short explicit self-description is conversational evidence, not proof of
# birthplace, citizenship, ancestry, or current physical location.
_SELF_DESCRIPTION = re.compile(
    r"(?i)\bi\s+(?:am\s+)?(?:an?\s+)?"
    r"(?P<description>[A-Za-z][A-Za-z'-]{2,45})"
    r"(?=\s*[,;.!?]|$)"
)

_LOCATION_PATTERNS = (
    ("current_location", "current", re.compile(
        r"(?i)\b(?:i(?:'m| am)\s+(?:currently|right now)\s+in|"
        r"currently\s+i(?:'m| am)\s+in)\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("residence_location", "residence_update", re.compile(
        r"(?i)\bi\s+(?:recently\s+|just\s+)?(?:moved|relocated)\s+to\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("residence_location", "residence_update", re.compile(
        r"(?i)\bi\s+now\s+(?:live|reside)\s+in\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("residence_location", "residence", re.compile(
        r"(?i)\bi\s+(?:live|reside)\s+in\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("residence_location", "residence", re.compile(
        r"(?i)\bi(?:'m| am)\s+based\s+in\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("work_location", "workplace", re.compile(
        r"(?i)\bi\s+(?:work|am\s+working)\s+in\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    ("birthplace", "birthplace", re.compile(
        r"(?i)\bmy\s+(?:place\s+of\s+birth|birthplace)\s+is\s+(.+?)(?=[,.!?;]|$)"
    )),
    ("birthplace", "birthplace", re.compile(
        r"(?i)\b(?:i\s+(?:was\s+)?born\s+in|born\s+in)\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
    # Explicit first-person clauses frequently omit the repeated subject:
    # "I am Jamaican, from Jamaica, grew up in NYC, living in Detroit".
    ("origin_location", "origin", re.compile(
        r"(?i)\bi(?:'m| am)\s+[A-Za-z][A-Za-z'-]{2,45}\s*,\s*from\s+(.+?)(?=[,.!?;]|$)"
    )),
    ("upbringing_location", "upbringing", re.compile(
        r"(?i)\b(?:i\s+)?(?:grew|grow)\s+up\s+in\s+(.+?)(?=[,.!?;]|$)"
    )),
    ("residence_location", "residence", re.compile(
        r"(?i)(?:\bi(?:'m| am)\s+living\s+in|,\s*living\s+in)\s+(.+?)(?=[,.!?;]|$)"
    )),
    ("origin_location", "origin", re.compile(
        r"(?i)\bi(?:'m| am)\s+(?:originally\s+)?from\s+(.+?)(?=\s+(?:and|but)\s+(?:i\b|my\b|born\b)|[,.!?;]|$)"
    )),
)


def is_direct_general_correction_claim(clause: str, attribute: str) -> bool:
    """Require an atomic anchored match of an existing direct-fact grammar.

    Limit the additional correction admission to employer and location
    predicates whose classifiers provide a concrete first-person pattern.
    Other classifiers must establish their own direct attribution first.
    """
    patterns = (
        (_EMPLOYER,) if attribute == "employer"
        else tuple(pattern for key, _, pattern in _LOCATION_PATTERNS if key == attribute)
    )
    statement = clause.rstrip(".!").strip()
    if not statement:
        return False
    return any(
        is_atomic_correction_value(match.group(1))
        for pattern in patterns
        if (match := pattern.fullmatch(statement)) is not None
    )


def classify_general_user_facts(text: str) -> list[MemorySignal]:
    """Return high-confidence explicit facts without domain-specific persistence."""

    raw_normalized = " ".join(str(text or "").strip().split())
    if not raw_normalized:
        return []
    declarative_sentences: list[str] = []
    for raw_sentence in re.split(r"(?<=[.!?¿])\s+", raw_normalized):
        sentence = raw_sentence.strip()
        if not sentence:
            continue
        if sentence.endswith(("?", "\u00bf")):
            # Preserve a declarative prefix before a trailing question clause
            # (e.g. "I Jamaican, where am I from?"), while dropping pure questions.
            if re.match(
                r"(?i)^(?:where|who|what|when|why|how|do|does|did|am|is|are|was|were|can|could|will|would|should)\b",
                sentence,
            ):
                continue
            prefix = re.split(
                r",\s*(?:and\s+)?(?:where|who|what|when|why|how|do|does|did|am|is|are|was|were|can|could|will|would|should)\b",
                sentence,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
            if prefix and prefix != sentence and not prefix.endswith(("?", "\u00bf")):
                declarative_sentences.append(prefix)
            continue
        declarative_sentences.append(sentence)
    normalized = " ".join(declarative_sentences)
    if not normalized:
        return []
    if _NON_DURABLE_FRAMING.match(normalized.replace("’", "'")):
        return []

    signals: list[MemorySignal] = []

    self_description = _SELF_DESCRIPTION.search(normalized)
    # "Where am I from?" contains the fragment "I from", but that is not
    # an explicit self-description. Admit only a user-owned clause boundary.
    if self_description and (
        self_description.start() == 0
        or normalized[:self_description.start()].rstrip().endswith(
            (",", ".", ";", "!", "?")
        )
    ):
        description = _clean(self_description.group("description"))
        # Do not infer a national origin from a demonym-shaped adjective, and
        # do not commit unconstrained personal identity claims to long-term
        # memory without the existing memory admission process.
        if description and description.casefold() not in {"not", "don't", "dont", "going", "trying"}:
            signals.append(
                MemorySignal(
                    text=self_description.group(0),
                    signal_type="identity_fact",
                    confidence=0.87,
                    scope="session",
                    metadata={
                        "source": "explicit_general_fact_rule",
                        "explicit_user_statement": True,
                        "semantic_class": "self_description",
                        "attribute": "self_description",
                        "normalized_value": description,
                        "retention_scope": "session",
                        "stability": "short_term",
                        "not_verified_birthplace": True,
                    },
                )
            )

    temporary = _TEMPORARY_PRESENCE.search(normalized)
    if temporary and not _NON_CURRENT_PRESENCE_CONTEXT.search(normalized):
        place = _clean_location_value(temporary.group("place"))
        if place:
            # Admission, expiration and active-location arbitration remain
            # governed by the canonical memory lifecycle.
            temp_extra: dict[str, object] = {
                "location_type": "current",
                "stability": "short_term",
                "context_kind": (
                    "travel" if re.search(
                        r"(?i)\b(?:vacation|holiday|trip|visiting)\b",
                        normalized,
                    ) else "current_presence"
                ),
                "temporal_source": "explicit_user_statement",
            }
            if _CURRENT_LOCATION_CORRECTION_CUE.search(normalized):
                temp_extra["explicit_correction"] = True
            signals.append(
                _profile_fact(
                    text=temporary.group(0),
                    category="location",
                    attribute="current_location",
                    value=place,
                    semantic_class="location",
                    confidence=0.98,
                    extra=temp_extra,
                )
            )
    else:
        temp_home = _TEMPORARY_HOME_PRESENCE.search(normalized)
        if temp_home:
            place = _clean_location_value(temp_home.group("place"))
            if place:
                signals.append(
                    _profile_fact(
                        text=temp_home.group(0),
                        category="location",
                        attribute="current_location",
                        value=place,
                        semantic_class="location",
                        confidence=0.92,
                        extra={
                            "location_type": "current",
                            "stability": "short_term",
                            "context_kind": "temporary_presence",
                            "permanence_uncertain": True,
                            "temporal_source": "explicit_user_statement",
                        },
                    )
                )

    for attribute, location_type, pattern in _LOCATION_PATTERNS:
        for match in pattern.finditer(normalized):
            # Subject-omitted coordinated clauses are user facts only when
            # anchored by an explicit first-person statement in this turn.
            if attribute in {"upbringing_location", "residence_location"} and not re.search(
                r"(?i)\bi(?:\s|\x27m\b)", normalized
            ):
                continue
            if temporary and attribute == "current_location" and match.start() == temporary.start():
                continue
            value = _clean_location_value(match.group(1))
            if not value:
                continue
            extra_loc: dict[str, object] = {
                "location_type": "residence" if location_type == "residence_update" else location_type,
                "stability": "short_term" if location_type == "current" else "long_term",
            }
            if location_type == "residence_update":
                extra_loc["explicit_correction"] = True
            signals.append(
                _profile_fact(
                    text=match.group(0),
                    category="location",
                    attribute=attribute,
                    value=value,
                    semantic_class="identity" if location_type in {"birthplace", "origin"} else "location",
                    confidence=0.98,
                    extra=extra_loc,
                )
            )

    timezone_decl = _TIMEZONE_DECLARATION.search(normalized)
    if timezone_decl:
        candidate = timezone_decl.group(1)
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            candidate = ""
        if candidate:
            signals.append(
                _profile_fact(
                    text=timezone_decl.group(0),
                    category="preference",
                    attribute="timezone",
                    value=candidate,
                    semantic_class="preference",
                    confidence=0.98,
                    extra={
                        "temporal_source": "explicit_user_statement",
                        "validated": "iana",
                    },
                )
            )

    relationship = _RELATIONSHIP.search(normalized)
    if relationship:
        role = _clean(relationship.group(1)).casefold()
        person = _clean(relationship.group(2))
        if person and _looks_like_person_name(person):
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="relationship",
                    attribute=f"relationship.{role}",
                    value=person,
                    semantic_class="relationship",
                    confidence=0.98,
                    extra={"relationship_type": role},
                )
            )

    work_as = _WORK_AS.search(normalized)
    if work_as:
        role = _clean(work_as.group(1))
        if role:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="work",
                    attribute="occupation",
                    value=role,
                    semantic_class="work",
                    confidence=0.97,
                )
            )
    else:
        self_role = _SELF_ROLE.search(normalized)
        if self_role:
            role = _clean(self_role.group(1))
            if _plausible_role(role):
                signals.append(
                    _profile_fact(
                        text=normalized,
                        category="work",
                        attribute="occupation",
                        value=role,
                        semantic_class="work",
                        confidence=0.92,
                    )
                )

    employer = _EMPLOYER.search(normalized)
    if employer:
        organization = _clean(employer.group(1))
        if organization:
            signals.append(
                _profile_fact(
                    text=employer.group(0),
                    category="work",
                    attribute="employer",
                    value=organization,
                    semantic_class="work",
                    confidence=0.97,
                )
            )

    business = _BUSINESS.search(normalized)
    if business:
        value = _clean(business.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="work",
                    attribute=f"business.{_slug(value)}",
                    value=value,
                    semantic_class="business",
                    confidence=0.95,
                )
            )

    skill_match = _SKILLED_IN.search(normalized)
    if skill_match:
        value = _clean(skill_match.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="skill",
                    attribute=f"skill.{_slug(value)}",
                    value=value,
                    semantic_class="skill",
                    confidence=0.95,
                )
            )

    know_how = _KNOW_HOW.search(normalized)
    if know_how:
        value = _clean(know_how.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="skill",
                    attribute=f"skill.{_slug(value)}",
                    value=value,
                    semantic_class="skill",
                    confidence=0.93,
                )
            )

    routine = _ROUTINE.search(normalized)
    if routine:
        activity = _clean(routine.group(2))
        if activity:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="routine",
                    attribute=f"routine.{_slug(activity)}",
                    value=activity,
                    semantic_class="routine",
                    confidence=0.92,
                    extra={"frequency_word": routine.group(1).casefold()},
                )
            )

    interested = _INTERESTED_IN.search(normalized)
    if interested:
        value = _clean(interested.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="interest",
                    attribute=f"interest.{_slug(value)}",
                    value=value,
                    semantic_class="interest",
                    confidence=0.91,
                )
            )

    followed = _FOLLOW.search(normalized)
    if followed:
        value = _clean(followed.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="interest",
                    attribute=f"interest.{_slug(value)}",
                    value=value,
                    semantic_class="interest",
                    confidence=0.88,
                    extra={"interest_mode": "tracked"},
                )
            )

    project = _PROJECT.search(normalized)
    if project:
        value = _clean(project.group(1))
        if value:
            signals.append(
                _profile_fact(
                    text=normalized,
                    category="project",
                    attribute=f"project.{_slug(value)}",
                    value=value,
                    semantic_class="project",
                    confidence=0.94,
                    extra={"lifecycle_state": "active"},
                )
            )

    travel = _TRAVEL.search(normalized)
    if travel:
        detail = _clean(travel.group(1))
        if detail:
            signals.append(
                MemorySignal(
                    text=normalized,
                    signal_type="prospective_event",
                    confidence=0.94,
                    scope="user",
                    metadata={
                        "source": "explicit_general_fact_rule",
                        "explicit_user_statement": True,
                        "semantic_class": "prospective_event",
                        "event_type": "travel",
                        "attribute": "travel_plan",
                        "temporal_text": detail,
                        "retention_scope": "user_profile",
                        "lifecycle_state": "dormant",
                    },
                )
            )

    # A correction belongs to the user-authored utterance, not to a fixed
    # profile attribute or a transport-supplied overwrite flag.
    if is_explicit_self_correction(normalized):
        for signal in signals:
            if (
                signal.signal_type == "profile_fact"
                and signal.metadata.get("explicit_user_statement") is True
            ):
                signal.metadata["explicit_correction"] = True

    return _dedupe(signals)


def _profile_fact(
    *,
    text: str,
    category: str,
    attribute: str,
    value: str,
    semantic_class: str,
    confidence: float,
    extra: dict[str, object] | None = None,
) -> MemorySignal:
    metadata: dict[str, object] = {
        "source": "explicit_general_fact_rule",
        "explicit_user_statement": True,
        "semantic_class": semantic_class,
        "category": category,
        "attribute": attribute,
        "normalized_value": value,
        "retention_scope": "user_profile",
        "stability": "long_term",
    }
    if extra:
        metadata.update(extra)
    return MemorySignal(
        text=text,
        signal_type="profile_fact",
        confidence=confidence,
        scope="user",
        metadata=metadata,
    )


def _clean(value: str) -> str:
    return " ".join(str(value or "").strip(" \t\n\r.,;:!?").split())


# Discourse particles after an asserted place are not part of its name.
# Preserve the user's original utterance as provenance while normalizing value.
_TRAILING_LOCATION_DISCOURSE = re.compile(
    r"(?i)(?:\s*,?\s+(?:though|however|by the way|yesterday|today|right now|currently|for now|permanently)"
    r"|\s+for\s+(?:a\s+couple(?:\s+of)?|the\s+past|several|a\s+few|\d+)\s+(?:days?|weeks?|months?))+$"
)


def _clean_location_value(value: str) -> str:
    cleaned = _clean(value)
    return _clean(_TRAILING_LOCATION_DISCOURSE.sub("", cleaned))


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    return normalized[:80] or "item"


def _plausible_role(value: str) -> bool:
    """Promote durable self-roles, not temporary descriptions."""

    lowered = value.casefold()
    role_terms = {
        "accountant",
        "analyst",
        "architect",
        "artist",
        "carpenter",
        "chef",
        "consultant",
        "contractor",
        "dad",
        "designer",
        "developer",
        "doctor",
        "driver",
        "electrician",
        "engineer",
        "entrepreneur",
        "father",
        "founder",
        "lawyer",
        "manager",
        "marketer",
        "mechanic",
        "mother",
        "nurse",
        "owner",
        "parent",
        "plumber",
        "researcher",
        "salesperson",
        "student",
        "teacher",
        "technician",
        "writer",
    }
    tokens = {
        token.strip(" ,./_-").casefold()
        for token in value.split()
        if token.strip(" ,./_-")
    }
    return bool(tokens & role_terms)


def _looks_like_person_name(value: str) -> bool:
    tokens = [token for token in value.split() if token]
    if not tokens or len(tokens) > 5:
        return False
    return all(token[0].isupper() for token in tokens if token[0].isalpha())


def _dedupe(signals: list[MemorySignal]) -> list[MemorySignal]:
    seen: set[tuple[str, str, str]] = set()
    result: list[MemorySignal] = []
    for signal in signals:
        key = (
            signal.signal_type,
            str(signal.metadata.get("attribute") or ""),
            str(signal.metadata.get("normalized_value") or signal.text).casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(signal)
    return result


__all__ = ["classify_general_user_facts"]
