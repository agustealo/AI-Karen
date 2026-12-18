"""Authenticated catalog metadata and desired role preferences; never execution."""
from __future__ import annotations

import logging
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user_with_session_witness
from ai_karen_engine.core.ai_runtime.capability_registry import get_capability_registry
from ai_karen_engine.core.expression.catalog import Scope, ScopedExpression, assess_capability_registration
from ai_karen_engine.core.expression.contracts import (
    MAX_EXPRESSION_VERSION, ExpressionPreference, ExpressionPreferenceMode,
)
from ai_karen_engine.core.expression.catalog_service import ExpressionCatalogService, ExpressionNotFound
from ai_karen_engine.core.expression.preference_bindings import (
    BindingState, ExpressionPreferenceConflict, PreferenceBinding, PreferenceProjection, PreferenceScope,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.persistence.repositories.expression_definition_repository import (
    ExpressionDefinitionConflict, ExpressionDefinitionLimit,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/expression/definitions", tags=["expression-definitions"])
_HEADERS = {"Cache-Control": "private, no-store"}


class DefinitionWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=0, lt=MAX_EXPRESSION_VERSION)
    name: str = Field(min_length=1, max_length=100)
    purpose: str = Field(min_length=1, max_length=1000)
    required_capabilities: list[str] = Field(default_factory=list, max_length=32)
    optional_capabilities: list[str] = Field(default_factory=list, max_length=32)
    enabled: bool = False


class RegistrationReceipt(BaseModel):
    state: Literal["definition_disabled", "required_missing", "optional_missing", "registered"]
    missing_required: list[str]
    missing_optional: list[str]


class DefinitionReceipt(BaseModel):
    scope: Literal["system", "workspace", "personal"]
    expression_id: str
    version: int
    name: str
    purpose: str
    required_capabilities: list[str]
    optional_capabilities: list[str]
    enabled: bool
    capability_registration: RegistrationReceipt
    runtime_authorized: Literal[False] = False


class DefinitionCatalog(BaseModel):
    schema_version: Literal[1] = 1
    definitions: list[DefinitionReceipt]


def _receipt(record: ScopedExpression) -> DefinitionReceipt:
    definition = record.definition
    assessment = assess_capability_registration(record, get_capability_registry())
    return DefinitionReceipt(
        scope=record.scope, expression_id=definition.expression_id,
        version=definition.version, name=definition.name, purpose=definition.purpose,
        required_capabilities=list(definition.required_capabilities),
        optional_capabilities=list(definition.optional_capabilities), enabled=record.enabled,
        capability_registration=RegistrationReceipt(
            state=assessment.state, missing_required=list(assessment.missing_required),
            missing_optional=list(assessment.missing_optional),
        ),
    )


def _context(user: UserData) -> ChatExecutionContext:
    return ChatExecutionContext(
        user_id=user.user_id, tenant_id=user.tenant_id, request_id=str(uuid4()),
        authenticated_user=user,
    )


def _error(exc: Exception, context: ChatExecutionContext) -> HTTPException:
    if isinstance(exc, PermissionError):
        status, detail = 403, "Expression access denied"
    elif isinstance(exc, ExpressionNotFound):
        status, detail = 404, "Expression not found"
    elif isinstance(exc, (ExpressionDefinitionConflict, ExpressionPreferenceConflict)):
        status, detail = 409, "Expression changed; reload before saving"
    elif isinstance(exc, ExpressionDefinitionLimit):
        status, detail = 409, "Expression scope limit reached"
    elif isinstance(exc, ValueError):
        status, detail = 422, "Invalid Expression definition, preference or capability reference"
    else:
        status, detail = 503, "Expression catalog temporarily unavailable"
        logger.warning("expression.catalog.unavailable", extra={
            "correlation_id": context.correlation_id, "error_type": type(exc).__name__,
        })
    return HTTPException(status_code=status, detail=detail, headers=_HEADERS)


@router.get("", response_model=DefinitionCatalog)
async def list_expression_definitions(
    response: Response,
    user: UserData = Depends(get_current_user_with_session_witness),
) -> DefinitionCatalog:
    response.headers.update(_HEADERS)
    context = _context(user)
    try:
        records = await ExpressionCatalogService().list_visible(context=context)
    except Exception as exc:
        raise _error(exc, context) from None
    return DefinitionCatalog(definitions=[_receipt(record) for record in records])


@router.put("/{scope}/{expression_id}", response_model=DefinitionReceipt)
async def put_expression_definition(
    scope: Literal["personal", "workspace"], body: DefinitionWrite, response: Response,
    expression_id: str = Path(pattern=r"^[a-z][a-z0-9_-]{0,95}$"),
    user: UserData = Depends(get_current_user_with_session_witness),
) -> DefinitionReceipt:
    response.headers.update(_HEADERS)
    context = _context(user)
    try:
        record = await ExpressionCatalogService().put(
            context=context, scope=scope, expression_id=expression_id,
            expected_version=body.expected_version, name=body.name, purpose=body.purpose,
            required_capabilities=tuple(body.required_capabilities),
            optional_capabilities=tuple(body.optional_capabilities), enabled=body.enabled,
        )
    except Exception as exc:
        raise _error(exc, context) from None
    return _receipt(record)


class PreferenceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_definition_version: int = Field(ge=1, le=MAX_EXPRESSION_VERSION)
    expected_revision: int = Field(ge=0, lt=MAX_EXPRESSION_VERSION)
    mode: ExpressionPreferenceMode
    provider: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=250)


class PreferenceChoice(BaseModel):
    mode: ExpressionPreferenceMode
    provider: str | None
    model: str | None


class BindingReceipt(BaseModel):
    revision: int
    definition_version: int | None
    state: BindingState
    choice: PreferenceChoice


class PreferenceReceipt(BaseModel):
    definition_scope: Scope
    expression_id: str
    definition_version: int
    personal: BindingReceipt
    workspace: BindingReceipt
    desired: PreferenceChoice
    source: Literal["personal", "workspace", "default", "definition_disabled", "stale_binding"]
    can_manage_personal: bool
    can_manage_workspace: bool
    # This is configured intent, not effective model or authorization.
    runtime_authorized: Literal[False] = False


def _choice(preference: ExpressionPreference) -> PreferenceChoice:
    return PreferenceChoice(mode=preference.mode, provider=preference.provider, model=preference.model)


def _binding_receipt(binding: PreferenceBinding) -> BindingReceipt:
    return BindingReceipt(revision=binding.revision, definition_version=binding.definition_version,
                          state=binding.state, choice=_choice(binding.preference))


def _preference_receipt(projection: PreferenceProjection) -> PreferenceReceipt:
    return PreferenceReceipt(
        definition_scope=projection.definition_scope, expression_id=projection.expression_id,
        definition_version=projection.definition_version, personal=_binding_receipt(projection.personal),
        workspace=_binding_receipt(projection.workspace), desired=_choice(projection.desired),
        source=projection.source, can_manage_personal=projection.can_manage_personal,
        can_manage_workspace=projection.can_manage_workspace,
    )


@router.get("/{definition_scope}/{expression_id}/preferences", response_model=PreferenceReceipt)
async def get_expression_preferences(
    definition_scope: Scope, response: Response,
    expression_id: str = Path(pattern=r"^[a-z][a-z0-9_-]{0,95}$"),
    user: UserData = Depends(get_current_user_with_session_witness),
) -> PreferenceReceipt:
    response.headers.update(_HEADERS)
    context = _context(user)
    try:
        result = await ExpressionCatalogService().get_preferences(
            context=context, definition_scope=definition_scope, expression_id=expression_id,
        )
    except Exception as exc:
        raise _error(exc, context) from None
    return _preference_receipt(result)


@router.put("/{definition_scope}/{expression_id}/preferences/{preference_scope}",
            response_model=PreferenceReceipt)
async def put_expression_preference(
    definition_scope: Scope, preference_scope: PreferenceScope, body: PreferenceWrite, response: Response,
    expression_id: str = Path(pattern=r"^[a-z][a-z0-9_-]{0,95}$"),
    user: UserData = Depends(get_current_user_with_session_witness),
) -> PreferenceReceipt:
    response.headers.update(_HEADERS)
    context = _context(user)
    try:
        result = await ExpressionCatalogService().put_preference(
            context=context, definition_scope=definition_scope, expression_id=expression_id,
            preference_scope=preference_scope, expected_definition_version=body.expected_definition_version,
            expected_revision=body.expected_revision,
            preference=ExpressionPreference(body.mode, body.provider, body.model),
        )
    except Exception as exc:
        raise _error(exc, context) from None
    return _preference_receipt(result)
