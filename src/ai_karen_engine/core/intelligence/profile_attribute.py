"""Canonical profile attribute interpretation without modifying user language.

This identifies the requested fact only. It never changes user text, grants recall,
infers a fact, or bypasses tenant/consent/validity checks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .contextual_interpretation import bounded_conversation_context
from .preference_relation import requested_favorite_attribute
from .personal_relation import requested_personal_relation_attribute


def normalize_personal_query(text: str) -> str:
    """Canonicalize typography and whitespace, not vocabulary or tone."""
    return " ".join(str(text or "").casefold().replace("’", "'").split())


# Bounded connective text accommodates tone, filler, and natural word order.
# No prohibited-word vocabulary is maintained here.
_GAP = r"(?:[\w'-]+\s+){0,5}"
_ATTRIBUTE_QUESTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("preferred_name", (
        rf"(?:what(?:\s+is|'s|s)|hats|hat's|remember)\s+{_GAP}my\s+{_GAP}name",
        r"my\s+name\s+is\s+(?:what|who)",
        rf"my\s+{_GAP}name\s+is\s+(?:what|who)",
        rf"what\s+{_GAP}am\s+i\s+{_GAP}called",
        rf"what\s+{_GAP}do\s+(?:you|people|they)\s+call\s+me",
    )),
    ("upbringing_location", (
        rf"where\s+{_GAP}do\s+i\s+{_GAP}grow\s+up",
        rf"where\s+{_GAP}i\s+{_GAP}grew\s+up",
        rf"where\s+{_GAP}did\s+i\s+{_GAP}grow\s+up",
        rf"(?:what(?:\s+is|'s|s))\s+{_GAP}my\s+{_GAP}upbringing",
    )),
    ("origin_location", (
        rf"where\s+{_GAP}(?:am\s+i|i'm|im)\s+from",
        rf"where\s+did\s+i\s+{_GAP}say\s+(?:i'm|i\s+am|im)\s+from",
    )),
    ("birthplace", (
        rf"where\s+{_GAP}was\s+i\s+born(?:\s+at)?",
        rf"(?:what(?:\s+is|'s|s)|tell\s+me)\s+{_GAP}my\s+birthplace",
        rf"(?:what(?:\s+is|'s|s)|tell\s+me)\s+{_GAP}my\s+place\s+of\s+birth",
    )),
    ("residence_location", (rf"where\s+{_GAP}do\s+i\s+{_GAP}live", rf"where\s+{_GAP}am\s+i\s+based")),
    ("work_location", (rf"where\s+{_GAP}do\s+i\s+{_GAP}work", rf"(?:what(?:\s+is|'s|s))\s+{_GAP}my\s+workplace")),
    ("current_location", (rf"where\s+{_GAP}am\s+i\s+(?:currently|right\s+now)",)),
    ("timezone", (
        r"what(?:'s|\s+is|\s+do\s+you\s+know\s+about)?\s+(?:my\s+)?time\s?zone",
        r"what\s+time\s?zone\s+am\s+i\s+in",
        r"which\s+time\s?zone\s+(?:am\s+i\s+in|do\s+i\s+use)",
    )),
)


_PROFILE_SUMMARY = re.compile(
    r"\b(?:who\s+am\s+i|(?:tell|describe|remind)\s+me\s+(?:more\s+)?about\s+(?:me|myself)|"
    r"what\s+(?:(?:do\s+you\s+(?:know|remember|think))|(?:can\s+you\s+share))\s+about\s+me|"
    r"what\s+can\s+you\s+tell\s+me\s+about\s+(?:me|myself)|"
    r"(?:tell|show|list)\s+me\s+(?:everything|all)\s+(?:that\s+)?you\s+"
    r"(?:know|remember)\s+about\s+(?:me|myself))\b"
)


def is_profile_summary_request(text: str) -> bool:
    """Detect explicit user-profile summary intent, including mixed requests."""
    return bool(_PROFILE_SUMMARY.search(normalize_personal_query(text)))



_PROFILE_SUMMARY_AFFIRMATIVE_FOLLOWUPS = frozenset({
    "share please", "please share", "yes please", "yes, please",
    "go ahead", "please do",
})
_PROFILE_SUMMARY_EXPANSION_FOLLOWUPS = frozenset({
    "tell me more", "anything else", "what else", "any more", "anything more",
})
_PROFILE_SUMMARY_EXPANSION_PATTERN = re.compile(
    r"\b(?:tell\s+me\s+more(?:\s+about\s+(?:me|myself))?|"
    r"(?:what|anything)\s+else(?:\s+do\s+you\s+(?:know|remember)\s+about\s+(?:me|myself))?|"
    r"any\s+more|anything\s+more|"
    r"more\s+(?:about\s+(?:me|myself)|details?|than\s+(?:just\s+)?facts)|"
    r"beyond\s+(?:those|these|the)\s+facts|"
    r"go\s+deeper(?:\s+about\s+(?:me|myself))?)\b"
)


def _prior_user_turn_is_profile_summary(messages: list[dict[str, object]]) -> bool:
    """True when the most recent preceding user turn asked about their profile."""
    for item in reversed(messages[:-1]):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").casefold()
        if role == "user":
            prior = str(item.get("content") or "")
            return is_profile_summary_request(prior)
    return False


def is_profile_summary_followup(
    text: str, messages: list[dict[str, object]]
) -> bool:
    """Recognize context-bound affirmative or expansion of user profile facts.

    A model's self-description, assistant offer, or unrelated previous question
    is not evidence about the user. The actual answer must still pass the
    canonical runtime's authorized fact sufficiency checks.
    """
    utterance = normalize_personal_query(text).strip(" ?.!").strip()
    is_affirmative = utterance in _PROFILE_SUMMARY_AFFIRMATIVE_FOLLOWUPS
    is_expansion = (
        utterance in _PROFILE_SUMMARY_EXPANSION_FOLLOWUPS
        or bool(_PROFILE_SUMMARY_EXPANSION_PATTERN.search(utterance))
    )
    if not (is_affirmative or is_expansion):
        return False
    # The most recent preceding user request must be about their own profile.
    # An intervening unrelated user turn breaks discourse continuity.
    return _prior_user_turn_is_profile_summary(messages)


def is_profile_summary_expansion_followup(
    text: str, messages: list[dict[str, object]]
) -> bool:
    """Distinguish new-profile-detail requests from affirmative recap offers."""
    utterance = normalize_personal_query(text).strip(" ?.!").strip()
    return (
        (
            utterance in _PROFILE_SUMMARY_EXPANSION_FOLLOWUPS
            or bool(_PROFILE_SUMMARY_EXPANSION_PATTERN.search(utterance))
        )
        and _prior_user_turn_is_profile_summary(messages)
    )


def requested_profile_attribute(text: str) -> str | None:
    """Resolve one unambiguous attribute, independent of expressive wording."""
    favorite = requested_favorite_attribute(text)
    if favorite:
        return favorite
    if is_profile_summary_request(text):
        return None
    question = normalize_personal_query(text).strip(" ?.!")
    matches = {
        attribute for attribute, patterns in _ATTRIBUTE_QUESTIONS
        if any(re.search(rf"\b{pattern}\b", question) for pattern in patterns)
    }
    if len(matches) == 1:
        return next(iter(matches))
    if matches:
        return None
    # Unknown personal relations use one identity grammar, not a catalog of
    # individual categories; never override the existing canonical predicates.
    return requested_personal_relation_attribute(question)


_SUBJECT_CORRECTION_FOLLOWUP = re.compile(
    r"^(?:no[, ]+)?(?:not\s+yours(?:[, ]+mine)?|yours\?\s*(?:no[, ]+)?mine|"
    r"mine(?:[, ]+not\s+yours)?|i\s+meant\s+mine|for\s+me(?:[, ]+not\s+you)?)$",
    re.IGNORECASE,
)

# Possessive continuations: the same possessive pronoun applied to whatever
# single personal attribute the immediately preceding user turn asked about
# ("Where do I work?" → "What about mine?"). Resolution stays bound to that
# preceding user turn; an intervening unrelated user turn breaks continuity.
_POSSESSIVE_CONTINUATION = frozenset({
    "what about mine", "and mine", "mine too", "what about my one",
    "what about me",
})
_WHAT_ABOUT_MY_PREFIX = re.compile(
    r"^what\s+about\s+(my\s+.{1,120})$", re.IGNORECASE
)

# Negated-state continuations: the utterance negates whatever single personal
# attribute the immediately preceding user turn asked about ("Where do I
# live?" → "Not anymore."). Same previous-turn binding as possessives.
_NEGATION_CONTINUATION = frozenset({
    "not anymore", "no longer", "not now", "not these days",
})


def _previous_profile_reference(
    utterance: str, messages: list[dict[str, object]]
) -> str | None:
    """Bind only to a complete, immediate, unscoped prior user question.

    All callers, including degraded CORTEX and evidence retrieval, use the
    same bounds. A truncated turn is a barrier, not an invitation to search
    older turns. An attribute-only reference cannot carry an inherited scope
    or historical restriction, so those requests require clarification.
    """
    bounded = bounded_conversation_context(messages)
    if not bounded:
        return None
    current = bounded[-1]
    if (
        current["role"] not in {"user", "human"}
        or current.get("truncated") is True
        or normalize_personal_query(current["content"]).strip(" ?.!").strip() != utterance
    ):
        return None
    for item in reversed(bounded[:-1]):
        if item["role"] not in {"user", "human"}:
            continue
        if item.get("truncated") is True:
            return None
        previous = normalize_personal_query(item["content"]).strip(" ?.!")
        if previous == "my name":
            return "preferred_name"
        intent = requested_profile_query(previous)
        if intent.qualifiers or intent.unsupported_context:
            return None
        return intent.attribute
    return None


def _resolve_possessive_continuation(
    utterance: str, messages: list[dict[str, object]]
) -> str | None:
    """Resolve a possessive or negated-state continuation against the preceding user turn.

    "What about mine" inherits the attribute of the most recent preceding
    user turn; "Not anymore" negates it. "What about my name" names the
    attribute explicitly and is resolved directly without inheriting
    anything. No match stays None.
    """
    if utterance in _POSSESSIVE_CONTINUATION or utterance in _NEGATION_CONTINUATION:
        remainder = None
    else:
        prefix_match = _WHAT_ABOUT_MY_PREFIX.match(utterance)
        if prefix_match is None:
            return None
        remainder = str(prefix_match.group(1))
        remainder_normalized = normalize_personal_query(remainder).strip(" ?.!")
        if remainder_normalized == "my name":
            return "preferred_name"
        explicit = requested_profile_attribute(remainder)
        if explicit:
            return explicit
        # An unrecognized possessive phrase ("what about my thingamajig")
        # cannot fabricate an attribute; it still may inherit a preceding
        # question only when the phrase is a bare pronoun, which it is not.
        return None
    return _previous_profile_reference(utterance, messages)


def negated_state_continuation_attribute(
    text: str, messages: list[dict[str, object]]
) -> str | None:
    """Speech-act distinction: a negated-state continuation, not a recall.

    "Not anymore." bound to the immediately preceding user turn rejects the
    CURRENT value of that turn's single personal attribute. This function
    returns the attribute being denied, or None. A denial is not an
    affirmative recall request and carries no replacement value: the
    replacement exists only after the user states it and it passes canonical
    MemoryFormation admission. No binding (no preceding attribute question,
    intervening unrelated user turn, truncated turn) stays None.
    """
    utterance = normalize_personal_query(text).strip(" ?.!").strip()
    if utterance not in _NEGATION_CONTINUATION:
        return None
    return _previous_profile_reference(utterance, messages)


def is_negated_state_continuation(text: str) -> bool:
    """True only for the bounded negation-continuation vocabulary.

    Single vocabulary owner for denial detection; consumers (conversation
    evidence evaluation) must not re-declare the list.
    """
    utterance = normalize_personal_query(text).strip(" ?.!").strip()
    return utterance in _NEGATION_CONTINUATION


def referenced_profile_attribute(
    text: str, messages: list[dict[str, object]]
) -> str | None:
    """Resolve only unambiguous, immediate user-profile follow-up references.

    No model inference, memory reads, or cross-session guesswork. Only recent
    user turns establish the subject; assistant claims never establish facts.
    """
    explicit = requested_profile_attribute(text)
    if explicit:
        return explicit
    if is_profile_summary_request(text):
        return None
    utterance = normalize_personal_query(text).strip(" ?.!").strip()
    if utterance == "my name":
        return "preferred_name"
    is_pronoun_followup = utterance in {"what is it", "what's it", "whats it"}
    is_subject_correction = bool(_SUBJECT_CORRECTION_FOLLOWUP.fullmatch(utterance))
    contextual_continuation = _resolve_possessive_continuation(utterance, messages)
    if (
        not (is_pronoun_followup or is_subject_correction)
        and contextual_continuation is None
    ):
        return None
    if contextual_continuation is not None and not (
        is_pronoun_followup or is_subject_correction
    ):
        return contextual_continuation
    # Resolve a pronoun or subject correction against the immediately preceding
    # user turn when it asked about a single personal attribute.
    return _previous_profile_reference(utterance, messages)


@dataclass(frozen=True, slots=True)
class ProfileQueryIntent:
    """CORTEX/Intelligence-owned meaning of a personal recall question.

    A qualifier names an exact persisted projection ID, never a guessed
    project-name-to-ID relationship. Unsupported temporal/contextual requests
    must not be silently rewritten into a global/current profile question.
    """

    attribute: str | None
    qualifiers: tuple[tuple[str, str], ...] = ()
    unsupported_context: str | None = None


_EXPLICIT_PROFILE_SCOPE = re.compile(
    r"^(?P<base>.+?)\s+(?:for|in)\s+(?P<kind>project|task)\s+"
    r"(?P<identity>[a-z0-9][a-z0-9_-]{0,63})$"
)
_HISTORICAL_PROFILE_SUFFIX = re.compile(
    r"\s+(?:last\s+(?:year|month|week)|yesterday|previously|in\s+(?:19|20)\d{2})$"
)
_CONTEXTUAL_PROFILE_SUFFIX = re.compile(r"\s+(?:for|in|on)\s+\S.+$")


def requested_profile_query(text: str) -> ProfileQueryIntent:
    """Interpret exact ID scope while explicitly refusing ambiguous references.

    This is a narrow deterministic contract. Free-form named project
    disambiguation and historical recall require governed source resolution;
    neither can be fabricated by a chat request or an inference heuristic.
    """
    query = normalize_personal_query(text).strip(" ?.!")
    if not query or is_profile_summary_request(query):
        return ProfileQueryIntent(None)

    historical = _HISTORICAL_PROFILE_SUFFIX.search(query)
    if historical:
        base = query[:historical.start()]
        attribute = requested_profile_attribute(base)
        return ProfileQueryIntent(
            attribute=attribute,
            unsupported_context="historical" if attribute else None,
        )

    scoped = _EXPLICIT_PROFILE_SCOPE.fullmatch(query)
    if scoped:
        attribute = requested_profile_attribute(scoped.group("base"))
        if attribute:
            key = "project_id" if scoped.group("kind") == "project" else "task_id"
            return ProfileQueryIntent(
                attribute=attribute,
                qualifiers=((key, scoped.group("identity")),),
            )

    residual = _CONTEXTUAL_PROFILE_SUFFIX.search(query)
    if residual:
        base = query[:residual.start()]
        attribute = requested_profile_attribute(base)
        if attribute:
            return ProfileQueryIntent(
                attribute=attribute, unsupported_context="unresolved_scope",
            )

    return ProfileQueryIntent(requested_profile_attribute(query))


__all__ = ["normalize_personal_query", "requested_profile_attribute", "referenced_profile_attribute", "is_profile_summary_request", "is_profile_summary_followup",
    "is_profile_summary_expansion_followup", "negated_state_continuation_attribute", "is_negated_state_continuation", "ProfileQueryIntent",
    "requested_profile_query"]
