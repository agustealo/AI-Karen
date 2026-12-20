"""Canonical provider model identifier contract (KHERMES-01 aliases)."""
from __future__ import annotations

import pytest

from ai_karen_engine.utils.model_identity import MODEL_ID_MAX_LENGTH, is_valid_model_id


@pytest.mark.parametrize("value", [
    "fixture/Hermes-model",
    "deepseek/deepseek-v4.1-flash",
    "qwen2.5:7b",
    "~anthropic/claude-sonnet-latest",
    "~google/gemini-helium-latest",
    "~deepseek/deepseek-flash-latest:tee",
    "~openai/gpt-astra-latest",
    "a" * MODEL_ID_MAX_LENGTH,
])
def test_accepts_bounded_provider_tokens(value):
    assert is_valid_model_id(value)


@pytest.mark.parametrize("value", [
    "",
    " leading",
    "trailing ",
    "malformed model",
    "model\tid",
    "model\nid",
    "model#id",
    "-leading-dash",
    ".leading-dot",
    "a" * (MODEL_ID_MAX_LENGTH + 1),
    None,
    123,
    b"bytes-model",
])
def test_rejects_malformed_or_unbounded_tokens(value):
    assert not is_valid_model_id(value)
