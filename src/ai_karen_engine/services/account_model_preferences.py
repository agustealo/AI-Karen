"""Shared validation for the existing account-owned Conversation preference.

This module has no persistence, provider or execution authority.
"""

from __future__ import annotations

from typing import Any

from ai_karen_engine.core.expression.preference_bindings import EXPRESSION_MODEL_PREFERENCES_KEY

MODEL_SELECTION_KEY = "model_selection"
MODEL_SELECTION_REVISION_KEY = "model_selection_revision"
MAX_MODEL_SELECTION_REVISION = 2**53 - 1


class AccountPreferenceConflict(ValueError):
    """The observed preference revision is stale."""


class AccountPreferenceScopeError(ValueError):
    """The authenticated account scope changed before the mutation."""


class AccountPreferenceStateError(ValueError):
    """The persisted preference state is not safe to mutate."""


def model_selection_revision(preferences: object) -> int:
    """Legacy records start at zero; malformed revisions never reset to zero."""
    if preferences is None:
        return 0
    if not isinstance(preferences, dict):
        raise AccountPreferenceStateError("Account preferences are invalid")
    revision = preferences.get(MODEL_SELECTION_REVISION_KEY, 0)
    if type(revision) is not int or not 0 <= revision <= MAX_MODEL_SELECTION_REVISION:
        raise AccountPreferenceStateError("Account model preference revision is invalid")
    return revision


def parse_account_model_selection(preferences: object) -> tuple[str, str] | None:
    """Read an entire saved routing hint or none; never infer half a pair."""
    try:
        model_selection_revision(preferences)
    except AccountPreferenceStateError:
        return None
    selection = preferences.get(MODEL_SELECTION_KEY) if isinstance(preferences, dict) else None
    return parse_model_selection_pair(selection)


def parse_model_selection_pair(selection: object) -> tuple[str, str] | None:
    """Validate a complete desired provider/model pair across preference scopes."""
    if not isinstance(selection, dict):
        return None
    provider, model = selection.get("provider"), selection.get("model")
    if (
        not isinstance(provider, str)
        or not provider
        or provider != provider.strip()
        or len(provider) > 100
        or not isinstance(model, str)
        or not model
        or model != model.strip()
        or model.casefold() == "auto"
        or len(model) > 250
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in provider + model)
    ):
        return None
    return provider, model


def patch_account_preferences(
    current: object,
    patch: dict[str, Any],
    *,
    expected_model_selection_revision: int | None = None,
) -> dict[str, Any]:
    """Apply a patch to a freshly row-locked account; never persist a stale snapshot."""
    if current is not None and not isinstance(current, dict):
        raise AccountPreferenceStateError("Account preferences are invalid")
    if not isinstance(patch, dict):
        raise ValueError("Account preference patch must be an object")
    merged = dict(current or {})
    if expected_model_selection_revision is None:
        if EXPRESSION_MODEL_PREFERENCES_KEY in patch:
            raise ValueError("Use the Expression preference endpoint to change role preferences")
        if MODEL_SELECTION_KEY in patch or MODEL_SELECTION_REVISION_KEY in patch:
            raise ValueError("Use the account model-selection endpoint to change model preference")
        merged.update(patch)
        return merged
    if set(patch) != {MODEL_SELECTION_KEY}:
        raise ValueError("Model preference mutation must contain only the model selection")
    if type(expected_model_selection_revision) is not int or not (
        0 <= expected_model_selection_revision < MAX_MODEL_SELECTION_REVISION
    ):
        raise ValueError("Expected model preference revision is invalid")
    revision = model_selection_revision(current)
    if revision != expected_model_selection_revision:
        raise AccountPreferenceConflict("Model preference changed; refresh before saving")
    selection = patch[MODEL_SELECTION_KEY]
    if not isinstance(selection, dict) or set(selection) != {"provider", "model"}:
        raise ValueError("Provider and model must be selected or cleared together")
    if selection != {"provider": None, "model": None} and parse_account_model_selection(patch) is None:
        raise ValueError("Provider and model must be selected or cleared together")
    merged[MODEL_SELECTION_KEY] = dict(selection)
    merged[MODEL_SELECTION_REVISION_KEY] = revision + 1
    return merged
