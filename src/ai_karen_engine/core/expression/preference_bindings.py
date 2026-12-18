"""Version-bound specialized preferences; no provider selection or execution authority."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from .catalog import Scope, ScopedExpression, discover_expressions
from .contracts import (
    MAX_EXPRESSION_VERSION, ExpressionPreference, resolve_expression_preference,
)

EXPRESSION_MODEL_PREFERENCES_KEY = "expression_model_preferences"
MAX_BINDINGS_PER_OWNER = 256
PreferenceScope = Literal["workspace", "personal"]
BindingState = Literal["absent", "current", "stale", "not_applicable"]


class ExpressionPreferenceConflict(ValueError):
    """The observed definition or preference revision changed."""


class ExpressionPreferenceStateError(RuntimeError):
    """Persisted role preferences cannot be safely read or overwritten."""


def _key(record: ScopedExpression) -> str:
    return f"{record.scope}:{record.definition.expression_id}"


def _check_target(
    record: ScopedExpression, tenant_id: UUID, actor_id: UUID,
    preference_scope: PreferenceScope,
) -> None:
    if not discover_expressions((record,), tenant_id=tenant_id, user_id=actor_id):
        raise PermissionError("Expression is not visible")
    if record.definition.expression_id == "conversation":
        raise ValueError("Conversation uses the existing model-selection preference")
    if preference_scope not in ("personal", "workspace"):
        raise ValueError("Invalid preference scope")
    if preference_scope == "workspace" and record.scope == "personal":
        raise ValueError("Workspace preferences cannot target personal definitions")


def _block(container: object) -> dict:
    if container is None:
        return {}
    if not isinstance(container, dict):
        raise ExpressionPreferenceStateError("Invalid preference owner settings")
    value = container.get(EXPRESSION_MODEL_PREFERENCES_KEY, {})
    if not isinstance(value, dict) or len(value) > MAX_BINDINGS_PER_OWNER:
        raise ExpressionPreferenceStateError("Invalid Expression preference block")
    return value


@dataclass(frozen=True, slots=True)
class PreferenceBinding:
    revision: int
    definition_version: int | None
    preference: ExpressionPreference
    state: BindingState


def read_binding(
    container: object, record: ScopedExpression, *, tenant_id: UUID,
    actor_id: UUID, preference_scope: PreferenceScope,
) -> PreferenceBinding:
    if preference_scope == "workspace" and record.scope == "personal":
        # Do not even inspect another owner's settings for a personal target.
        _check_target(record, tenant_id, actor_id, "personal")
        return PreferenceBinding(0, None, ExpressionPreference(), "not_applicable")
    _check_target(record, tenant_id, actor_id, preference_scope)
    block = _block(container)
    key = _key(record)
    if key not in block:
        return PreferenceBinding(0, None, ExpressionPreference(), "absent")
    value = block[key]
    try:
        if not isinstance(value, dict) or set(value) != {
            "tenant_id", "user_id", "revision", "definition_version",
            "mode", "provider", "model",
        }:
            raise ValueError("Invalid binding shape")
        owner = str(actor_id) if preference_scope == "personal" else None
        if value["tenant_id"] != str(tenant_id) or value["user_id"] != owner:
            raise ValueError("Invalid binding ownership")
        revision, version = value["revision"], value["definition_version"]
        if (type(revision) is not int or not 1 <= revision <= MAX_EXPRESSION_VERSION
                or type(version) is not int or not 1 <= version <= MAX_EXPRESSION_VERSION):
            raise ValueError("Invalid binding revision")
        preference = ExpressionPreference(value["mode"], value["provider"], value["model"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ExpressionPreferenceStateError("Invalid durable Expression preference") from exc
    state = "current" if version == record.definition.version else "stale"
    return PreferenceBinding(revision, version, preference, state)


def patch_binding(
    container: object, record: ScopedExpression, *, tenant_id: UUID,
    actor_id: UUID, preference_scope: PreferenceScope,
    expected_revision: int, expected_definition_version: int,
    preference: ExpressionPreference,
) -> tuple[dict, PreferenceBinding]:
    """Patch only the reserved role block of the freshly locked owner row."""
    _check_target(record, tenant_id, actor_id, preference_scope)
    if (type(expected_revision) is not int or not 0 <= expected_revision < MAX_EXPRESSION_VERSION
            or type(expected_definition_version) is not int
            or not 1 <= expected_definition_version <= MAX_EXPRESSION_VERSION
            or not isinstance(preference, ExpressionPreference)):
        raise ValueError("Invalid Expression preference mutation")
    if expected_definition_version != record.definition.version:
        raise ExpressionPreferenceConflict("Expression definition changed")
    if not record.enabled and preference.mode in ("automatic", "custom"):
        raise ValueError("Disabled Expression cannot receive an active preference")
    current = read_binding(container, record, tenant_id=tenant_id,
                           actor_id=actor_id, preference_scope=preference_scope)
    if current.revision != expected_revision:
        raise ExpressionPreferenceConflict("Expression preference changed")
    block = dict(_block(container))
    key = _key(record)
    if key not in block and len(block) >= MAX_BINDINGS_PER_OWNER:
        raise ExpressionPreferenceConflict("Expression preference scope limit reached")
    block[key] = {
        "tenant_id": str(tenant_id),
        "user_id": str(actor_id) if preference_scope == "personal" else None,
        "revision": expected_revision + 1,
        "definition_version": record.definition.version,
        "mode": preference.mode, "provider": preference.provider, "model": preference.model,
    }
    updated = dict(container or {})
    updated[EXPRESSION_MODEL_PREFERENCES_KEY] = block
    return updated, read_binding(updated, record, tenant_id=tenant_id,
                                 actor_id=actor_id, preference_scope=preference_scope)


@dataclass(frozen=True, slots=True)
class PreferenceProjection:
    definition_scope: Scope
    expression_id: str
    definition_version: int
    personal: PreferenceBinding
    workspace: PreferenceBinding
    desired: ExpressionPreference
    source: Literal["personal", "workspace", "default", "definition_disabled", "stale_binding"]
    # Defaults deliberately deny editing; only the authenticated catalog
    # service may project the current management permissions.
    can_manage_personal: bool = False
    can_manage_workspace: bool = False


def project_preferences(
    record: ScopedExpression, *, personal_container: object, workspace_container: object,
    tenant_id: UUID, actor_id: UUID,
) -> PreferenceProjection:
    personal = read_binding(personal_container, record, tenant_id=tenant_id,
                            actor_id=actor_id, preference_scope="personal")
    workspace = read_binding(workspace_container, record, tenant_id=tenant_id,
                             actor_id=actor_id, preference_scope="workspace")
    if not record.enabled:
        desired, source = ExpressionPreference("disabled"), "definition_disabled"
    elif "stale" in (personal.state, workspace.state):
        # Rebinding is explicit; stale workspace ceilings never disappear.
        desired, source = ExpressionPreference("disabled"), "stale_binding"
    else:
        p = personal.preference if personal.state == "current" else None
        w = workspace.preference if workspace.state == "current" else None
        desired = resolve_expression_preference(p, w)
        source = "personal" if desired is p else "workspace" if desired is w else "default"
    return PreferenceProjection(record.scope, record.definition.expression_id,
                                record.definition.version, personal, workspace, desired, source)
