"""Canonical provider/model identifier contract for live provider inventories.

Model identifiers are provider-owned opaque tokens. The Hermes subscription
proxy (Nous Portal OAuth) publishes alias identifiers with a leading ``~``
(e.g. ``~anthropic/claude-sonnet-latest``); a contract that only accepts an
alphanumeric leading character rejects an authenticated live inventory in
full and prevents any model from being published.

This module is the single shared definition of the bounded identifier shape.
Call sites keep their own semantic checks (credential echo, ``auto`` sentinel,
per-model visibility) on top of it.

Rules:
- 1..200 characters, bounded.
- First character: ASCII letter, digit, or the ``~`` alias marker.
- Remaining characters: letters, digits, and the punctuation set
  ``. _ : / @ + -`` only.
- No whitespace, control characters, or any other punctuation.
"""

from __future__ import annotations

import re

MODEL_ID_MAX_LENGTH = 200

# Field-level pattern (no length bound; callers set max_length separately).
MODEL_ID_PATTERN = r"[A-Za-z0-9~][A-Za-z0-9._:/@+\-]*"
MODEL_ID_FIELD_PATTERN = rf"^{MODEL_ID_PATTERN}$"

_MODEL_ID_FULLMATCH = re.compile(
    rf"[A-Za-z0-9~][A-Za-z0-9._:/@+\-]{{0,{MODEL_ID_MAX_LENGTH - 1}}}"
)


def is_valid_model_id(value: object) -> bool:
    """True when *value* is a bounded, printable provider model identifier."""
    return (
        type(value) is str
        and 0 < len(value) <= MODEL_ID_MAX_LENGTH
        and _MODEL_ID_FULLMATCH.fullmatch(value) is not None
    )
