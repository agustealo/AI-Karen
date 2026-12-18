"""Pure workspace Conversation preference contract for the tenant settings owner."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ai_karen_engine.core.expression.preference_bindings import EXPRESSION_MODEL_PREFERENCES_KEY
from ai_karen_engine.services.account_model_preferences import (
    MAX_MODEL_SELECTION_REVISION,
    parse_model_selection_pair,
)

WORKSPACE_MODEL_SETTINGS_KEY = "workspace_model_settings"
WORKSPACE_REVISION_KEY = "revision"
_RESPONSE_MODES = {"streaming_first", "auto", "non_streaming"}
_ALLOWED_FIELDS = {"provider", "model", "chat_response_mode"}
_SECRET_TOKENS = ("api_key", "secret", "token", "password", "credential", "authorization")


class WorkspacePreferenceConflict(ValueError):
    """The caller's observed workspace revision is stale."""


class WorkspacePreferenceStateError(ValueError):
    """Invalid persisted state, not an invitation to overwrite it."""


def _workspace_block(settings: object) -> dict[str, Any]:
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise WorkspacePreferenceStateError("Tenant settings are invalid")
    block = settings.get(WORKSPACE_MODEL_SETTINGS_KEY, {})
    if not isinstance(block, dict):
        raise WorkspacePreferenceStateError("Workspace model settings are invalid")
    return block


def workspace_revision(block: dict[str, Any]) -> int:
    revision = block.get(WORKSPACE_REVISION_KEY, 0)
    if type(revision) is not int or not 0 <= revision <= MAX_MODEL_SELECTION_REVISION:
        raise WorkspacePreferenceStateError("Workspace model preference revision is invalid")
    return revision


def sanitize_workspace_model_updates(updates: dict[str, Any]) -> dict[str, Any]:
    """Only a complete provider/model pair (or explicit clear) and response mode."""
    if not isinstance(updates, dict) or not updates or set(updates) - _ALLOWED_FIELDS:
        raise ValueError("Unsupported workspace model setting field")
    if ("provider" in updates) != ("model" in updates):
        raise ValueError("Provider and model must be selected or cleared together")
    if "provider" in updates:
        selection = {"provider": updates["provider"], "model": updates["model"]}
        if selection != {"provider": None, "model": None}:
            pair = parse_model_selection_pair(selection)
            if pair is None or any(token in pair[0].casefold() for token in _SECRET_TOKENS):
                raise ValueError("Invalid workspace provider/model pair")
    if "chat_response_mode" in updates and (
        not isinstance(updates["chat_response_mode"], str)
        or updates["chat_response_mode"] not in _RESPONSE_MODES
    ):
        raise ValueError("Invalid workspace response mode")
    return dict(updates)


def workspace_model_preference(block: dict[str, Any]) -> dict[str, Any]:
    """Project desired state only, never a runtime authorization or health verdict."""
    revision = workspace_revision(block)
    pair = parse_model_selection_pair(block)
    mapping = block.get("provider_models")
    valid = (
        pair is not None and isinstance(mapping, dict)
        and mapping.get(pair[0]) == pair[1]
    )
    inherited = (
        "provider" not in block and "model" not in block
    ) or (block.get("provider") is None and block.get("model") is None
          and "provider" in block and "model" in block)
    mode = "custom" if valid else "inherit" if inherited else "invalid"
    if block.get("selection_invalid") is True:
        mode = "invalid"
    return {
        "role": "conversation", "revision": revision, "mode": mode,
        "model_selection": {"provider": pair[0], "model": pair[1]}
        if mode == "custom" else {"provider": None, "model": None},
        "runtime_authorized": False,
    }


def extract_workspace_model_settings(settings: object) -> dict[str, Any]:
    """Give runtime/UI the same complete paired choice; never mix half a pair."""
    block = _workspace_block(settings)
    receipt = workspace_model_preference(block)
    result: dict[str, Any] = {}
    if WORKSPACE_REVISION_KEY in block:
        result[WORKSPACE_REVISION_KEY] = receipt["revision"]
    if receipt["mode"] == "custom":
        result.update(receipt["model_selection"])
        result["last_selected_model"] = receipt["model_selection"]["model"]
    elif receipt["mode"] == "invalid":
        result["selection_invalid"] = True
    mapping = block.get("provider_models")
    if isinstance(mapping, dict):
        result["provider_models"] = {
            key: value for key, value in mapping.items()
            if parse_model_selection_pair({"provider": key, "model": value}) is not None
            and not any(token in key.casefold() for token in _SECRET_TOKENS)
        }
    mode = block.get("chat_response_mode")
    if isinstance(mode, str) and mode in _RESPONSE_MODES:
        result["chat_response_mode"] = mode
    # Do not project a pair with a forbidden provider identifier.
    if "provider" in result and result.get("provider_models", {}).get(result["provider"]) != result["model"]:
        result.pop("provider")
        result.pop("model")
        result.pop("last_selected_model")
        result["selection_invalid"] = True
    return result


def patch_workspace_model_settings(
    settings: object, updates: dict[str, Any], *, expected_revision: int,
) -> dict[str, Any]:
    """Apply a CAS under the existing tenant row lock; preserve other settings."""
    cleaned = sanitize_workspace_model_updates(updates)
    block = deepcopy(_workspace_block(settings))
    revision = workspace_revision(block)
    if type(expected_revision) is not int or not 0 <= expected_revision < MAX_MODEL_SELECTION_REVISION:
        raise ValueError("Expected workspace revision is invalid")
    if revision != expected_revision:
        raise WorkspacePreferenceConflict("Workspace settings changed; refresh before saving")
    if "provider" in cleaned:
        selection = {"provider": cleaned["provider"], "model": cleaned["model"]}
        if selection["provider"] is None:
            for key in ("provider", "model", "last_selected_model"):
                block.pop(key, None)
        else:
            provider, model = selection["provider"], selection["model"]
            mapping = block.get("provider_models")
            mapping = dict(mapping) if isinstance(mapping, dict) else {}
            mapping[provider] = model
            block.update(provider=provider, model=model, last_selected_model=model, provider_models=mapping)
        block.pop("selection_invalid", None)
    if "chat_response_mode" in cleaned:
        block["chat_response_mode"] = cleaned["chat_response_mode"]
    block[WORKSPACE_REVISION_KEY] = revision + 1
    updated = deepcopy(settings or {})
    updated[WORKSPACE_MODEL_SETTINGS_KEY] = block
    return updated


def preserve_workspace_model_settings(current: object, replacement: object) -> dict[str, Any]:
    """Guard platform tenant metadata replacement against reserved-block edits."""
    if (not isinstance(replacement, dict)
            or {WORKSPACE_MODEL_SETTINGS_KEY, EXPRESSION_MODEL_PREFERENCES_KEY} & replacement.keys()):
        raise ValueError("Use the workspace model settings endpoint for model preferences")
    _workspace_block(current)
    result = deepcopy(replacement)
    if isinstance(current, dict):
        for key in (WORKSPACE_MODEL_SETTINGS_KEY, EXPRESSION_MODEL_PREFERENCES_KEY):
            if key in current:
                result[key] = deepcopy(current[key])
    return result
