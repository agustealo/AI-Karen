"""
FastAPI routes for conversation management.

The route layer is intentionally thin: it validates authenticated scope,
delegates durable conversation state to ConversationRuntimeGateway, translates
service failures to API errors, and never fabricates conversation state.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.responses import JSONResponse
from typing import Any, Dict, List, Optional

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.presentation_contract import redact_revocable_code_metadata
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
    ConversationSnapshot,
    get_conversation_runtime_gateway,
)
from ai_karen_engine.core.services.dependencies import (
    bypass_user_context_func,
    get_current_tenant_id,
)
from ai_karen_engine.database.conversation_manager import MessageRole
from ai_karen_engine.services.error_response_schemas import (
    WebAPIErrorCode,
    create_generic_error_response,
    create_service_error_response,
    get_http_status_for_error_code,
)
from ai_karen_engine.services.memory.conversation_service import (
    ConversationPriority,
    UISource,
)
from ai_karen_engine.utils.dependency_checks import import_fastapi, import_pydantic

APIRouter, Depends, HTTPException, Query = import_fastapi(
    "APIRouter", "Depends", "HTTPException", "Query"
)
BaseModel, Field = import_pydantic("BaseModel", "Field")

logger = get_logger(__name__)
router = APIRouter(tags=["conversations"])


def _require_user_id(user_ctx: Dict[str, Any]) -> str:
    """Extract an authenticated user id and fail closed when it is absent."""
    user_id = user_ctx.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="Missing authenticated user id")
    return user_id.strip()


def _has_admin_role(user_ctx: Dict[str, Any]) -> bool:
    roles = user_ctx.get("roles") or []
    return any(str(role).strip().lower() == "admin" for role in roles)


def _require_admin_role(user_ctx: Dict[str, Any]) -> None:
    if not _has_admin_role(user_ctx):
        raise HTTPException(status_code=403, detail="Administrator role required")


def _raise_not_found(*, message: str, user_message: str, details: Dict[str, Any]) -> None:
    error_response = create_generic_error_response(
        error_code=WebAPIErrorCode.NOT_FOUND,
        message=message,
        user_message=user_message,
        details=details,
    )
    raise HTTPException(
        status_code=get_http_status_for_error_code(WebAPIErrorCode.NOT_FOUND),
        detail=error_response.model_dump(mode="json"),
    )


def _raise_service_error(*, error: Exception, user_message: str) -> None:
    error_response = create_service_error_response(
        service_name="conversation",
        error=error,
        error_code=WebAPIErrorCode.INTERNAL_SERVER_ERROR,
        user_message=user_message,
    )
    raise HTTPException(
        status_code=get_http_status_for_error_code(WebAPIErrorCode.INTERNAL_SERVER_ERROR),
        detail=error_response.model_dump(mode="json"),
    )


class CreateConversationRequest(BaseModel):
    """Request model for creating a conversation."""

    session_id: str = Field(..., description="Session ID")
    ui_source: UISource = Field(..., description="Source UI (web, desktop, api, ag_ui)")
    title: Optional[str] = Field(None, description="Conversation title")
    initial_message: Optional[str] = Field(None, description="Initial user message")
    user_settings: Optional[Dict[str, Any]] = Field(None, description="User settings")
    ui_context: Optional[Dict[str, Any]] = Field(None, description="UI context data")
    tags: Optional[List[str]] = Field(None, description="Initial tags")
    priority: ConversationPriority = Field(
        ConversationPriority.NORMAL, description="Conversation priority"
    )


class AddMessageRequest(BaseModel):
    """Request model for adding a message."""

    role: MessageRole = Field(..., description="Message role")
    content: str = Field(..., description="Message content")
    ui_source: UISource = Field(..., description="Source UI (web, desktop, api, ag_ui)")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Message metadata")
    ai_confidence: Optional[float] = Field(
        None, ge=0.0, le=1.0, description="AI confidence score"
    )
    processing_time_ms: Optional[int] = Field(
        None, description="Processing time in milliseconds"
    )
    tokens_used: Optional[int] = Field(None, description="Tokens used")
    model_used: Optional[str] = Field(None, description="Model used for generation")


class UpdateConversationRequest(BaseModel):
    """Request model for mutating conversation metadata owned by this user."""

    title: Optional[str] = Field(None, description="New title")
    is_active: Optional[bool] = Field(None, description="Active status")


class UpdateComposerDraftRequest(BaseModel):
    text: str = Field(..., max_length=65536)
    expected_revision: int = Field(..., strict=True, ge=0, le=9223372036854775805)
    attachment_references: Optional[List[Dict[str, Any]]] = Field(default=None, max_length=12)


class ComposerDraftResponse(BaseModel):
    text: str
    revision: int


class AttachmentComposerDraftResponse(ComposerDraftResponse):
    attachment_references: List[Dict[str, str]]


class UpdateUIContextRequest(BaseModel):
    ui_context: Dict[str, Any] = Field(..., description="UI context data")


class AddTagsRequest(BaseModel):
    tags: List[str] = Field(..., description="Tags to add")


class MessageResponse(BaseModel):
    id: str
    role: str
    content: str
    timestamp: str
    metadata: Dict[str, Any]
    structured_content: Optional[Dict[str, Any]] = None
    function_call: Optional[Dict[str, Any]]
    function_response: Optional[Dict[str, Any]]
    ui_source: Optional[str]
    ai_confidence: Optional[float]
    processing_time_ms: Optional[int]
    tokens_used: Optional[int]
    model_used: Optional[str]
    user_feedback: Optional[str]
    edited: bool
    edit_history: List[Dict[str, Any]]


class ConversationResponse(BaseModel):
    id: str
    user_id: str
    title: Optional[str]
    messages: List[MessageResponse]
    metadata: Dict[str, Any]
    is_active: bool
    created_at: str
    updated_at: str
    message_count: int
    last_message_at: Optional[str]
    session_id: Optional[str]
    ui_context: Dict[str, Any]
    ai_insights: Dict[str, Any]
    user_settings: Dict[str, Any]
    summary: Optional[str]
    tags: List[str]
    last_ai_response_id: Optional[str]
    status: str
    priority: str
    context_memories: List[Dict[str, Any]]
    proactive_suggestions: List[str]


class CreateConversationResponse(BaseModel):
    conversation: ConversationResponse
    success: bool
    message: str


class AddMessageResponse(BaseModel):
    message: MessageResponse
    success: bool


class ConversationTextSearchRequest(BaseModel):
    """Search text stays in the request body, not access-log query strings."""
    model_config = {"extra": "forbid"}
    text: str = Field(..., strict=True, min_length=1, max_length=160)
    limit: int = Field(default=20, strict=True, ge=1, le=50)
    before_updated_at: Optional[datetime] = None
    before_conversation_id: Optional[str] = Field(default=None, max_length=36)


class ConversationTextSearchResult(BaseModel):
    conversation_id: str
    title: str
    updated_at: datetime
    match_kind: str
    excerpt: str
    message_id: Optional[str]


class ConversationTextSearchResponse(BaseModel):
    hits: List[ConversationTextSearchResult]
    has_more: bool


class ConversationHybridSearchRequest(BaseModel):
    """Hybrid search parameters remain in the request body, never URL query logs."""
    model_config = {"extra": "forbid"}
    text: str = Field(..., strict=True, min_length=1, max_length=160)
    limit: int = Field(default=20, strict=True, ge=1, le=50)
    updated_after: Optional[datetime] = None
    updated_before: Optional[datetime] = None
    include_archived: bool = Field(default=False, strict=True)
    include_semantic: bool = Field(default=True, strict=True)
    sort: str = Field(default="relevance", pattern="^(relevance|recent)$")
    before_score: Optional[float] = None
    before_updated_at: Optional[datetime] = None
    before_conversation_id: Optional[str] = Field(default=None, max_length=36)


class ConversationHybridSearchResult(BaseModel):
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool
    match_kind: str
    match_signals: List[str]
    relevance_score: float
    excerpt: str
    message_id: Optional[str]


class ConversationHybridSearchResponse(BaseModel):
    hits: List[ConversationHybridSearchResult]
    has_more: bool
    retrieval_mode: str
    semantic_status: str


class ConversationListResponse(BaseModel):
    conversations: List[ConversationResponse]
    total_count: int
    has_more: bool


class RecallEvidenceItem(BaseModel):
    text: str
    actor: str
    executed: Optional[bool] = None
    source_message_id: str


class RecallOutcomeItem(BaseModel):
    kind: str
    summary: str
    verified: bool
    source_message_id: str
    task_id: Optional[str] = None
    cron_id: Optional[str] = None
    timezone_id: Optional[str] = None
    agent: Optional[str] = None
    source_count: Optional[int] = None


class RecallOutstandingItem(BaseModel):
    kind: str
    summary: str
    slot: Optional[str] = None
    missing_fields: List[str] = []
    source_message_id: Optional[str] = None


class RecallBlockerItem(BaseModel):
    kind: str
    reason: str
    summary: str
    source_message_id: str


class RecallDraftState(BaseModel):
    present: bool
    char_count: int
    attachment_count: int


class RecallSummaryRevision(BaseModel):
    message_count: int
    last_message_id: Optional[str] = None
    transcript_digest: str
    is_current: bool
    stored_at: Optional[str] = None


class ConversationRecallResponse(BaseModel):
    schema_version: str
    conversation_id: str
    title: str
    status: str
    read_only: bool
    execution_notice: str
    preview: Optional[str] = None
    last_verified_objective: Optional[RecallEvidenceItem] = None
    subjects: List[str]
    user_decisions: List[RecallEvidenceItem]
    verified_outcomes: List[RecallOutcomeItem]
    assistant_recommendations: List[RecallEvidenceItem]
    outstanding_work: List[RecallOutstandingItem]
    blockers: List[RecallBlockerItem]
    unsent_draft: RecallDraftState
    source_message_ids: List[str]
    summary_revision: RecallSummaryRevision
    related_conversations: List["RelatedConversationResponse"] = []


class CreateCollectionRequest(BaseModel):
    model_config = {"extra": "forbid"}
    name: str = Field(..., strict=True, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=240)
    conversation_ids: List[str] = Field(default_factory=list, max_length=100)


class RenameCollectionRequest(BaseModel):
    model_config = {"extra": "forbid"}
    name: str = Field(..., strict=True, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=240)


class ConversationCollectionResponse(BaseModel):
    collection_id: str
    name: str
    description: Optional[str] = None
    conversation_ids: List[str]
    conversation_count: int
    created_at: datetime
    updated_at: datetime


class ConversationCollectionListResponse(BaseModel):
    collections: List[ConversationCollectionResponse]


class SuggestedGroupMemberResponse(BaseModel):
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool


class SuggestedConversationGroupResponse(BaseModel):
    suggestion_key: str
    suggested_name: str
    group_kind: str
    authority: str
    persisted: bool
    reasons: List[str]
    shared_terms: List[str]
    members: List[SuggestedGroupMemberResponse]


class SuggestedGroupsResponse(BaseModel):
    groups: List[SuggestedConversationGroupResponse]


class RelatedConversationResponse(BaseModel):
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool
    authority: str
    persisted: bool
    relationship_kind: str
    score: float
    reasons: List[str]
    shared_terms: List[str]
    collection_names: List[str] = []


class RelatedConversationsResponse(BaseModel):
    conversation_id: str
    related: List[RelatedConversationResponse]



def _canonical_message_to_response(message: Any) -> MessageResponse:
    metadata = redact_revocable_code_metadata(dict(getattr(message, "metadata", {}) or {}))
    # Private attestation is not a legacy transcript DTO or a file access grant.
    metadata.pop("verified_attachment_receipt_v1", None)
    metadata.pop("verified_citation_receipt_v1", None)
    return MessageResponse(
        id=str(message.id),
        role=str(message.role),
        content=str(message.content),
        timestamp=message.created_at.isoformat(),
        metadata=metadata,
        structured_content=(metadata.get("structured_content") if isinstance(metadata.get("structured_content"), dict) else None),
        function_call=metadata.get("function_call"),
        function_response=metadata.get("function_response"),
        ui_source=metadata.get("ui_source"),
        ai_confidence=metadata.get("ai_confidence"),
        processing_time_ms=metadata.get("processing_time_ms"),
        tokens_used=metadata.get("tokens_used"),
        model_used=metadata.get("model_used"),
        user_feedback=metadata.get("user_feedback"),
        edited=bool(metadata.get("edited", False)),
        edit_history=list(metadata.get("edit_history", [])),
    )


def _canonical_snapshot_to_response(
    snapshot: ConversationSnapshot,
) -> ConversationResponse:
    conversation = snapshot.conversation
    metadata = redact_revocable_code_metadata(dict(conversation.metadata or {}))
    is_private_persona = metadata.get("persona_scope_id") is not None
    if is_private_persona:
        metadata.pop("recall_summary_v1", None)
    messages = [_canonical_message_to_response(message) for message in snapshot.messages]
    last_message_at = (
        snapshot.messages[-1].created_at.isoformat() if snapshot.messages else None
    )
    return ConversationResponse(
        id=str(conversation.id),
        user_id=str(conversation.user_id),
        title=conversation.title,
        messages=messages,
        metadata=metadata,
        is_active=bool(conversation.is_active),
        created_at=conversation.created_at.isoformat(),
        updated_at=conversation.updated_at.isoformat(),
        message_count=len(messages),
        last_message_at=last_message_at,
        session_id=conversation.session_id,
        ui_context=dict(metadata.get("ui_context", {}) or {}),
        ai_insights=dict(metadata.get("ai_insights", {}) or {}),
        user_settings=dict(metadata.get("user_settings", {}) or {}),
        summary=None if is_private_persona else conversation.summary,
        tags=list(conversation.tags or []),
        last_ai_response_id=metadata.get("last_ai_response_id"),
        status="active" if conversation.is_active else "inactive",
        priority=str(metadata.get("priority", "normal")),
        context_memories=[],
        proactive_suggestions=[],
    )


def _conversation_api_context(
    *,
    tenant_id: str,
    user_id: str,
    session_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
) -> ChatExecutionContext:
    request_id = str(uuid.uuid4())
    return ChatExecutionContext(
        tenant_id=tenant_id,
        user_id=user_id,
        session_id=session_id,
        conversation_id=conversation_id,
        request_id=request_id,
        correlation_id=request_id,
    )



# Static GET routes must be registered before /{conversation_id}.
@router.post("/search", response_model=ConversationTextSearchResponse)
async def search_conversations(
    request: ConversationTextSearchRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read-only discovery; never authorize inference or replay."""
    user_id = _require_user_id(user_ctx)
    try:
        page = await conversation_gateway.search_owned_text(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            text=request.text, limit=request.limit,
            before_updated_at=request.before_updated_at,
            before_conversation_id=request.before_conversation_id,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid conversation search") from None
    except Exception:
        logger.warning("conversation_search_unavailable")
        raise HTTPException(status_code=503, detail="Conversation search unavailable") from None
    response = ConversationTextSearchResponse(
        hits=[
            ConversationTextSearchResult(
                conversation_id=hit.conversation_id, title=hit.title,
                updated_at=hit.updated_at, match_kind=hit.match_kind,
                excerpt=hit.excerpt, message_id=hit.message_id,
            )
            for hit in page.hits
        ],
        has_more=page.has_more,
    )
    return JSONResponse(
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/search/hybrid", response_model=ConversationHybridSearchResponse)
async def search_conversations_hybrid(
    request: ConversationHybridSearchRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read-only hybrid lexical, full-text, and qualified semantic discovery."""
    user_id = _require_user_id(user_ctx)
    try:
        page = await conversation_gateway.search_owned_hybrid(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            text=request.text,
            limit=request.limit,
            updated_after=request.updated_after,
            updated_before=request.updated_before,
            include_archived=request.include_archived,
            include_semantic=request.include_semantic,
            sort=request.sort,
            before_score=request.before_score,
            before_updated_at=request.before_updated_at,
            before_conversation_id=request.before_conversation_id,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid conversation search") from None
    except Exception:
        logger.warning("conversation_hybrid_search_unavailable")
        raise HTTPException(status_code=503, detail="Conversation search unavailable") from None
    response = ConversationHybridSearchResponse(
        hits=[
            ConversationHybridSearchResult(
                conversation_id=hit.conversation_id,
                title=hit.title,
                updated_at=hit.updated_at,
                is_active=hit.is_active,
                match_kind=hit.match_kind,
                match_signals=list(hit.match_signals),
                relevance_score=hit.relevance_score,
                excerpt=hit.excerpt,
                message_id=hit.message_id,
            )
            for hit in page.hits
        ],
        has_more=page.has_more,
        retrieval_mode=page.retrieval_mode,
        semantic_status=page.semantic_status,
    )
    return JSONResponse(
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


def _collection_to_response(col: Any) -> ConversationCollectionResponse:
    return ConversationCollectionResponse(
        collection_id=str(col.collection_id),
        name=str(col.name),
        description=col.description,
        conversation_ids=list(col.conversation_ids or ()),
        conversation_count=int(col.conversation_count),
        created_at=col.created_at,
        updated_at=col.updated_at,
    )


def _handle_collection_route_error(exc: Exception, *, default_detail: str) -> None:
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail="Invalid collection request") from None
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=404, detail="Conversation or collection unavailable") from None
    if isinstance(exc, RuntimeError):
        code = str(exc)
        if code == "collection_name_conflict":
            raise HTTPException(status_code=409, detail="Collection name already exists") from None
        if code in {"collection_not_found", "conversation_not_found"}:
            raise HTTPException(status_code=404, detail="Conversation or collection unavailable") from None
    logger.warning(
        "conversation_collection_unavailable",
        extra={"error_type": type(exc).__name__},
    )
    raise HTTPException(status_code=503, detail=default_detail) from None


@router.get("/collections", response_model=ConversationCollectionListResponse)
async def list_collections(
    include_archived: bool = Query(True, description="Include archived member IDs inside collections"),
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """List user-owned saved conversation collections."""
    user_id = _require_user_id(user_ctx)
    try:
        cols = await conversation_gateway.list_owned_collections(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            include_archived_members=include_archived,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    payload = ConversationCollectionListResponse(
        collections=[_collection_to_response(col) for col in cols],
    )
    return JSONResponse(
        content=payload.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/collections", response_model=ConversationCollectionResponse)
async def create_collection(
    request: CreateCollectionRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Create one user-owned saved conversation collection."""
    user_id = _require_user_id(user_ctx)
    try:
        col = await conversation_gateway.create_owned_collection(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            name=request.name,
            description=request.description,
            conversation_ids=request.conversation_ids,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    payload = _collection_to_response(col)
    return JSONResponse(
        content=payload.model_dump(mode="json"),
        status_code=201,
        headers={"Cache-Control": "private, no-store"},
    )


@router.patch("/collections/{collection_id}", response_model=ConversationCollectionResponse)
async def rename_collection(
    collection_id: str,
    request: RenameCollectionRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Rename (and optionally update description of) an owned collection."""
    user_id = _require_user_id(user_ctx)
    try:
        col = await conversation_gateway.rename_owned_collection(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            collection_id=collection_id,
            name=request.name,
            description=request.description,
            update_description="description" in request.model_fields_set,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    payload = _collection_to_response(col)
    return JSONResponse(
        content=payload.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.delete("/collections/{collection_id}")
async def delete_collection(
    collection_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Delete one owned collection without deleting its member conversations."""
    user_id = _require_user_id(user_ctx)
    try:
        await conversation_gateway.delete_owned_collection(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            collection_id=collection_id,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    return JSONResponse(
        content={"success": True, "collection_id": collection_id},
        headers={"Cache-Control": "private, no-store"},
    )


@router.put("/collections/{collection_id}/members/{conversation_id}")
async def add_collection_member(
    collection_id: str,
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Add an owned non-private conversation to an owned collection."""
    user_id = _require_user_id(user_ctx)
    try:
        await conversation_gateway.add_conversation_to_collection(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            collection_id=collection_id,
            conversation_id=conversation_id,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    return JSONResponse(
        content={"success": True, "collection_id": collection_id, "conversation_id": conversation_id},
        headers={"Cache-Control": "private, no-store"},
    )


@router.delete("/collections/{collection_id}/members/{conversation_id}")
async def remove_collection_member(
    collection_id: str,
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Remove a conversation from an owned collection without deleting the conversation."""
    user_id = _require_user_id(user_ctx)
    try:
        removed = await conversation_gateway.remove_conversation_from_collection(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            collection_id=collection_id,
            conversation_id=conversation_id,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Collections service unavailable")
    return JSONResponse(
        content={
            "success": True,
            "removed": removed,
            "collection_id": collection_id,
            "conversation_id": conversation_id,
        },
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/organization/suggestions", response_model=SuggestedGroupsResponse)
async def get_suggested_organization_groups(
    include_archived: bool = Query(False, description="Include archived conversations in suggestions"),
    max_groups: int = Query(8, ge=1, le=20, description="Maximum suggested groups to return"),
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read-only, non-authoritative topic/language groupings across eligible conversations."""
    user_id = _require_user_id(user_ctx)
    try:
        groups = await conversation_gateway.list_suggested_groups(
            _conversation_api_context(tenant_id=tenant_id, user_id=user_id),
            include_archived=include_archived,
            max_groups=max_groups,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Organization suggestions unavailable")
    payload = SuggestedGroupsResponse(
        groups=[
            SuggestedConversationGroupResponse(
                suggestion_key=g.suggestion_key,
                suggested_name=g.suggested_name,
                group_kind=g.group_kind,
                authority=g.authority,
                persisted=g.persisted,
                reasons=list(g.reasons),
                shared_terms=list(g.shared_terms),
                members=[
                    SuggestedGroupMemberResponse(
                        conversation_id=m.conversation_id,
                        title=m.title,
                        updated_at=m.updated_at,
                        is_active=m.is_active,
                    )
                    for m in g.members
                ],
            )
            for g in groups
        ]
    )
    return JSONResponse(
        content=payload.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/health")
async def health_check() -> Dict[str, str]:
    return {
        "status": "healthy",
        "service": "conversation",
        "timestamp": datetime.utcnow().isoformat(),
    }


@router.get("/by-session/{session_id}", response_model=ConversationResponse)
async def get_conversation_by_session(
    session_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Retrieve canonical durable conversation state by runtime session identifier."""
    try:
        user_id = _require_user_id(user_ctx)
        snapshot = await conversation_gateway.get_owned_snapshot_by_session(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
            )
        )
        return _canonical_snapshot_to_response(snapshot)
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found",
                user_message="No conversation exists for the requested session.",
                details={"session_id": session_id},
            )
        _raise_service_error(
            error=error,
            user_message="Failed to get conversation. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to get conversation by session",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to get conversation. Please try again.",
        )

@router.get("/ensure-session/{session_id}", response_model=ConversationResponse)
async def ensure_session_conversation_get(
    session_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Compatibility alias for clients still using GET during session ensure."""
    return await ensure_session_conversation(
        session_id=session_id,
        conversation_gateway=conversation_gateway,
        tenant_id=tenant_id,
        user_ctx=user_ctx,
    )


@router.get("")
async def list_conversations(
    active_only: bool = Query(True, description="Only return active conversations"),
    limit: int = Query(50, ge=1, le=100, description="Maximum number of conversations"),
    offset: int = Query(0, ge=0, description="Number of conversations to skip"),
    before_updated_at: Optional[datetime] = Query(
        None, description="Keyset cursor timestamp for deterministic pagination"
    ),
    before_conversation_id: Optional[str] = Query(
        None, max_length=36, description="Keyset cursor conversation ID tiebreaker"
    ),
    collection_id: Optional[str] = Query(
        None, max_length=36, description="Optional saved collection filter"
    ),
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    if (before_updated_at is None) != (before_conversation_id is None):
        raise HTTPException(status_code=400, detail="Incomplete conversation pagination cursor")
    normalized_before_at: Optional[datetime] = None
    normalized_before_id: Optional[str] = None
    if before_updated_at is not None:
        normalized_before_at = (
            before_updated_at.astimezone(timezone.utc).replace(tzinfo=None)
            if before_updated_at.tzinfo is not None
            else before_updated_at
        )
        try:
            normalized_before_id = str(uuid.UUID(str(before_conversation_id)))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(
                status_code=400, detail="Invalid conversation pagination cursor"
            ) from None
    if (
        collection_id is not None
        and not isinstance(collection_id, str)
        and hasattr(collection_id, "default")
    ):
        collection_id = collection_id.default
    normalized_collection_id: Optional[str] = None
    if collection_id is not None:
        try:
            normalized_collection_id = str(uuid.UUID(str(collection_id)))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(
                status_code=400, detail="Invalid collection filter id"
            ) from None
    try:
        user_id = _require_user_id(user_ctx)
        context = _conversation_api_context(
            tenant_id=tenant_id,
            user_id=user_id,
        )
        use_cursor = normalized_before_at is not None
        collection_kwargs = (
            {"collection_id": normalized_collection_id}
            if normalized_collection_id is not None
            else {}
        )
        snapshots = await conversation_gateway.list_owned_snapshots(
            context,
            active_only=active_only,
            limit=(limit + 1) if use_cursor else limit,
            offset=0 if use_cursor else offset,
            before_updated_at=normalized_before_at,
            before_conversation_id=normalized_before_id,
            **collection_kwargs,
        )
        total_count = await conversation_gateway.count_owned_conversations(
            context,
            active_only=active_only,
            **collection_kwargs,
        )
        if use_cursor:
            has_more = len(snapshots) > limit
            snapshots = snapshots[:limit]
            return ConversationListResponse(
                conversations=[
                    _canonical_snapshot_to_response(snapshot) for snapshot in snapshots
                ],
                total_count=total_count,
                has_more=has_more,
            )
        return ConversationListResponse(
            conversations=[
                _canonical_snapshot_to_response(snapshot) for snapshot in snapshots
            ],
            total_count=total_count,
            has_more=offset + len(snapshots) < total_count,
        )
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(
            status_code=400, detail="Invalid conversation pagination cursor"
        ) from None
    except Exception as error:
        logger.exception(
            "Failed to list conversations",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to list conversations. Please try again.",
        )

@router.post("/create", response_model=CreateConversationResponse)
async def create_conversation(
    request: CreateConversationRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Compatibility create surface backed only by canonical conversation storage."""
    try:
        user_id = _require_user_id(user_ctx)
        context = _conversation_api_context(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=request.session_id,
        )
        snapshot = await conversation_gateway.ensure_session_snapshot(
            context,
            title=request.title or "New Conversation",
        )
        context = _conversation_api_context(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=request.session_id,
            conversation_id=str(snapshot.conversation.id),
        )
        await conversation_gateway.update_conversation_metadata(
            context,
            metadata_updates={
                "ui_source": request.ui_source.value,
                "user_settings": request.user_settings or {},
                "ui_context": request.ui_context or {},
                "priority": request.priority.value,
            },
            tags_to_add=request.tags or [],
        )
        if request.initial_message:
            await conversation_gateway.append_message(
                context,
                role=MessageRole.USER.value,
                content=request.initial_message,
                metadata={"ui_source": request.ui_source.value},
            )
        snapshot = await conversation_gateway.get_owned_snapshot(context)
        return CreateConversationResponse(
            conversation=_canonical_snapshot_to_response(snapshot),
            success=True,
            message="Conversation created successfully",
        )
    except HTTPException:
        raise
    except Exception as error:
        logger.exception(
            "Failed to create conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to create conversation. Please try again.",
        )

@router.post("/ensure-session/{session_id}", response_model=ConversationResponse)
async def ensure_session_conversation(
    session_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Return the canonical durable session conversation, creating it when absent."""
    try:
        user_id = _require_user_id(user_ctx)
        snapshot = await conversation_gateway.ensure_session_snapshot(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
            ),
            title="New Conversation",
        )
        return _canonical_snapshot_to_response(snapshot)
    except HTTPException:
        raise
    except Exception as error:
        logger.exception(
            "Failed to ensure session conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to ensure conversation exists. Please try again.",
        )


@router.post("/update-session-activity/{session_id}")
async def update_session_activity(
    session_id: str,
    activity_data: Optional[Dict[str, Any]] = None,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Touch activity only on the authenticated user's canonical session conversation."""
    try:
        user_id = _require_user_id(user_ctx)
        await conversation_gateway.touch_session_conversation(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
            )
        )
        return {"success": True}
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found",
                user_message="No conversation exists for the requested session.",
                details={"session_id": session_id},
            )
        _raise_service_error(
            error=error,
            user_message="Failed to update session activity. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to update session activity",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to update session activity. Please try again.",
        )

@router.get("/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(
    conversation_id: str,
    include_context: bool = Query(True, description="Compatibility flag; transcript is canonical"),
    message_limit: int = Query(
        100, ge=1, le=501,
        description="Maximum canonical messages; 501 permits overflow detection during replay",
    ),
    message_offset: int = Query(
        0, ge=0, le=100000, description="Canonical conversation message page offset",
    ),
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    try:
        user_id = _require_user_id(user_ctx)
        snapshot = await conversation_gateway.get_owned_snapshot(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            ),
            message_limit=message_limit,
            message_offset=message_offset,
        )
        return _canonical_snapshot_to_response(snapshot)
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found",
                user_message="The requested conversation could not be found.",
                details={"conversation_id": conversation_id},
            )
        _raise_service_error(
            error=error,
            user_message="Failed to get conversation. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to get conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to get conversation. Please try again.",
        )


def _public_recall_response(brief: Dict[str, Any]) -> ConversationRecallResponse:
    sanitized = {k: v for k, v in brief.items() if k != "envelope"}
    return ConversationRecallResponse(**sanitized)


@router.get("/{conversation_id}/recall", response_model=ConversationRecallResponse)
async def get_conversation_recall(
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read-only work resumption brief for an authorized non-private conversation."""
    user_id = _require_user_id(user_ctx)
    try:
        normalized_id = str(uuid.UUID(str(conversation_id)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid conversation id") from None
    try:
        brief = await conversation_gateway.get_owned_recall_brief(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=normalized_id,
            )
        )
        response = _public_recall_response(brief)
        return JSONResponse(
            content=response.model_dump(mode="json"),
            headers={"Cache-Control": "private, no-store"},
        )
    except HTTPException:
        raise
    except PermissionError:
        raise HTTPException(status_code=404, detail="Conversation unavailable") from None
    except RuntimeError as error:
        if str(error) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Conversation unavailable") from None
        logger.warning(
            "Conversation recall unavailable",
            extra={"error_type": type(error).__name__},
        )
        raise HTTPException(status_code=503, detail="Conversation recall unavailable") from None


@router.post("/{conversation_id}/recall/refresh", response_model=ConversationRecallResponse)
async def refresh_conversation_recall(
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Persist a revision-bound grounded summary if transcript state matches current tail."""
    user_id = _require_user_id(user_ctx)
    try:
        normalized_id = str(uuid.UUID(str(conversation_id)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid conversation id") from None
    try:
        brief, persisted = await conversation_gateway.refresh_conversation_summary(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=normalized_id,
            )
        )
        if brief.get("status") == "ready" and not persisted:
            raise HTTPException(
                status_code=409,
                detail="Conversation changed during summary refresh; reload and retry",
            )
        response = _public_recall_response(brief)
        return JSONResponse(
            content=response.model_dump(mode="json"),
            headers={"Cache-Control": "private, no-store"},
        )
    except HTTPException:
        raise
    except PermissionError:
        raise HTTPException(status_code=404, detail="Conversation unavailable") from None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid conversation summary request") from None
    except RuntimeError as error:
        if str(error) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Conversation unavailable") from None
        logger.warning(
            "Conversation recall refresh unavailable",
            extra={"error_type": type(error).__name__},
        )
        raise HTTPException(status_code=503, detail="Conversation recall unavailable") from None


@router.get("/{conversation_id}/related", response_model=RelatedConversationsResponse)
async def get_related_conversations(
    conversation_id: str,
    include_archived: bool = Query(False, description="Include archived conversations in related matches"),
    limit: int = Query(5, ge=1, le=10, description="Maximum related conversations to return"),
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read-only related conversations (saved collections + non-authoritative suggestions)."""
    user_id = _require_user_id(user_ctx)
    try:
        normalized_id = str(uuid.UUID(str(conversation_id)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid conversation id") from None
    try:
        items = await conversation_gateway.get_related_conversations(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=normalized_id,
            ),
            include_archived=include_archived,
            limit=limit,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _handle_collection_route_error(exc, default_detail="Related conversations unavailable")
    payload = RelatedConversationsResponse(
        conversation_id=normalized_id,
        related=[
            RelatedConversationResponse(
                conversation_id=item.conversation_id,
                title=item.title,
                updated_at=item.updated_at,
                is_active=item.is_active,
                authority=item.authority,
                persisted=item.persisted,
                relationship_kind=item.relationship_kind,
                score=item.score,
                reasons=list(item.reasons),
                shared_terms=list(item.shared_terms),
                collection_names=list(item.collection_names),
            )
            for item in items
        ],
    )
    return JSONResponse(
        content=payload.model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )

@router.get("/{conversation_id}/draft", response_model=ComposerDraftResponse | AttachmentComposerDraftResponse)
async def get_composer_draft(
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
    include_attachments: bool = False,
):
    """Read only this principal's canonical unsent draft, never a model run."""
    try:
        conversation_id = str(uuid.UUID(conversation_id))
        data = await conversation_gateway.read_composer_draft(
            _conversation_api_context(
                tenant_id=tenant_id, user_id=_require_user_id(user_ctx),
                conversation_id=conversation_id,
            ),
            include_attachments=include_attachments,
        )
        response_type = AttachmentComposerDraftResponse if include_attachments else ComposerDraftResponse
        result = response_type(**data)
        return JSONResponse(
            content=result.model_dump(mode="json"),
            headers={"Cache-Control": "private, no-store"},
        )
    except ValueError as exc:
        if str(exc) == "composer_attachment_client_required":
            raise HTTPException(status_code=409, detail="Attachment-aware draft client required") from exc
        raise HTTPException(status_code=422, detail="Invalid draft request") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
        logger.error("Draft read unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Composer draft unavailable") from exc


@router.put("/{conversation_id}/draft", response_model=ComposerDraftResponse | AttachmentComposerDraftResponse)
async def put_composer_draft(
    conversation_id: str,
    request: UpdateComposerDraftRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Fail closed on stale revisions, unknown conversations and storage errors."""
    try:
        conversation_id = str(uuid.UUID(conversation_id))
        data = await conversation_gateway.write_composer_draft(
            _conversation_api_context(
                tenant_id=tenant_id, user_id=_require_user_id(user_ctx),
                conversation_id=conversation_id,
            ),
            text=request.text, expected_revision=request.expected_revision,
            attachment_references=request.attachment_references,
        )
        response_type = AttachmentComposerDraftResponse if request.attachment_references is not None else ComposerDraftResponse
        result = response_type(**data)
        return JSONResponse(
            content=result.model_dump(mode="json"),
            headers={"Cache-Control": "private, no-store"},
        )
    except ValueError as exc:
        if str(exc) == "composer_attachment_unavailable":
            raise HTTPException(status_code=409, detail="Draft attachment unavailable; reload first") from exc
        if str(exc) == "composer_draft_revision_conflict":
            raise HTTPException(
                status_code=409, detail="Draft changed in another window; reload first",
            ) from exc
        raise HTTPException(status_code=422, detail="Invalid draft request") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
        logger.error("Draft write unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Composer draft unavailable") from exc


@router.post("/{conversation_id}/messages", response_model=AddMessageResponse)
async def add_message(
    conversation_id: str,
    request: AddMessageRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Append a durable transcript message without invoking semantic memory."""
    try:
        user_id = _require_user_id(user_ctx)
        metadata = {
            **dict(request.metadata or {}),
            "ui_source": str(request.ui_source.value),
            "ai_confidence": request.ai_confidence,
            "processing_time_ms": request.processing_time_ms,
            "tokens_used": request.tokens_used,
            "model_used": request.model_used,
        }
        message = await conversation_gateway.append_message(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            ),
            role=str(request.role.value),
            content=request.content,
            metadata={key: value for key, value in metadata.items() if value is not None},
        )
        return AddMessageResponse(
            message=_canonical_message_to_response(message),
            success=True,
        )
    except HTTPException:
        raise
    except Exception as error:
        logger.exception(
            "Failed to add message",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to add message to conversation. Please try again.",
        )


@router.put("/{conversation_id}/ui-context")
async def update_ui_context(
    conversation_id: str,
    request: UpdateUIContextRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    try:
        user_id = _require_user_id(user_ctx)
        await conversation_gateway.update_conversation_metadata(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            ),
            metadata_updates={"ui_context": request.ui_context},
        )
        return {"success": True, "message": "UI context updated successfully"}
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found or update denied",
                user_message="The requested conversation could not be found or updated.",
                details={"conversation_id": conversation_id},
            )
        _raise_service_error(
            error=error,
            user_message="Failed to update UI context. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to update UI context",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to update UI context. Please try again.",
        )

@router.post("/{conversation_id}/tags")
async def add_tags(
    conversation_id: str,
    request: AddTagsRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    try:
        user_id = _require_user_id(user_ctx)
        await conversation_gateway.update_conversation_metadata(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            ),
            tags_to_add=request.tags,
        )
        return {
            "success": True,
            "message": f"Added {len(request.tags)} tags to conversation",
        }
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found or update denied",
                user_message="The requested conversation could not be found or updated.",
                details={"conversation_id": conversation_id},
            )
        _raise_service_error(
            error=error,
            user_message="Failed to add tags to conversation. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to add conversation tags",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to add tags to conversation. Please try again.",
        )

@router.put("/{conversation_id}")
async def update_conversation(
    conversation_id: str,
    request: UpdateConversationRequest,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    try:
        user_id = _require_user_id(user_ctx)
        await conversation_gateway.update_conversation(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            ),
            title=request.title,
            is_active=request.is_active,
        )
        return {"success": True, "message": "Conversation updated successfully"}
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid conversation title") from None
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found or update denied",
                user_message="The requested conversation could not be found or updated.",
                details={"conversation_id": conversation_id},
            )
        logger.exception(
            "Failed to update conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to update conversation. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to update conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to update conversation. Please try again.",
        )


@router.delete("/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    conversation_gateway: ConversationRuntimeGateway = Depends(
        get_conversation_runtime_gateway
    ),
    tenant_id: str = Depends(get_current_tenant_id),
    user_ctx: Dict[str, Any] = Depends(bypass_user_context_func),
):
    try:
        user_id = _require_user_id(user_ctx)
        await conversation_gateway.delete_conversation(
            _conversation_api_context(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
            )
        )
        return {"success": True, "message": "Conversation deleted successfully"}
    except HTTPException:
        raise
    except (PermissionError, RuntimeError) as error:
        if str(error) in {"conversation_user_mismatch", "conversation_not_found"}:
            _raise_not_found(
                message="Conversation not found or deletion denied",
                user_message="The requested conversation could not be found or deleted.",
                details={"conversation_id": conversation_id},
            )
        logger.exception(
            "Failed to delete conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to delete conversation. Please try again.",
        )
    except Exception as error:
        logger.exception(
            "Failed to delete conversation",
            extra={"error_type": type(error).__name__},
        )
        _raise_service_error(
            error=error,
            user_message="Failed to delete conversation. Please try again.",
        )
