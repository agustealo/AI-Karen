"""Canonical deterministic title and revision helpers for conversations (KSR-TITLE).

Pure, zero-I/O title derivation used at conversation creation and completed-turn
persistence so meaningful transcripts never stay stuck on "New Conversation",
empty shells never receive fabricated titles, and manual renames are protected
by monotonic title revisions.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

DEFAULT_CONVERSATION_TITLES = frozenset(
    {
        "new conversation",
        "new chat",
        "untitled conversation",
        "untitled chat",
    }
)
TITLE_MAX_LENGTH = 64
TITLE_USER_MAX_LENGTH = 160

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_LEADING_MARKDOWN_RE = re.compile(r"^(?:[#>*-]+|\d+[.)])\s+")
_REQUEST_WRAPPERS = (
    "search the web for ",
    "could you please ",
    "can you please ",
    "could you help me ",
    "can you help me ",
    "please help me ",
    "i would like you to ",
    "i'd like you to ",
    "i want you to ",
    "i want the ",
    "you gonna tell me ",
    "tell me about ",
    "help me ",
    "please ",
    "use our ",
)


def is_default_conversation_title(title: Optional[str]) -> bool:
    """Return True when title is absent, blank, or a placeholder bootstrap label."""
    if title is None:
        return True
    normalized = " ".join(str(title).strip().split()).casefold()
    return not normalized or normalized in DEFAULT_CONVERSATION_TITLES


def current_title_revision(metadata: Optional[Dict[str, Any]]) -> int:
    """Safely read non-negative integer title_revision from conversation metadata."""
    if not isinstance(metadata, dict):
        return 0
    raw = metadata.get("title_revision")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return 0


def next_title_revision(metadata: Optional[Dict[str, Any]]) -> int:
    """Return the next monotonic title revision number."""
    return current_title_revision(metadata) + 1


def _strip_wrappers(text: str) -> str:
    """Strip verbose English request wrappers only when meaningful subject remains."""
    candidate = text.strip()
    changed = True
    while changed:
        changed = False
        folded = candidate.casefold()
        for prefix in _REQUEST_WRAPPERS:
            if folded.startswith(prefix):
                remainder = candidate[len(prefix) :].strip()
                if sum(1 for ch in remainder if ch.isalnum()) >= 3:
                    candidate = remainder
                    changed = True
                    break
    return candidate


def _capitalize_initial(text: str) -> str:
    """Capitalize only an initial lowercase character while preserving internal casing."""
    if not text:
        return text
    if text[0].islower():
        return text[0].upper() + text[1:]
    return text


def _truncate_word_boundary(text: str, max_len: int = TITLE_MAX_LENGTH) -> str:
    """Bound text to max_len characters without mid-word cuts when avoidable."""
    if len(text) <= max_len:
        return text
    limit = max(1, max_len - 1)
    cut = text[:limit].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= max(12, limit // 2):
        cut = cut[:last_space].rstrip(" ,;:-")
    return f"{cut}…"


def derive_deterministic_conversation_title(
    user_text: str, assistant_text: str = ""
) -> Optional[str]:
    """Derive a concise, multilingual-preserving title from the first meaningful user turn.

    Never fabricates a title for empty or punctuation-only input, and never
    returns placeholder bootstrap labels.
    """
    del assistant_text  # Reserved for future grounded multi-turn signal without ungrounded claims.
    cleaned = " ".join(str(user_text or "").strip().split())
    while True:
        stripped = _LEADING_MARKDOWN_RE.sub("", cleaned).strip()
        if stripped == cleaned:
            break
        cleaned = stripped
    cleaned = cleaned.strip("\"'`")
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        return None
    if is_default_conversation_title(cleaned):
        return None

    sentences = [part.strip() for part in _SENTENCE_SPLIT_RE.split(cleaned) if part.strip()]
    if len(sentences) >= 2 and len(sentences[0]) <= 28:
        first_sent = sentences[0]
        second_sent = _strip_wrappers(sentences[1])
        if second_sent and any(ch.isalnum() for ch in second_sent):
            second_fmt = _capitalize_initial(second_sent)
            combined = f"{first_sent} {second_fmt}"
            candidate = combined if len(combined) <= TITLE_MAX_LENGTH else second_fmt
        else:
            candidate = _strip_wrappers(first_sent)
    elif sentences:
        candidate = _strip_wrappers(sentences[0])
    else:
        candidate = _strip_wrappers(cleaned)

    if len(candidate) > 20:
        candidate = candidate.rstrip(".!?").strip()

    if not candidate or not any(ch.isalnum() for ch in candidate) or is_default_conversation_title(candidate):
        return None

    candidate = _capitalize_initial(candidate)
    return _truncate_word_boundary(candidate, TITLE_MAX_LENGTH)
