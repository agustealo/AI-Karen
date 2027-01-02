"""Memory Worthiness Scorer for AI Karen.

Determines if a signal should be admitted to durable memory.

Admission is a deterministic function of the candidate text and its signal type.
No model participates in the worthiness decision: the salience value is computed
by :func:`compute_salience` and compared against :func:`threshold_for_signal_type`.
A DistilBERT feature-extraction pass used to run first and its output was
discarded, so the only things it could change were latency and whether the
admission gate ran at all (an unavailable model routed the stage to a bespoke
``0.5`` fallback that outranked the real heuristic). Both effects are removed
here; the heuristic and thresholds themselves are unchanged.

DistilBERT remains available to the consumers that use its output
(``ai_karen_engine.core.intelligence.ml.encoders.distilbert`` and the memory
signal services). It is simply not part of this decision.
"""

from __future__ import annotations

from typing import Any

#: Admission threshold for ordinary candidates.
DEFAULT_THRESHOLD = 0.6

#: Lower bar for signal types the user stated directly.
EXPLICIT_SIGNAL_THRESHOLD = 0.4

#: Signal types that admit at :data:`EXPLICIT_SIGNAL_THRESHOLD`.
EXPLICIT_SIGNAL_TYPES = frozenset({"preference", "directive"})

# Salience heuristic: length, structural capitalization and terminal emphasis.
_BASE_SALIENCE = 0.2
_TOKENS_PER_UNIT = 1 / 60.0
_TOKEN_CONTRIBUTION_CEILING = 0.55
_STRUCTURAL_BONUS = 0.05
_STRUCTURAL_MINIMUM_CAPITALIZED_WORDS = 2
_EMPHASIS_BONUS = 0.1
_EMPHASIS_MARKERS = ("?", "!", ":")


def compute_salience(text: str) -> float:
    """Return the deterministic salience of ``text`` in ``[0.0, 1.0]``.

    Longer candidates score higher, capitalized words add a small structural
    bonus, and terminal emphasis adds slightly more. The value is stable for a
    given input: no model, clock, environment or I/O participates.
    """
    candidate = str(text or "")
    words = candidate.split()
    tokens = max(1, len(words))
    capitalized = sum(1 for word in words if word[:1].isupper())
    structural = (
        _STRUCTURAL_BONUS
        if capitalized >= _STRUCTURAL_MINIMUM_CAPITALIZED_WORDS
        else 0.0
    )
    emphasis = (
        _EMPHASIS_BONUS
        if any(marker in candidate for marker in _EMPHASIS_MARKERS)
        else 0.0
    )
    score = _BASE_SALIENCE + min(
        tokens * _TOKENS_PER_UNIT, _TOKEN_CONTRIBUTION_CEILING
    ) + structural + emphasis
    return min(1.0, score)


def threshold_for_signal_type(signal_type: str) -> float:
    """Return the admission threshold for ``signal_type``."""
    if str(signal_type or "") in EXPLICIT_SIGNAL_TYPES:
        return EXPLICIT_SIGNAL_THRESHOLD
    return DEFAULT_THRESHOLD


class MemoryWorthinessScorer:
    """Evaluates if a signal meets the threshold for durable storage."""

    async def evaluate(self, text: str, signal_type: str) -> dict[str, Any]:
        """Return the admission decision for ``text`` as ``signal_type``."""
        salience_score = compute_salience(text)
        threshold = threshold_for_signal_type(signal_type)
        is_worthy = salience_score >= threshold

        return {
            "is_worthy": is_worthy,
            "score": salience_score,
            "threshold": threshold,
            "reason": "Meets salience threshold" if is_worthy else "Below salience threshold",
        }


__all__ = [
    "DEFAULT_THRESHOLD",
    "EXPLICIT_SIGNAL_THRESHOLD",
    "EXPLICIT_SIGNAL_TYPES",
    "MemoryWorthinessScorer",
    "compute_salience",
    "threshold_for_signal_type",
]
