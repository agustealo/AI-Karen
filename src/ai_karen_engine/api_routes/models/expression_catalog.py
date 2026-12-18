"""Authenticated catalog metadata; no execution or provider provisioning."""
from __future__ import annotations

import logging
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user_with_session_witness
from ai_karen_engine.core.expression.catalog import ScopedExpression
from ai_karen_engine.core.expression.contracts import MAX_EXPRESSION_VERSION
from ai_karen_engine.core.expression.catalog_service import ExpressionCatalogService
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


class DefinitionReceipt(BaseModel):
    scope: Literal["system", "workspace", "personal"]
    expression_id: str
    version: int
    name: str
    purpose: str
    required_capabilities: list[str]
    optional_capabilities: list[str]
    enabled: bool
    runtime_authorized: Literal[False] = False


class DefinitionCatalog(BaseModel):
    schema_version: Literal[1] = 1
    definitions: list[DefinitionReceipt]


def _receipt(record: ScopedExpression) -> DefinitionReceipt:
    definition = record.definition
    return DefinitionReceipt(
        scope=record.scope, expression_id=definition.expression_id,
        version=definition.version, name=definition.name, purpose=definition.purpose,
        required_capabilities=list(definition.required_capabilities),
        optional_capabilities=list(definition.optional_capabilities), enabled=record.enabled,
    )


def _context(user: UserData) -> ChatExecutionContext:
    return ChatExecutionContext(
        user_id=user.user_id, tenant_id=user.tenant_id, request_id=str(uuid4()),
        authenticated_user=user,
    )


def _error(exc: Exception, context: ChatExecutionContext) -> HTTPException:
    if isinstance(exc, PermissionError):
        status, detail = 403, "Expression access denied"
    elif isinstance(exc, ExpressionDefinitionConflict):
        status, detail = 409, "Expression changed; reload before saving"
    elif isinstance(exc, ExpressionDefinitionLimit):
        status, detail = 409, "Expression scope limit reached"
    elif isinstance(exc, ValueError):
        status, detail = 422, "Invalid Expression definition or capability reference"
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
