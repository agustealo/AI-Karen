"""Non-authoritative conversation grouping and relatedness suggestions (KSR-ORGANIZATION).

All groupings and related-conversation links derived here are strictly read-only,
in-memory projections. They NEVER persist collections, modify conversation
titles/metadata, merge conversations, or write to personal memory.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

COLLECTION_NAME_MAX_LENGTH = 80
COLLECTION_DESCRIPTION_MAX_LENGTH = 240
SUGGESTION_AUTHORITY = "suggested"
SAVED_COLLECTION_AUTHORITY = "saved_collection"

_GENERIC_TITLES = frozenset(
    {
        "",
        "new conversation",
        "new chat",
        "untitled",
        "untitled chat",
        "untitled conversation",
        "conversation",
    }
)

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "all",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "chat",
        "conversation",
        "conversations",
        "could",
        "day",
        "did",
        "do",
        "does",
        "doing",
        "for",
        "from",
        "get",
        "gonna",
        "got",
        "had",
        "has",
        "have",
        "hello",
        "help",
        "hey",
        "hi",
        "how",
        "i",
        "if",
        "in",
        "inside",
        "into",
        "is",
        "it",
        "its",
        "it's",
        "just",
        "karen",
        "know",
        "like",
        "make",
        "me",
        "more",
        "my",
        "new",
        "no",
        "not",
        "now",
        "of",
        "on",
        "one",
        "or",
        "our",
        "out",
        "please",
        "question",
        "reply",
        "search",
        "see",
        "should",
        "so",
        "some",
        "tell",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "today",
        "up",
        "untitled",
        "use",
        "using",
        "want",
        "was",
        "we",
        "what",
        "whats",
        "what's",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

_TOKEN_RE = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)

_STOPWATCH_TERMS = frozenset({"stopwatch", "timer"})
_PYTHON_DOC_QUALIFIERS = frozenset(
    {
        "documentation",
        "docs",
        "doc",
        "official",
        "programming",
        "language",
        "library",
        "reference",
        "history",
        "guide",
        "manual",
        "research",
        "sdk",
    }
)
_PLANNING_STRONG_TERMS = frozenset(
    {
        "afternoon",
        "agenda",
        "briefing",
        "calendar",
        "daily",
        "itinerary",
        "morning",
        "routine",
        "schedule",
        "scheduled",
        "scheduling",
        "tomorrow",
    }
)
_PLANNING_PLAN_CONTEXT = frozenset(
    {
        "afternoon",
        "day",
        "evening",
        "morning",
        "my",
        "personal",
        "today",
        "tomorrow",
        "week",
        "weekend",
        "workday",
    }
)
_MULTILINGUAL_TOKENS = frozenset(
    {
        "bonjour",
        "buenas",
        "creole",
        "gracias",
        "gwaan",
        "hola",
        "jamaican",
        "merci",
        "multilingual",
        "oye",
        "pase",
        "patois",
        "pidgin",
        "que",
        "qué",
        "sak",
        "salut",
        "spanish",
        "translate",
        "translation",
        "wetin",
    }
)
_MULTILINGUAL_PHRASES = (
    "wa a gwaan",
    "wah gwaan",
    "sak pase",
    "n ap boule",
    "nap boule",
    "que pasa",
    "qué pasa",
    "mi fi",
    "mi own language",
    "my own language",
    "deh yah",
    "wetin dey",
    "how far",
)


def normalize_collection_name(name: object) -> str:
    """Validate and normalize a user-owned collection name."""
    if not isinstance(name, str) or "\x00" in name:
        raise ValueError("invalid_collection_name")
    collapsed = " ".join(name.strip().split())
    if not collapsed or len(collapsed) > COLLECTION_NAME_MAX_LENGTH:
        raise ValueError("invalid_collection_name")
    return collapsed


def normalize_collection_description(description: object) -> Optional[str]:
    """Validate and normalize an optional collection description."""
    if description is None:
        return None
    if not isinstance(description, str) or "\x00" in description:
        raise ValueError("invalid_collection_description")
    collapsed = " ".join(description.strip().split())
    if not collapsed:
        return None
    if len(collapsed) > COLLECTION_DESCRIPTION_MAX_LENGTH:
        raise ValueError("invalid_collection_description")
    return collapsed


@dataclass(frozen=True)
class OrganizationCandidate:
    conversation_id: str
    title: str
    summary: Optional[str]
    tags: tuple[str, ...]
    is_active: bool
    updated_at: datetime
    sample_user_texts: tuple[str, ...] = ()


@dataclass(frozen=True)
class SuggestedGroupMember:
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool


@dataclass(frozen=True)
class SuggestedConversationGroup:
    suggestion_key: str
    suggested_name: str
    group_kind: str
    authority: str
    persisted: bool
    reasons: tuple[str, ...]
    shared_terms: tuple[str, ...]
    members: tuple[SuggestedGroupMember, ...]


@dataclass(frozen=True)
class RelatedConversationItem:
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool
    authority: str
    persisted: bool
    relationship_kind: str
    score: float
    reasons: tuple[str, ...]
    shared_terms: tuple[str, ...]
    collection_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ExtractedFeatures:
    candidate: OrganizationCandidate
    normalized_title: str
    is_boilerplate: bool
    tokens: frozenset[str]
    raw_lower: str
    themes: Mapping[str, tuple[str, ...]]


def _ascii_fold(token: str) -> str:
    decomposed = unicodedata.normalize("NFKD", token)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _has_non_ascii_alpha(text: str) -> bool:
    return any(ord(ch) > 127 and ch.isalpha() for ch in text)


def _extract_tokens(texts: Iterable[str]) -> frozenset[str]:
    found: set[str] = set()
    for chunk in texts:
        for match in _TOKEN_RE.findall(str(chunk or "").lower()):
            cleaned = match.strip("'’-")
            if len(cleaned) < 2:
                continue
            folded = _ascii_fold(cleaned)
            if cleaned not in _STOPWORDS:
                found.add(cleaned)
            if folded and folded not in _STOPWORDS:
                found.add(folded)
    return frozenset(found)


def _raw_all_words(text: str) -> frozenset[str]:
    return frozenset(
        _ascii_fold(m.strip("'’-"))
        for m in _TOKEN_RE.findall(text.lower())
        if m.strip("'’-")
    )


def _is_boilerplate(candidate: OrganizationCandidate) -> bool:
    title_norm = " ".join(str(candidate.title or "").strip().lower().split())
    has_summary = bool(candidate.summary and candidate.summary.strip())
    has_tags = any(str(tag).strip() for tag in candidate.tags)
    has_samples = any(str(text).strip() for text in candidate.sample_user_texts)
    return title_norm in _GENERIC_TITLES and not (has_summary or has_tags or has_samples)


def _extract_features(candidate: OrganizationCandidate) -> _ExtractedFeatures:
    title_text = str(candidate.title or "").strip()
    normalized_title = " ".join(title_text.lower().split())
    boilerplate = _is_boilerplate(candidate)
    if boilerplate:
        return _ExtractedFeatures(
            candidate=candidate,
            normalized_title=normalized_title,
            is_boilerplate=True,
            tokens=frozenset(),
            raw_lower="",
            themes={},
        )

    all_parts = [
        "" if normalized_title in _GENERIC_TITLES else title_text,
        candidate.summary or "",
        *candidate.tags,
        *candidate.sample_user_texts,
    ]
    joined = " ".join(part for part in all_parts if part).strip()
    raw_lower = " ".join(joined.lower().split())
    tokens = _extract_tokens(all_parts)
    all_words = _raw_all_words(joined)

    themes: Dict[str, tuple[str, ...]] = {}

    # 1. Stopwatch & Time Plugin theme
    sw_cues = [term for term in ("stopwatch", "timer") if term in tokens]
    if "plugin" in tokens and ("time" in tokens or "query" in tokens or sw_cues):
        sw_cues.append("plugin")
    elif "plugin" in tokens and "stopwatch" in raw_lower:
        sw_cues.append("plugin")
    if sw_cues:
        themes["stopwatch"] = tuple(dict.fromkeys(sw_cues))

    # 2. Python documentation research theme
    if "python" in tokens:
        py_cues = ["python"] + [
            term
            for term in ("documentation", "docs", "official", "programming", "library", "reference", "history")
            if term in tokens
        ]
        if any(q in tokens for q in _PYTHON_DOC_QUALIFIERS) or len(py_cues) >= 1:
            themes["python"] = tuple(dict.fromkeys(py_cues[:4]))

    # 3. Multilingual & Creole dialogue theme
    ml_cues: List[str] = []
    for phrase in _MULTILINGUAL_PHRASES:
        if phrase in raw_lower or phrase in _ascii_fold(raw_lower):
            ml_cues.append(phrase)
    for tok in sorted(_MULTILINGUAL_TOKENS):
        if tok in tokens or tok in all_words:
            ml_cues.append(tok)
    if _has_non_ascii_alpha(joined):
        ml_cues.append("non-ascii-script")
    if ml_cues:
        themes["multilingual"] = tuple(dict.fromkeys(ml_cues[:4]))

    # 4. Personal planning & schedules theme
    plan_cues = [
        term
        for term in sorted(_PLANNING_STRONG_TERMS)
        if term in tokens or term in all_words
    ]
    if "plan" in tokens and (all_words & _PLANNING_PLAN_CONTEXT or "plan my" in raw_lower):
        plan_cues.insert(0, "plan")
    if "planning" in tokens and "planning" not in plan_cues:
        plan_cues.append("planning")
    if plan_cues:
        themes["planning"] = tuple(dict.fromkeys(plan_cues[:4]))

    return _ExtractedFeatures(
        candidate=candidate,
        normalized_title=normalized_title,
        is_boilerplate=False,
        tokens=tokens,
        raw_lower=raw_lower,
        themes=themes,
    )


_THEME_META = {
    "stopwatch": (
        "topic:stopwatch-time-plugin",
        "Stopwatch & Time Plugin",
        "topic",
        "Shared stopwatch / time plugin terms",
    ),
    "python": (
        "topic:python-documentation",
        "Python Documentation & Research",
        "topic",
        "Shared Python documentation and research terms",
    ),
    "multilingual": (
        "language:multilingual-dialogue",
        "Multilingual & Creole Dialogue",
        "language",
        "Shared non-English, creole, or translation cues",
    ),
    "planning": (
        "planning:personal-planning",
        "Personal Planning & Schedules",
        "planning",
        "Shared personal planning or scheduling terms",
    ),
}


def _to_member(candidate: OrganizationCandidate) -> SuggestedGroupMember:
    display_title = str(candidate.title or "").strip() or "Untitled conversation"
    return SuggestedGroupMember(
        conversation_id=str(candidate.conversation_id),
        title=display_title,
        updated_at=candidate.updated_at,
        is_active=bool(candidate.is_active),
    )


def build_suggested_conversation_groups(
    candidates: Sequence[OrganizationCandidate],
    *,
    max_groups: int = 8,
) -> tuple[SuggestedConversationGroup, ...]:
    """Group non-boilerplate owned conversations into read-only, non-authoritative suggestions."""
    if max_groups < 1:
        return ()

    # Preserve distinct canonical conversations even when titles match.
    unique_candidates: Dict[str, OrganizationCandidate] = {}
    for cand in candidates:
        cid = str(cand.conversation_id)
        if cid not in unique_candidates:
            unique_candidates[cid] = cand

    features = [_extract_features(cand) for cand in unique_candidates.values()]
    substantive = [feat for feat in features if not feat.is_boilerplate]
    if len(substantive) < 2:
        return ()

    groups: List[SuggestedConversationGroup] = []
    covered_member_sets: set[frozenset[str]] = set()

    # Phase 1: Transparent thematic clusters (stopwatch, Python docs, multilingual, planning).
    for theme_key in ("stopwatch", "python", "multilingual", "planning"):
        matched = [feat for feat in substantive if theme_key in feat.themes]
        if len(matched) < 2:
            continue
        matched_sorted = sorted(
            matched,
            key=lambda item: (item.candidate.updated_at, item.candidate.conversation_id),
            reverse=True,
        )
        member_ids = frozenset(str(m.candidate.conversation_id) for m in matched_sorted)
        covered_member_sets.add(member_ids)
        cue_counts: Dict[str, int] = {}
        for item in matched_sorted:
            for cue in item.themes[theme_key]:
                cue_counts[cue] = cue_counts.get(cue, 0) + 1
        shared_terms = tuple(
            cue for cue, _ in sorted(cue_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
        )
        skey, sname, gkind, base_reason = _THEME_META[theme_key]
        groups.append(
            SuggestedConversationGroup(
                suggestion_key=skey,
                suggested_name=sname,
                group_kind=gkind,
                authority=SUGGESTION_AUTHORITY,
                persisted=False,
                reasons=(
                    f"{base_reason} ({len(matched_sorted)} conversations)",
                    "Suggested grouping only — save as a collection to keep.",
                ),
                shared_terms=shared_terms,
                members=tuple(_to_member(item.candidate) for item in matched_sorted),
            )
        )

    # Phase 2: Repeated non-boilerplate identical titles (never merged, only grouped).
    by_title: Dict[str, List[_ExtractedFeatures]] = {}
    for feat in substantive:
        if feat.normalized_title and feat.normalized_title not in _GENERIC_TITLES:
            by_title.setdefault(feat.normalized_title, []).append(feat)
    for norm_title, items in by_title.items():
        if len(items) < 2:
            continue
        member_ids = frozenset(str(i.candidate.conversation_id) for i in items)
        if member_ids in covered_member_sets:
            continue
        covered_member_sets.add(member_ids)
        sorted_items = sorted(
            items,
            key=lambda item: (item.candidate.updated_at, item.candidate.conversation_id),
            reverse=True,
        )
        display = str(sorted_items[0].candidate.title).strip()
        groups.append(
            SuggestedConversationGroup(
                suggestion_key=f"title:{norm_title[:48]}",
                suggested_name=display[:COLLECTION_NAME_MAX_LENGTH],
                group_kind="topic",
                authority=SUGGESTION_AUTHORITY,
                persisted=False,
                reasons=(
                    f"Shared conversation title across {len(sorted_items)} separate threads",
                    "Conversations remain independent and are never automatically merged.",
                ),
                shared_terms=tuple(sorted(_extract_tokens([display]))[:4]),
                members=tuple(_to_member(item.candidate) for item in sorted_items),
            )
        )

    # Phase 3: General multi-token clusters not already captured above.
    token_docs: Dict[str, List[_ExtractedFeatures]] = {}
    for feat in substantive:
        for tok in feat.tokens:
            if len(tok) >= 4:
                token_docs.setdefault(tok, []).append(feat)

    max_df = max(2, int(len(substantive) * 0.7))
    pair_shared: Dict[Tuple[int, int], set[str]] = {}
    for tok, docs in token_docs.items():
        if not (2 <= len(docs) <= max_df):
            continue
        indices = sorted(substantive.index(d) for d in docs)
        for i_pos, idx_a in enumerate(indices):
            for idx_b in indices[i_pos + 1 :]:
                pair_shared.setdefault((idx_a, idx_b), set()).add(tok)

    signature_clusters: Dict[Tuple[str, str], set[int]] = {}
    for (idx_a, idx_b), shared in pair_shared.items():
        if len(shared) < 2:
            continue
        top_two = tuple(
            sorted(shared, key=lambda t: (len(token_docs.get(t, ())), t))[:2]
        )
        sig = (top_two[0], top_two[1])
        signature_clusters.setdefault(sig, set()).update((idx_a, idx_b))

    for (term_a, term_b), member_idxs in sorted(
        signature_clusters.items(), key=lambda kv: (-len(kv[1]), kv[0])
    ):
        members_list = [substantive[idx] for idx in sorted(member_idxs)]
        member_ids = frozenset(str(m.candidate.conversation_id) for m in members_list)
        if member_ids in covered_member_sets:
            continue
        covered_member_sets.add(member_ids)
        sorted_items = sorted(
            members_list,
            key=lambda item: (item.candidate.updated_at, item.candidate.conversation_id),
            reverse=True,
        )
        groups.append(
            SuggestedConversationGroup(
                suggestion_key=f"terms:{term_a}-{term_b}",
                suggested_name=f"{term_a.title()} & {term_b.title()}"[:COLLECTION_NAME_MAX_LENGTH],
                group_kind="topic",
                authority=SUGGESTION_AUTHORITY,
                persisted=False,
                reasons=(
                    f"Shared topic terms: {term_a}, {term_b}",
                    "Suggested grouping only — save as a collection to keep.",
                ),
                shared_terms=(term_a, term_b),
                members=tuple(_to_member(item.candidate) for item in sorted_items),
            )
        )

    groups.sort(
        key=lambda g: (
            len(g.members),
            max((m.updated_at for m in g.members), default=datetime.min),
            g.suggested_name.lower(),
        ),
        reverse=True,
    )
    return tuple(groups[:max_groups])


def find_related_conversations(
    target: OrganizationCandidate,
    candidates: Sequence[OrganizationCandidate],
    *,
    saved_collections_by_conversation: Mapping[str, Sequence[str]] = {},
    limit: int = 5,
) -> tuple[RelatedConversationItem, ...]:
    """Return bounded saved-collection and non-authoritative related conversations."""
    bounded_limit = max(1, min(int(limit), 10))
    target_id = str(target.conversation_id)
    target_feat = _extract_features(target)
    target_collections = list(saved_collections_by_conversation.get(target_id, ()))
    target_col_fold = {c.casefold(): c for c in target_collections if str(c).strip()}

    items: List[RelatedConversationItem] = []
    seen_ids: set[str] = {target_id}

    for cand in candidates:
        cid = str(cand.conversation_id)
        if cid in seen_ids:
            continue
        seen_ids.add(cid)

        cand_collections = list(saved_collections_by_conversation.get(cid, ()))
        shared_collections = tuple(
            c for c in cand_collections if str(c).strip() and str(c).casefold() in target_col_fold
        )

        feat = _extract_features(cand)
        shared_themes = [
            t for t in target_feat.themes.keys() if t in feat.themes
        ]
        shared_tokens = sorted(
            t for t in (target_feat.tokens & feat.tokens) if len(t) >= 3
        )

        if shared_collections:
            score = min(0.99, round(0.90 + 0.03 * len(shared_collections), 4))
            reasons: List[str] = [
                f"In saved collection: {', '.join(shared_collections)}"
            ]
            if shared_tokens:
                reasons.append(f"Shared terms: {', '.join(shared_tokens[:3])}")
            items.append(
                RelatedConversationItem(
                    conversation_id=cid,
                    title=str(cand.title or "").strip() or "Untitled conversation",
                    updated_at=cand.updated_at,
                    is_active=bool(cand.is_active),
                    authority=SAVED_COLLECTION_AUTHORITY,
                    persisted=True,
                    relationship_kind="shared_collection",
                    score=score,
                    reasons=tuple(reasons),
                    shared_terms=tuple(shared_tokens[:4]),
                    collection_names=shared_collections,
                )
            )
            continue

        if target_feat.is_boilerplate or feat.is_boilerplate:
            continue

        union_len = len(target_feat.tokens | feat.tokens)
        jaccard = (len(shared_tokens) / union_len) if union_len > 0 else 0.0
        same_title = (
            bool(target_feat.normalized_title)
            and target_feat.normalized_title not in _GENERIC_TITLES
            and target_feat.normalized_title == feat.normalized_title
        )
        theme_boost = min(0.45, 0.28 * len(shared_themes))
        token_boost = 0.45 * jaccard + min(0.24, 0.08 * len(shared_tokens))
        title_boost = 0.20 if same_title else 0.0
        raw_score = min(0.89, round(theme_boost + token_boost + title_boost, 4))
        if raw_score < 0.25:
            continue

        reasons = []
        if same_title:
            reasons.append("Matching conversation title")
        if shared_themes:
            readable_themes = ", ".join(
                _THEME_META[t][1] for t in shared_themes if t in _THEME_META
            )
            if readable_themes:
                reasons.append(f"Shared focus: {readable_themes}")
        if shared_tokens:
            reasons.append(f"Shared terms: {', '.join(shared_tokens[:4])}")
        if not reasons:
            reasons.append("Related conversation context")

        relationship_kind = (
            "shared_language_context"
            if shared_themes == ["multilingual"] and not shared_tokens
            else ("shared_language_context" if "multilingual" in shared_themes and len(shared_themes) == 1 and len(shared_tokens) < 2 else "shared_topic")
        )
        shared_terms = tuple(shared_tokens[:4])
        if not shared_terms and shared_themes:
            cue_pool: List[str] = []
            for t in shared_themes:
                cue_pool.extend(target_feat.themes.get(t, ()))
            shared_terms = tuple(dict.fromkeys(cue_pool))[:4]

        items.append(
            RelatedConversationItem(
                conversation_id=cid,
                title=str(cand.title or "").strip() or "Untitled conversation",
                updated_at=cand.updated_at,
                is_active=bool(cand.is_active),
                authority=SUGGESTION_AUTHORITY,
                persisted=False,
                relationship_kind=relationship_kind,
                score=raw_score,
                reasons=tuple(reasons),
                shared_terms=shared_terms,
                collection_names=(),
            )
        )

    items.sort(
        key=lambda item: (
            item.score,
            item.updated_at,
            item.conversation_id,
        ),
        reverse=True,
    )
    return tuple(items[:bounded_limit])
