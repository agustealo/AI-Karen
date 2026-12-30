"""Canonical HTTP/SSE ingress for AI KAREN chat execution.

This module owns transport validation and response translation only. Provider
selection, fallback policy, memory, prompt assembly, persistence, and execution
remain authoritative in ChatRuntime.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextlib import aclosing, suppress
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError, field_validator, model_validator

from ai_karen_engine.core.logging import get_structured_logger
from ai_karen_engine.core.runtime.chat_runtime import get_chat_runtime
from ai_karen_engine.core.runtime.ag_ui_event_projection import AGUIEventProjection
from ai_karen_engine.core.runtime.owned_history_projection import (
    UnreplayableHistory, project_owned_history,
)
from ai_karen_engine.persistence.repositories.chat_run_repository import (
    DraftSubmissionConflict,
    ChatRunModelSelection,
    SqlChatRunRepository,
    draft_revision_from_submission_id,
    draft_attachment_digest_from_submission_id,
)
from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified
from ai_karen_engine.core.runtime.chat_run_lifecycle import (
    ChatRunConflict,
    ChatRunCancellationRequested,
    ChatRunLease,
    ChatRunLeaseLost,
    get_chat_run_coordinator,
)
from ai_karen_engine.config.runtime import (
    ag_ui_attachment_submission_enabled,
    get_runtime_settings,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    PersonalModelAdmissionDenied,
    SearchRetrievalOptions,
    WorkspaceSearchMode,
    ChatExecutionRequest,
    ChatExecutionResult,
    ChatExecutionStatus,
    ChatStreamChunk,
    ChatStreamEventType,
)
from ai_karen_engine.core.runtime.chat_runtime_control_plane import (
    runtime_response_http_status,
    serialize_runtime_response,
)
from ai_karen_engine.core.services.dependencies import (
    bypass_user_context_func,
    get_chat_execution_context,
)
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.database.repositories.conversation_repository import (
    validate_draft_attachment_references,
)
from ai_karen_engine.services.approvals import (
    ApprovalNotFoundError,
    ApprovalScopeError,
    ApprovalStateError,
    get_approval_service,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


class ChatMessage(BaseModel):
    """Validated chat message accepted by the HTTP ingress."""

    content: str = Field(..., min_length=1, max_length=10000)
    message_type: str = Field(default="user", pattern=r"^(user|assistant|system)$")
    metadata: Optional[Dict[str, Any]] = None

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return value.strip()


class SearchRetrievalInput(BaseModel):
    """Untrusted retrieval preferences; no execution grants or provider authority."""

    model_config = ConfigDict(extra="forbid")
    allowed_domains: tuple[StrictStr, ...] = ()
    blocked_domains: tuple[StrictStr, ...] = ()
    time_range: Optional[StrictStr] = None
    prefer_recent: Optional[StrictBool] = None
    max_urls: Optional[StrictInt] = None
    mode: WorkspaceSearchMode = "general"
    product: Optional[StrictStr] = None
    version: Optional[StrictStr] = None
    target_doc_types: tuple[StrictStr, ...] = ()
    max_subqueries: Optional[StrictInt] = None

    def to_runtime(self) -> SearchRetrievalOptions:
        return SearchRetrievalOptions(**self.model_dump())

    @model_validator(mode="after")
    def validate_runtime_contract(self) -> "SearchRetrievalInput":
        self.to_runtime()
        return self


class ChatRequest(BaseModel):
    """Validated non-streaming or streaming chat request."""

    messages: List[ChatMessage] = Field(..., min_length=1, max_length=50)
    attachment_references: List[Dict[str, str]] = Field(default_factory=list, max_length=12)

    @field_validator("attachment_references")
    @classmethod
    def validate_attachment_references(
        cls, value: List[Dict[str, str]],
    ) -> List[Dict[str, str]]:
        return validate_draft_attachment_references(value)
    preferred_llm_provider: Optional[str] = Field(default=None, max_length=100)
    preferred_model: Optional[str] = Field(default=None, max_length=200)
    model_connection_scope: Literal["shared", "personal"] = "shared"
    provider: Optional[str] = Field(
        default=None,
        max_length=100,
        description="Deprecated compatibility alias for preferred_llm_provider.",
    )
    model: Optional[str] = Field(
        default=None,
        max_length=200,
        description="Deprecated compatibility alias for preferred_model.",
    )
    temperature: Optional[float] = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(
        default=None, ge=1,
        description="Maximum output tokens per chat generation, subject to provider and execution limits.",
    )
    approval_id: Optional[str] = Field(default=None, max_length=64)
    # Only a client-held per-action key may authorize retry-safe planner writes.
    planner_idempotency_key: Optional[uuid.UUID] = None
    stream: bool = False
    session_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9_-]+$",
        max_length=100,
    )
    conversation_id: Optional[str] = Field(default=None, max_length=100)
    timezone: Optional[str] = Field(default=None, max_length=100)
    search_retrieval_options: Optional[SearchRetrievalInput] = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_+\-/]+", normalized):
            raise ValueError("Invalid timezone format")
        return normalized

    @field_validator("messages")
    @classmethod
    def validate_messages(cls, messages: List[ChatMessage]) -> List[ChatMessage]:
        if sum(len(message.content) for message in messages) > 50000:
            raise ValueError("Total message content too long")
        return messages


class ChatResponse(BaseModel):
    """HTTP chat response envelope."""

    response_id: str
    content: str
    model: str
    usage: Dict[str, int]
    metadata: Dict[str, Any]
    structured_content: Dict[str, Any] = Field(default_factory=dict)
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    attachments: List[Dict[str, Any]] = Field(default_factory=list)
    artifacts: List[Dict[str, Any]] = Field(default_factory=list)
    search_workspace_evidence: Optional[Dict[str, Any]] = None
    timestamp: datetime


class ChatStreamRequest(BaseModel):
    """Compact request accepted by the canonical chat SSE route."""

    message: str = Field(..., min_length=1, max_length=10000)
    # Provisional same-session user turns only. Durable history still comes
    # exclusively from the conversation repository in the runtime.
    recent_user_messages: List[str] = Field(default_factory=list, max_length=12)
    attachment_references: List[Dict[str, str]] = Field(default_factory=list, max_length=12)

    @field_validator("attachment_references")
    @classmethod
    def validate_attachment_references(
        cls, value: List[Dict[str, str]],
    ) -> List[Dict[str, str]]:
        return validate_draft_attachment_references(value)
    workspace_run_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    session_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9_-]+$",
        max_length=100,
    )
    conversation_id: Optional[str] = Field(default=None, max_length=100)

    preferred_llm_provider: Optional[str] = Field(default=None, max_length=100)
    preferred_model: Optional[str] = Field(default=None, max_length=200)
    model_connection_scope: Literal["shared", "personal"] = "shared"
    temperature: Optional[float] = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(
        default=None, ge=1,
        description="Maximum output tokens per chat generation, subject to provider and execution limits.",
    )
    approval_id: Optional[str] = Field(default=None, max_length=64)
    planner_idempotency_key: Optional[uuid.UUID] = None
    timezone: Optional[str] = Field(default=None, max_length=100)
    search_retrieval_options: Optional[SearchRetrievalInput] = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_+\-/]+", normalized):
            raise ValueError("Invalid timezone format")
        return normalized

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        return value.strip()

    @field_validator("recent_user_messages")
    @classmethod
    def validate_recent_user_messages(cls, values: List[str]) -> List[str]:
        normalized = [value.strip() for value in values]
        if any(not value or len(value) > 500 for value in normalized):
            raise ValueError("Recent user messages must contain 1-500 characters")
        return normalized



class AGUIRunRequest(BaseModel):
    """Restricted AG-UI RunAgentInput ingress.

    The caller may provide a thread identity and its current user turn.
    Backend-owned history, tools, model selection, policy, and state are never
    accepted as authority from this transport.
    """

    threadId: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    runId: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    messages: List[Dict[str, Any]] = Field(..., min_length=1, max_length=50)
    tools: List[Dict[str, Any]] = Field(default_factory=list)
    context: List[Dict[str, Any]] = Field(default_factory=list)
    state: Dict[str, Any] = Field(default_factory=dict)
    forwardedProps: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("state", mode="before")
    @classmethod
    def normalize_empty_ag_ui_state(cls, value: Any) -> Any:
        """AG-UI clients may send null when no shared state is initialized.

        Only null is normalized; nonempty dictionaries and all other types
        remain subject to the existing strict schema and authorization gate.
        """
        return {} if value is None else value

    def latest_user_submission_id(self) -> str:
        """Untrusted, retry-stable user turn identity; never authorization."""
        last = self.messages[-1]
        value = last.get("id")
        if (
            last.get("role") != "user"
            or not isinstance(value, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value)
        ):
            raise ValueError("Invalid AG-UI user submission identity")
        return value

    def latest_user_message(self) -> str:
        last = self.messages[-1]
        if last.get("role") != "user":
            raise ValueError("AG-UI run must end with a user message")
        content = last.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: List[str] = []
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "text":
                    raise ValueError("AG-UI multimodal messages are not yet supported")
                value = part.get("text")
                if not isinstance(value, str):
                    raise ValueError("Invalid AG-UI text message part")
                parts.append(value)
            text = "".join(parts)
        else:
            raise ValueError("AG-UI user message must contain text")
        if not 1 <= len(text.strip()) <= 10000:
            raise ValueError("AG-UI user message must contain 1-10000 characters")
        return text.strip()


class SecurityValidator:
    """Transport-level input validation helpers."""

    @staticmethod
    def sanitize_session_id(session_id: Optional[str]) -> str:
        if not session_id:
            return f"session_{uuid.uuid4().hex[:16]}"
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", session_id):
            raise ValueError("Invalid session ID format")
        return session_id

    @staticmethod
    def validate_user_input(user_input: str, max_length: int = 10000) -> str:
        if len(user_input) > max_length:
            raise ValueError(f"Input too long: {len(user_input)} > {max_length}")
        sanitized = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", user_input)
        return sanitized.strip()


def _require_execution_identity(user: Dict[str, Any]) -> Tuple[str, str]:
    """Resolve authenticated user and tenant scope without synthesizing either."""
    user_id = str(user.get("user_id") or "").strip()
    tenant_id = str(user.get("tenant_id") or "").strip()

    if not user_id:
        raise HTTPException(
            status_code=401,
            detail="Authenticated user identity is incomplete",
        )
    if not tenant_id:
        raise HTTPException(
            status_code=401,
            detail="Authenticated tenant context is required",
        )
    return user_id, tenant_id


def _normalize_messages(messages: List[ChatMessage]) -> List[Dict[str, Any]]:
    return [
        {
            "role": message.message_type,
            "content": SecurityValidator.validate_user_input(message.content),
        }
        for message in messages
    ]


def _execution_context(
    *,
    user: Dict[str, Any],
    session_id: str,
    conversation_id: Optional[str],
    request_id: str,
    correlation_id: str,
) -> ChatExecutionContext:
    user_id, tenant_id = _require_execution_identity(user)
    return ChatExecutionContext(
        user_id=user_id,
        tenant_id=tenant_id,
        session_id=session_id,
        conversation_id=conversation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        roles=list(user.get("roles") or []),
        permissions=list(user.get("permissions") or []),
        authenticated_user=UserData.ensure(user),
    )


def _stream_execution_request(
    *,
    request: ChatStreamRequest,
    user: Dict[str, Any],
    session_id: str,
    correlation_id: str,
    response_id: str,
) -> ChatExecutionRequest:
    return ChatExecutionRequest(
        messages=[
            {
                "role": "user",
                "content": SecurityValidator.validate_user_input(request.message),
            }
        ],
        context=_execution_context(
            user=user,
            session_id=session_id,
            conversation_id=request.conversation_id,
            request_id=response_id,
            correlation_id=correlation_id,
        ),
        preferred_provider=request.preferred_llm_provider,
        preferred_model=request.preferred_model,
        model_connection_scope=request.model_connection_scope,
        temperature=request.temperature,
        max_tokens=request.max_tokens,
        search_retrieval_options=request.search_retrieval_options.to_runtime() if request.search_retrieval_options is not None else None,
        stream=True,
        attachment_references=list(request.attachment_references),
        metadata={
            "transport": "sse",
            "ingress_recent_user_messages": [
                SecurityValidator.validate_user_input(value, max_length=500)
                for value in request.recent_user_messages
            ],
            **(
                {"user_timezone": request.timezone, "timezone_source": "user_selected"}
                if request.timezone else {}
            ),
            **({"approval_id": request.approval_id} if request.approval_id else {}),
            **({"planner_mutation_idempotency_key": str(request.planner_idempotency_key)}
               if request.planner_idempotency_key else {}),
        },
    )


async def _verified_workspace_run_reference(
    *, run_id: str, user: Dict[str, Any],
) -> Dict[str, Any]:
    """Resolve a chat work reference from the canonical owner-checked Medusa record.

    This is context evidence, never an execution capability or approval.
    """
    from ai_karen_engine.api_routes.agents.runtime import (
        get_my_run_context, get_run_control_plane,
    )
    return await get_my_run_context(
        run_id,
        current_user=UserData.ensure(user),
        control_plane=get_run_control_plane(),
    )


def _runtime_error_response(
    result: ChatExecutionResult, correlation_id: str,
) -> JSONResponse:
    """Translate the canonical runtime failure without exposing answer bytes."""
    uncertain = (
        result.metadata.extra.get("error_code") == "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED"
    )
    return JSONResponse(
        status_code=409 if uncertain else 503,
        content={
            "error_code": result.metadata.extra.get("error_code") or "CHAT_EXECUTION_FAILED",
            "message": (
                "Chat persistence is unverified. Check saved history before sending again."
                if uncertain else "The chat runtime could not complete the response."
            ),
            "correlation_id": correlation_id,
            "requires_retry": not uncertain,
        },
        headers={"X-Correlation-Id": correlation_id},
    )


async def _terminalized_chat_json_events(runtime_request: ChatExecutionRequest):
    """Serialize runtime events once for every authenticated chat transport.

    This ingress-owned serializer never chooses models, constructs answers,
    claims persistence, or changes RuntimePolicy decisions. The first COMPLETE
    or ERROR is final. Missing terminal/serialization/runtime failures produce
    a safe ERROR; cancellation propagates without a fabricated terminal.
    """
    correlation_id = runtime_request.context.correlation_id
    terminal_seen = False
    consumer_closed = False
    try:
        # A client can disconnect just after receiving one SSE frame. Keep
        # canonical producer cleanup deterministic, not dependent on GC.
        async with aclosing(get_chat_runtime().execute_stream(runtime_request)) as stream:
            async for chunk in stream:
                if (
                    chunk.type == ChatStreamEventType.COMPLETE
                    and isinstance(chunk.metadata, dict)
                    and chunk.metadata.get("transcript_persistence_status") == "unverified"
                ):
                    # A runtime COMPLETE envelope is not a durable success
                    # receipt. All legacy wire adapters share this serializer.
                    chunk = ChatStreamChunk(
                        type=ChatStreamEventType.ERROR,
                        content="Chat persistence is unverified. Check saved history before sending again.",
                        correlation_id=correlation_id,
                        metadata={
                            "error_code": "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED",
                            "transcript_persistence_status": "unverified",
                            "requires_retry": False,
                        },
                    )
                encoded = json.dumps(
                    chunk.to_sse_payload(), ensure_ascii=False, allow_nan=False,
                )
                # Set finality *before* yielding the terminal frame. An SSE
                # consumer may close immediately at that suspension point.
                if chunk.type in (ChatStreamEventType.COMPLETE, ChatStreamEventType.ERROR):
                    terminal_seen = True
                try:
                    yield chunk.type, encoded
                except GeneratorExit:
                    # A downstream close is not a request for more SSE bytes.
                    # Remember it even when producer cleanup replaces the
                    # GeneratorExit with an ordinary exception.
                    consumer_closed = True
                    raise
                if terminal_seen:
                    return
    except Exception as exc:
        if consumer_closed:
            logger.error(
                "chat_stream_cleanup_failed_on_consumer_close",
                extra={
                    "correlation_id": correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return
        if terminal_seen:
            # A producer teardown failure cannot put a second terminal event
            # after one the consumer already received.
            logger.error(
                "chat_stream_cleanup_failed_after_terminal",
                extra={
                    "correlation_id": correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return
        # Driver/provider errors may embed prompts, SQL parameters, or secrets.
        # Record the type and correlation only, never the raw exception text.
        logger.error(
            "chat_stream_transport_failed",
            extra={
                "correlation_id": correlation_id,
                "error_type": type(exc).__name__,
            },
        )
        event = ChatStreamChunk(
            type=ChatStreamEventType.ERROR,
            content="Chat streaming failed before completion.",
            correlation_id=correlation_id,
            metadata={
                "error_code": "CHAT_STREAM_RUNTIME_EXCEPTION",
                "error_type": type(exc).__name__,
                "correlation_id": correlation_id,
            },
        )
        yield ChatStreamEventType.ERROR, json.dumps(event.to_sse_payload())
        return

    logger.error(
        "chat_stream_missing_terminal",
        extra={
            "correlation_id": correlation_id,
            "error_code": "CHAT_SSE_MISSING_TERMINAL",
        },
    )
    event = ChatStreamChunk(
        type=ChatStreamEventType.ERROR,
        content="The chat runtime stopped before completing its response.",
        correlation_id=correlation_id,
        metadata={
            "error_code": "CHAT_SSE_MISSING_TERMINAL",
            "error_type": "MissingTerminalEvent",
            "correlation_id": correlation_id,
        },
    )
    yield ChatStreamEventType.ERROR, json.dumps(event.to_sse_payload())


async def _sse(runtime_request: ChatExecutionRequest):
    """Canonical SSE framing of one terminalized, authoritative runtime turn."""
    # The first comment flushes headers without claiming model progress.
    yield ": stream_connected\n\n"
    # Close the serializer when the SSE consumer disconnects between frames.
    # It in turn closes ChatRuntime.execute_stream, preserving cancellation.
    async with aclosing(_terminalized_chat_json_events(runtime_request)) as events:
        async for _event_type, packet in events:
            yield f"data: {packet}\n\n"
    yield "data: [DONE]\n\n"


@router.post("/chat", response_model=ChatResponse)
async def create_chat_response(
    request: ChatRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    user: Dict[str, Any] = Depends(get_chat_execution_context),
):
    """Validate HTTP input and delegate all chat execution to ChatRuntime."""
    del background_tasks
    start_time = time.time()
    correlation_id = http_request.headers.get("X-Correlation-Id", str(uuid.uuid4()))
    response_id = str(uuid.uuid4())
    structured_logger = get_structured_logger()
    session_id = "unknown"

    try:
        user_id, _ = _require_execution_identity(user)
        session_id = SecurityValidator.sanitize_session_id(request.session_id)
        # A personal request must name the explicit canonical pair, rather
        # than borrowing compatibility aliases or application defaults.
        preferred_provider = (
            request.preferred_llm_provider if request.model_connection_scope == "personal"
            else request.preferred_llm_provider or request.provider
        )
        preferred_model = (
            request.preferred_model if request.model_connection_scope == "personal"
            else request.preferred_model or request.model
        )

        runtime_request = ChatExecutionRequest(
            messages=_normalize_messages(request.messages),
            context=_execution_context(
                user=user,
                session_id=session_id,
                conversation_id=request.conversation_id,
                request_id=response_id,
                correlation_id=correlation_id,
            ),
            preferred_provider=preferred_provider,
            preferred_model=preferred_model,
            model_connection_scope=request.model_connection_scope,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            search_retrieval_options=request.search_retrieval_options.to_runtime() if request.search_retrieval_options is not None else None,
            stream=request.stream,
            attachment_references=list(request.attachment_references),
            metadata={
                "transport": "http",
                **(
                    {"user_timezone": request.timezone, "timezone_source": "user_selected"}
                    if request.timezone else {}
                ),
                **({"approval_id": request.approval_id} if request.approval_id else {}),
                **({"planner_mutation_idempotency_key": str(request.planner_idempotency_key)}
                   if request.planner_idempotency_key else {}),
            },
        )

        structured_logger.log_event(
            event="chat_request_started",
            user_id=user_id,
            details={
                "method": "POST",
                "endpoint": "/api/chat",
                "correlation_id": correlation_id,
                "message_count": len(runtime_request.messages),
                "preferred_llm_provider": preferred_provider,
                "preferred_model": preferred_model,
                "stream": request.stream,
                "session_id": session_id,
            },
        )

        if request.stream:
            return StreamingResponse(
                _sse(runtime_request),
                media_type="text/event-stream",
                headers={
                    "X-Correlation-Id": correlation_id,
                    "X-Response-Id": response_id,
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
            )

        result = await get_chat_runtime().execute(runtime_request)

        if result.status == ChatExecutionStatus.GATE and result.gate_response is not None:
            gate = result.gate_response
            payload = serialize_runtime_response(gate) or {}
            status_code = runtime_response_http_status(gate) or 503
            headers: Dict[str, str] = {}
            retry_after = getattr(gate, "retry_after_seconds", None)
            if retry_after is not None:
                headers["Retry-After"] = str(retry_after)
            return JSONResponse(status_code=status_code, content=payload, headers=headers)

        if result.status == ChatExecutionStatus.ERROR:
            return _runtime_error_response(result, correlation_id)

        response_metadata = result.metadata.to_dict()
        actual_model = response_metadata.get("actual_model") or "unknown"
        processing_time = time.time() - start_time

        structured_logger.log_response(
            status_code=200,
            endpoint="/api/chat",
            user_id=user_id,
            correlation_id=correlation_id,
            response_data={
                "response_id": response_id,
                "model": actual_model,
                "processing_time": processing_time,
            },
        )

        llm_metadata = response_metadata.get("llm")
        usage = (
            llm_metadata.get("usage", {})
            if isinstance(llm_metadata, dict)
            else {}
        )
        return ChatResponse(
            response_id=response_id,
            content=result.answer,
            model=actual_model,
            usage=usage,
            metadata=response_metadata,
            structured_content=result.structured_content,
            actions=result.actions,
            citations=result.citations,
            sources=result.sources,
            attachments=result.attachments,
            artifacts=result.artifacts,
            search_workspace_evidence=result.search_workspace_evidence,
            timestamp=datetime.now(timezone.utc),
        )

    except HTTPException:
        raise
    except ValueError as exc:
        structured_logger.log_error(
            error="Invalid chat request",
            endpoint="/api/chat",
            user_id=str(user.get("user_id") or "unknown"),
            correlation_id=correlation_id,
            context="validation_error",
        )
        raise HTTPException(status_code=400, detail="Invalid chat request") from exc


@router.post("/chat/stream")
async def stream_chat_response(
    request: ChatStreamRequest,
    http_request: Request,
    user: Dict[str, Any] = Depends(get_chat_execution_context),
):
    """Validate SSE input and delegate streaming execution to ChatRuntime."""
    correlation_id = http_request.headers.get("X-Correlation-Id", str(uuid.uuid4()))
    response_id = str(uuid.uuid4())
    structured_logger = get_structured_logger()

    try:
        user_id, _ = _require_execution_identity(user)
        session_id = SecurityValidator.sanitize_session_id(request.session_id)
        runtime_request = _stream_execution_request(
            request=request,
            user=user,
            session_id=session_id,
            correlation_id=correlation_id,
            response_id=response_id,
        )
        if request.workspace_run_id:
            verified = await _verified_workspace_run_reference(
                run_id=request.workspace_run_id, user=user,
            )
            runtime_request.metadata["verified_workspace_run"] = verified
        conversation_id = runtime_request.context.conversation_id or session_id

        structured_logger.log_event(
            event="chat_stream_started",
            user_id=user_id,
            details={
                "endpoint": "/api/chat/stream",
                "correlation_id": correlation_id,
                "response_id": response_id,
                "session_id": session_id,
                "conversation_id": conversation_id,
                "preferred_provider": runtime_request.preferred_provider,
                "preferred_model": runtime_request.preferred_model,
            },
        )

        return StreamingResponse(
            _sse(runtime_request),
            media_type="text/event-stream",
            headers={
                "X-Correlation-Id": correlation_id,
                "X-Response-Id": response_id,
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )

    except HTTPException:
        raise
    except ValueError as exc:
        structured_logger.log_error(
            error="Invalid chat request",
            endpoint="/api/chat/stream",
            user_id=str(user.get("user_id") or "unknown"),
            correlation_id=correlation_id,
            context="validation_error",
        )
        raise HTTPException(status_code=400, detail="Invalid chat request") from exc



class _AGUIEventJournalWriteError(RuntimeError):
    """Private classifier for a failed durable AG-UI event append."""


async def _ag_ui_sse(
    runtime_request: ChatExecutionRequest, *, thread_id: str, run_id: str,
    run_lease: Optional[ChatRunLease] = None,
):
    """Project canonical runtime chunks, with optional fenced observed cursor.

    Every journaled AG-UI event is durably appended before the wire sends it.
    Journal failure never turns an interrupted or unverified run into success.
    Inference and the canonical transcript stay owned by ChatRuntime.
    """
    projection = AGUIEventProjection(thread_id=thread_id, run_id=run_id)
    settings = get_runtime_settings()
    journal_enabled = bool(
        run_lease is not None
        and getattr(settings.features, "enable_ag_ui_event_journal", False)
        and settings.features.enable_ag_ui_bridge
        and getattr(settings.features, "enable_ag_ui_durable_runs", False)
    )
    journal = get_chat_run_coordinator() if journal_enabled else None
    canonical_stream = None

    async def frame(event: dict[str, Any]) -> str:
        payload = json.dumps(event, ensure_ascii=False, allow_nan=False)
        if journal is not None and run_lease is not None:
            try:
                seq = await journal.append_observed_event(run_lease, event)
            except (ChatRunLeaseLost, ChatRunCancellationRequested):
                # A revoked fence or authorized cancellation is not a
                # storage outage and must retain its dedicated terminal code.
                raise
            except Exception as exc:
                raise _AGUIEventJournalWriteError(
                    "Durable AG-UI event append failed"
                ) from exc
            return f"id: {seq}\ndata: {payload}\n\n"
        return f"data: {payload}\n\n"

    async def error_frames(code: str, message: str):
        # A journal error can occur AFTER projection marked itself terminal.
        # Never let that terminal bit hide an honest transport failure.
        chunk = ChatStreamChunk(
            type=ChatStreamEventType.ERROR,
            content=message,
            correlation_id=runtime_request.context.correlation_id,
            metadata={"error_code": code},
        )
        projected = projection.project(chunk)
        if not projected:
            projected = [{"type": "RUN_ERROR", "message": message, "code": code}]
        for event in projected:
            try:
                yield await frame(event)
            except Exception as exc:
                logger.error(
                    "AG-UI event journal unavailable for error receipt",
                    extra={
                        "correlation_id": runtime_request.context.correlation_id,
                        "error_type": type(exc).__name__,
                    },
                )
                # An unjournaled diagnostic is not represented as durable.
                yield f"data: {json.dumps(event)}\n\n"

    yield ": stream_connected\n\n"
    try:
        # A failed first append must not start a provider execution.
        yield await frame(projection.begin())
        canonical_stream = get_chat_runtime().execute_stream(runtime_request)
        if run_lease is not None:
            canonical_stream = get_chat_run_coordinator().stream(
                canonical_stream, lease=run_lease,
            )
        async for chunk in canonical_stream:
            projected = projection.project(chunk)
            if any(
                event.get("type") == "RUN_ERROR"
                and event.get("code") == "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED"
                for event in projected
            ):
                # This diagnostic is NOT a durable journal terminal. The
                # existing ledger may already be completed or still running.
                # Do not append a contradictory RUN_ERROR or assign a cursor.
                for event in projected:
                    yield f"data: {json.dumps(event, ensure_ascii=False, allow_nan=False)}\n\n"
                break
            for event in projected:
                yield await frame(event)
            if projection.terminal:
                break
    except NativeRetirementUnverified:
        # This is a diagnostic only. Do not append a terminal event to a
        # still-unresolved run, or project an acknowledged cancellation.
        event = {
            "type": "RUN_ERROR",
            "code": "CHAT_NATIVE_RETIREMENT_UNVERIFIED",
            "message": "Native execution retirement is unverified. Check run status before retrying.",
        }
        projection.project(ChatStreamChunk(
            type=ChatStreamEventType.ERROR,
            content=event["message"],
            correlation_id=runtime_request.context.correlation_id,
            metadata={"error_code": event["code"]},
        ))
        yield f"data: {json.dumps(event, ensure_ascii=False, allow_nan=False)}\n\n"
    except ChatRunCancellationRequested:
        # When cancellation is detected during a mid-stream event append
        # (before ChatRunCoordinator.stream() has committed terminal status),
        # retire the upstream stream and commit durable 'cancelled' state FIRST
        # so TEXT_MESSAGE_END and RUN_ERROR journal cleanly with zero errors.
        retirement_unverified = False
        if canonical_stream is not None:
            stream_to_close, canonical_stream = canonical_stream, None
            try:
                await stream_to_close.aclose()
            except NativeRetirementUnverified:
                retirement_unverified = True
        if retirement_unverified:
            event = {
                "type": "RUN_ERROR",
                "code": "CHAT_NATIVE_RETIREMENT_UNVERIFIED",
                "message": "Native execution retirement is unverified. Check run status before retrying.",
            }
            projection.project(ChatStreamChunk(
                type=ChatStreamEventType.ERROR,
                content=event["message"],
                correlation_id=runtime_request.context.correlation_id,
                metadata={"error_code": event["code"]},
            ))
            yield f"data: {json.dumps(event, ensure_ascii=False, allow_nan=False)}\n\n"
        else:
            async for packet in error_frames(
                "CHAT_STREAM_CANCELLED", "This chat run was cancelled.",
            ):
                yield packet
    except ChatRunLeaseLost as exc:
        if canonical_stream is not None:
            stream_to_close, canonical_stream = canonical_stream, None
            with suppress(Exception):
                await stream_to_close.aclose()
        logger.error(
            "Fenced AG-UI run ended without authorized terminal",
            extra={
                "correlation_id": runtime_request.context.correlation_id,
                "error_type": type(exc).__name__,
            },
        )
        code = (
            "CHAT_SSE_MISSING_TERMINAL"
            if str(exc) == "chat_run_missing_terminal"
            else "CHAT_RUN_LEASE_LOST"
        )
        async for packet in error_frames(
            code, "Chat execution ended without verified completion.",
        ):
            yield packet
    except Exception as exc:
        logger.error(
            "AG-UI runtime projection or journal failed",
            extra={
                "correlation_id": runtime_request.context.correlation_id,
                "error_type": type(exc.__cause__ or exc).__name__,
                "failure_source": (
                    "event_journal" if isinstance(exc, _AGUIEventJournalWriteError)
                    else "runtime_or_projection"
                ),
            },
        )
        if (
            isinstance(exc, _AGUIEventJournalWriteError)
            and canonical_stream is None
            and run_lease is not None
        ):
            # Before inference, a failed start-event write is a durable
            # failed run, not a user-visible fake model response.
            with suppress(Exception):
                await journal.fail_unstarted_event_journal(run_lease)
        async for packet in error_frames(
            "CHAT_EVENT_JOURNAL_UNAVAILABLE"
            if isinstance(exc, _AGUIEventJournalWriteError)
            else "CHAT_STREAM_RUNTIME_EXCEPTION",
            "Chat streaming failed before verified completion.",
        ):
            yield packet
    finally:
        if canonical_stream is not None:
            with suppress(Exception):
                await canonical_stream.aclose()

    for event in projection.fail_incomplete():
        try:
            yield await frame(event)
        except Exception:
            yield f"data: {json.dumps(event)}\n\n"

@router.get("/chat/ag-ui/capabilities")
async def get_ag_ui_transport_capabilities(
    user: Dict[str, Any] = Depends(bypass_user_context_func),
) -> Dict[str, Any]:
    """Truthful, authenticated transport enablement; not a model health claim.

    This read-only projection uses the same flag as the actual AG-UI route.
    SDK discovery must not advertise an agent while backend ingress is disabled.
    """
    _require_execution_identity(user)
    features = get_runtime_settings().features
    from ai_karen_engine.core.expression.settings import (
        get_expression_settings, personal_model_external_policy_allowed,
    )

    # Protocol/config support only. Individual connection authorization and
    # current consent remain in the durable coordinator and original issuer.
    personal_submission = (
        features.enable_ag_ui_bridge is True
        and getattr(features, "enable_ag_ui_durable_runs", False) is True
        and personal_model_external_policy_allowed(get_expression_settings().policies)
    )
    return {
        "personal_model_submission": personal_submission,
        "enabled": bool(features.enable_ag_ui_bridge),
        "governed_history": bool(
            features.enable_ag_ui_bridge
            and getattr(features, "enable_ag_ui_durable_runs", False)
        ),
        # Explicit protocol support, not inferred from governed history.
        # This is not a claim of database, Storage or model readiness.
        "attachment_draft_submission": ag_ui_attachment_submission_enabled(features),
        "observed_event_journal": bool(
            features.enable_ag_ui_bridge
            and getattr(features, "enable_ag_ui_durable_runs", False)
            and getattr(features, "enable_ag_ui_event_journal", False)
        ),
    }


@router.get("/chat/ag-ui/runs/{thread_id}/{run_id}/events")
async def get_ag_ui_run_observed_events(
    thread_id: str,
    run_id: str,
    after: int = 0,
    limit: int = 50,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read exactly one owner's observed AG-UI cursor, never execute/resume AI.

    A crashed or expired worker is disclosed as interrupted; missing terminal
    events are never invented from model intent or a UI-selected label.
    """
    features = get_runtime_settings().features
    if not (
        features.enable_ag_ui_bridge
        and getattr(features, "enable_ag_ui_durable_runs", False)
        and getattr(features, "enable_ag_ui_event_journal", False)
    ):
        raise HTTPException(status_code=404, detail="Run event history unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
        raise HTTPException(status_code=422, detail="Invalid run identity")
    if type(after) is not int or not 0 <= after <= 2048:
        raise HTTPException(status_code=422, detail="Invalid event cursor")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="Invalid event page limit")
    try:
        thread = str(uuid.UUID(thread_id))
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=422, detail="Invalid conversation identity",
        ) from exc
    request_id = str(uuid.uuid4())
    context = _execution_context(
        user=user, session_id=thread, conversation_id=thread,
        request_id=request_id, correlation_id=request_id,
    )
    try:
        result = await get_chat_run_coordinator().read_observed_events(
            context, run_id=run_id, after=after, limit=limit,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
        logger.error("Observed run-event read failed", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Run event history unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid run event query") from exc
    except Exception as exc:
        logger.error("Observed run-event storage failed", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Run event history unavailable") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Chat run unavailable")
    return JSONResponse(
        status_code=200, content=result,
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/chat/ag-ui/pins")
async def get_ag_ui_authorized_pins(
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """List only freshly authorized, completed-run-attested saved pin pointers.

    This is a non-executing, read-only transport adapter. All authorization
    lives in the canonical runtime principal, conversation gateway and saved
    presentation admission service. Neither raw pin ledger rows nor private
    presentation payloads are exposed. Mutation APIs are not enabled.
    """
    features = get_runtime_settings().features
    if not (
        features.enable_ag_ui_bridge
        and getattr(features, "enable_ag_ui_durable_runs", False)
    ):
        raise HTTPException(status_code=404, detail="Pin readback unavailable")

    correlation_id = str(uuid.uuid4())
    try:
        context = _execution_context(
            user=user, session_id=correlation_id,
            conversation_id=None,
            request_id=correlation_id, correlation_id=correlation_id,
        )
        context.require_authenticated_user()
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=401, detail="Authenticated pin readback required",
        ) from exc

    from ai_karen_engine.core.runtime.presentation_pin_readback import (
        PresentationPinReadback,
    )

    try:
        verified = await PresentationPinReadback().list_authorized(context=context)
    except PermissionError as exc:
        raise HTTPException(
            status_code=403, detail="Pin readback denied",
        ) from exc
    except Exception as exc:
        logger.error(
            "Authorized presentation pin readback unavailable",
            extra={
                "correlation_id": correlation_id,
                "event": "presentation_pin_readback_unavailable",
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=503, detail="Pin readback temporarily unavailable",
            headers={"X-Correlation-Id": correlation_id},
        ) from exc

    return JSONResponse(
        status_code=200,
        content={
            "schema_version": 1,
            "read_only": True,
            "pins": [
                {
                    "pin_id": pin.pin_id,
                    "position": pin.position,
                    "revision": pin.revision,
                    "source": {
                        "conversation_id": pin.admitted.reference.conversation_id,
                        "assistant_message_id": pin.admitted.reference.assistant_message_id,
                        "presentation_id": pin.admitted.reference.presentation_id,
                        "evidence_ref": pin.admitted.reference.evidence_ref,
                        "component_type": pin.admitted.component_type,
                        "schema_version": pin.admitted.schema_version,
                    },
                }
                for pin in verified
            ],
        },
        headers={
            "Cache-Control": "private, no-store",
            "X-Correlation-Id": correlation_id,
        },
    )


class PresentationPinMutationSourceRequest(BaseModel):
    """Untrusted pointer identity, never authorization evidence."""

    conversation_id: str = Field(..., min_length=36, max_length=36)
    assistant_message_id: str = Field(..., min_length=36, max_length=36)
    presentation_id: str = Field(..., min_length=1, max_length=160)
    evidence_ref: str = Field(..., min_length=1, max_length=160)


class PresentationPinMutationRequest(BaseModel):
    """Logical mutation request; principal and evidence come from the server."""

    operation: Literal["pin", "unpin", "reorder"]
    idempotency_key: str = Field(..., min_length=36, max_length=36)
    source: Optional[PresentationPinMutationSourceRequest] = None
    pin_id: Optional[str] = Field(default=None, min_length=36, max_length=36)
    expected_revision: Optional[int] = Field(default=None, ge=1, le=9223372036854775805)
    position: Optional[int] = Field(default=None, ge=0, lt=100)

    @model_validator(mode="after")
    def validate_operation_shape(self) -> "PresentationPinMutationRequest":
        """Reject mismatched logical identities before any receipt replay."""
        if self.operation == "pin":
            if self.source is None or self.pin_id is not None or self.expected_revision is not None:
                raise ValueError("PIN requires source and cannot specify pin ID or revision")
        elif self.operation == "unpin":
            if (
                self.source is not None or self.pin_id is None
                or self.expected_revision is not None or self.position is not None
            ):
                raise ValueError("UNPIN requires only a pin ID")
        else:
            if (
                self.source is not None or self.pin_id is None
                or self.expected_revision is None or self.position is None
            ):
                raise ValueError("REORDER requires pin ID, revision and position")
        return self


@router.get("/chat/ag-ui/pins/capabilities")
async def get_ag_ui_pin_mutation_capabilities(
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Report authenticated server eligibility without granting execution.

    No token or source reference is issued. The existing POST independently
    rechecks authentication, runtime flags and canonical persistence guards.
    """
    from ai_karen_engine.core.runtime.presentation_pin_mutation import (
        PresentationPinMutation,
    )

    correlation_id = str(uuid.uuid4())
    try:
        context = _execution_context(
            user=user,
            session_id=correlation_id,
            conversation_id=None,
            request_id=correlation_id,
            correlation_id=correlation_id,
        )
        capabilities = PresentationPinMutation.describe_capabilities(
            context=context,
            features=get_runtime_settings().features,
        )
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=401, detail="Authenticated pin capability required",
        ) from exc

    return JSONResponse(
        status_code=200,
        content=capabilities,
        headers={
            "Cache-Control": "private, no-store",
            "X-Correlation-Id": correlation_id,
        },
    )


@router.post("/chat/ag-ui/pins/mutations")
async def mutate_ag_ui_authorized_pin(
    mutation: PresentationPinMutationRequest,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Thin authenticated ingress into the single receipt-aware runtime owner.

    A successful HTTP response means only that a committed mutation receipt
    exists. Presentation restoration still requires fresh readback admission.
    No transport-supplied tenant, user, attestation, or receipt is authoritative.
    """
    from ai_karen_engine.core.runtime.presentation_pin_mutation import (
        PresentationPinMutation,
    )

    if not PresentationPinMutation.mutations_enabled(get_runtime_settings().features):
        raise HTTPException(status_code=404, detail="Pin mutations unavailable")

    correlation_id = str(uuid.uuid4())
    try:
        context = _execution_context(
            user=user,
            session_id=correlation_id,
            conversation_id=None,
            request_id=correlation_id,
            correlation_id=correlation_id,
        )
        context.require_authenticated_user()
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Authenticated pin mutation required") from exc

    from ai_karen_engine.core.runtime.presentation_pin_admission import (
        PresentationPinReference,
    )
    from ai_karen_engine.core.runtime.presentation_pin_mutation import (
        PresentationPinMutation,
    )
    from ai_karen_engine.persistence.repositories.presentation_pin_repository import (
        PresentationPinConflict,
        PresentationPinUnavailable,
    )

    source = (
        PresentationPinReference(
            conversation_id=mutation.source.conversation_id,
            assistant_message_id=mutation.source.assistant_message_id,
            presentation_id=mutation.source.presentation_id,
            evidence_ref=mutation.source.evidence_ref,
        )
        if mutation.source is not None
        else None
    )
    try:
        receipt = await PresentationPinMutation().execute(
            context=context,
            idempotency_key=mutation.idempotency_key,
            operation=mutation.operation,
            reference=source,
            pin_id=mutation.pin_id,
            expected_revision=mutation.expected_revision,
            position=mutation.position,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid pin mutation") from exc
    except PresentationPinConflict as exc:
        raise HTTPException(status_code=409, detail="Pin mutation conflict") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Pin mutation denied") from exc
    except PresentationPinUnavailable as exc:
        logger.warning(
            "pin_mutation_storage_unavailable",
            extra={"event": "presentation_pin_mutation_unavailable", "correlation_id": correlation_id, "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Pin mutation temporarily unavailable",
            headers={"X-Correlation-Id": correlation_id},
        ) from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Pin source unavailable") from exc
        logger.error(
            "pin_mutation_failed",
            extra={"event": "presentation_pin_mutation_failed", "correlation_id": correlation_id, "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Pin mutation temporarily unavailable",
            headers={"X-Correlation-Id": correlation_id},
        ) from exc
    except Exception as exc:
        logger.error(
            "pin_mutation_failed",
            extra={"event": "presentation_pin_mutation_failed", "correlation_id": correlation_id, "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Pin mutation temporarily unavailable",
            headers={"X-Correlation-Id": correlation_id},
        ) from exc

    logger.info(
        "pin_mutation_receipt_committed",
        extra={
            "event": "presentation_pin_mutation_committed",
            "correlation_id": correlation_id,
            "receipt_id": receipt.receipt_id,
            "operation": receipt.operation,
            "outcome": receipt.outcome,
        },
    )
    return JSONResponse(
        status_code=200,
        content={
            "schema_version": 1,
            "committed": True,
            "receipt": {
                "receipt_id": receipt.receipt_id,
                "idempotency_key": receipt.idempotency_key,
                "request_id": receipt.request_id,
                "correlation_id": receipt.correlation_id,
                "operation": receipt.operation,
                "outcome": receipt.outcome,
                "pin_id": receipt.pin_id,
                "expected_revision": receipt.expected_revision,
                "committed_revision": receipt.committed_revision,
            },
        },
        headers={"Cache-Control": "private, no-store", "X-Correlation-Id": correlation_id},
    )


class ResponseFeedbackMutationRequest(BaseModel):
    """Untrusted logical rating request; never an identity or receipt grant."""

    model_config = ConfigDict(extra="forbid")
    conversation_id: StrictStr = Field(min_length=36, max_length=36)
    assistant_message_id: StrictStr = Field(min_length=36, max_length=36)
    idempotency_key: StrictStr = Field(min_length=36, max_length=36)
    expected_revision: StrictInt = Field(ge=0, lt=9007199254740991)
    rating: Literal["helpful", "not_helpful"] | None

    @field_validator("conversation_id", "assistant_message_id", "idempotency_key")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        if str(uuid.UUID(value)) != value:
            raise ValueError("Canonical UUID required")
        return value


@router.get("/chat/ag-ui/feedback/capabilities")
async def get_ag_ui_feedback_capabilities(
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Authenticated feature hint; every response still needs fresh readback."""
    from ai_karen_engine.core.runtime.response_feedback_mutation import ResponseFeedbackMutation

    correlation_id = str(uuid.uuid4())
    headers = {"Cache-Control": "private, no-store", "X-Correlation-Id": correlation_id}
    try:
        context = _execution_context(
            user=user, session_id=correlation_id, conversation_id=None,
            request_id=correlation_id, correlation_id=correlation_id,
        )
        capabilities = ResponseFeedbackMutation.describe_capabilities(
            context=context, features=get_runtime_settings().features,
        )
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=401, detail="Authentication required", headers=headers,
        ) from exc
    return JSONResponse(status_code=200, content=capabilities, headers=headers)


@router.post("/chat/ag-ui/feedback/mutations")
async def mutate_ag_ui_response_feedback(
    mutation: ResponseFeedbackMutationRequest,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Translate authenticated transport to a committed owner-feedback receipt."""
    from ai_karen_engine.core.runtime.response_feedback_contract import (
        FeedbackConflict, FeedbackMutation,
    )
    from ai_karen_engine.core.runtime.response_feedback_mutation import ResponseFeedbackMutation
    from ai_karen_engine.persistence.repositories.response_feedback_repository import FeedbackUnavailable

    correlation_id = str(uuid.uuid4())
    headers = {"Cache-Control": "private, no-store", "X-Correlation-Id": correlation_id}
    if not ResponseFeedbackMutation.mutations_enabled(get_runtime_settings().features):
        raise HTTPException(status_code=404, detail="Feedback unavailable", headers=headers)
    try:
        context = _execution_context(
            user=user, session_id=correlation_id, conversation_id=mutation.conversation_id,
            request_id=correlation_id, correlation_id=correlation_id,
        )
        context.require_authenticated_user()
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Authentication required", headers=headers) from exc
    try:
        request = FeedbackMutation(**mutation.model_dump())
        receipt = await ResponseFeedbackMutation().execute(context=context, mutation=request)
    except FeedbackConflict as exc:
        raise HTTPException(status_code=409, detail="Feedback conflict", headers=headers) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Feedback denied", headers=headers) from exc
    except FeedbackUnavailable as exc:
        raise HTTPException(status_code=404, detail="Feedback source unavailable", headers=headers) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid feedback mutation", headers=headers) from exc
    except Exception as exc:
        logger.error("feedback_mutation_failed", extra={
            "event": "feedback_mutation_failed", "correlation_id": correlation_id,
            "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Feedback temporarily unavailable", headers=headers) from exc
    logger.info("feedback_mutation_committed", extra={
        "event": "feedback_mutation_committed", "correlation_id": correlation_id,
        "revision": receipt.revision,
    })
    return JSONResponse(status_code=200, content={
        "schema_version": 1,
        "committed": True,
        "receipt": {
            "idempotency_key": mutation.idempotency_key,
            "conversation_id": mutation.conversation_id,
            "assistant_message_id": mutation.assistant_message_id,
            "rating": receipt.rating,
            "revision": receipt.revision,
        },
    }, headers=headers)


@router.get("/chat/ag-ui/feedback/{conversation_id}/{assistant_message_id}")
async def get_ag_ui_response_feedback(
    conversation_id: str, assistant_message_id: str,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read current owner feedback; a historical mutation receipt is not state."""
    from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackTarget
    from ai_karen_engine.core.runtime.response_feedback_mutation import ResponseFeedbackMutation
    from ai_karen_engine.persistence.repositories.response_feedback_repository import FeedbackUnavailable

    correlation_id = str(uuid.uuid4())
    headers = {"Cache-Control": "private, no-store", "X-Correlation-Id": correlation_id}
    if not ResponseFeedbackMutation.mutations_enabled(get_runtime_settings().features):
        raise HTTPException(status_code=404, detail="Feedback unavailable", headers=headers)
    try:
        target = FeedbackTarget(conversation_id, assistant_message_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid feedback target", headers=headers) from exc
    try:
        context = _execution_context(
            user=user, session_id=correlation_id, conversation_id=conversation_id,
            request_id=correlation_id, correlation_id=correlation_id,
        )
        context.require_authenticated_user()
    except (PermissionError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Authentication required", headers=headers) from exc
    try:
        state = await ResponseFeedbackMutation().read_current(context=context, target=target)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Feedback denied", headers=headers) from exc
    except FeedbackUnavailable as exc:
        raise HTTPException(status_code=404, detail="Feedback source unavailable", headers=headers) from exc
    except Exception as exc:
        logger.error("feedback_read_failed", extra={
            "event": "feedback_read_failed", "correlation_id": correlation_id,
            "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Feedback temporarily unavailable", headers=headers) from exc
    return JSONResponse(status_code=200, content={
        "schema_version": 1,
        "conversation_id": conversation_id,
        "assistant_message_id": assistant_message_id,
        "rating": state.rating,
        "revision": state.revision,
    }, headers=headers)


@router.get("/chat/ag-ui/threads/{thread_id}/history")
async def get_ag_ui_owned_history(
    thread_id: str,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
    view: Literal["full", "text_continuation"] = "full",
):
    """Governed, non-executing completed-run replay from canonical storage.

    The text and runtime receipts come from the same owned conversation
    repository and attested run/message pair. No CopilotKit transcript store,
    graph execution, or provider is called by this endpoint.
    """
    features = get_runtime_settings().features
    if not (
        features.enable_ag_ui_bridge
        and getattr(features, "enable_ag_ui_durable_runs", False)
    ):
        raise HTTPException(status_code=404, detail="Governed history unavailable")
    try:
        thread = str(uuid.UUID(thread_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid conversation identity") from exc
    correlation_id = str(uuid.uuid4())
    context = _execution_context(
        user=user, session_id=thread, conversation_id=thread,
        request_id=correlation_id, correlation_id=correlation_id,
    )
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
        get_conversation_runtime_gateway, read_owned_history_evidence,
    )
    text_mode = view == "text_continuation"
    try:
        evidence = await read_owned_history_evidence(
            context,
            gateway=get_conversation_runtime_gateway(),
            ledger_factory=SqlChatRunRepository,
            text_mode=text_mode,
            include_activity=getattr(features, "enable_ag_ui_event_journal", False),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
    except Exception as exc:
        if isinstance(exc, RuntimeError) and str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Conversation unavailable") from exc
        logger.error("Governed history read failed", extra={
            "correlation_id": correlation_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="History temporarily unavailable") from exc
    try:
        history = project_owned_history(
            evidence.snapshot, attestations=evidence.attestations,
            observed_activity=evidence.observed_activity,
            text_continuation=text_mode,
        )
        history["recovery_run"] = evidence.recovery_run
        if text_mode:
            history.update({
                "history_window_has_older": evidence.window_has_older,
                "history_window_message_limit": 500,
            })
    except UnreplayableHistory as exc:
        # Keep the public response fail-closed and generic. An internal,
        # allow-listed reason code makes the reported 409 diagnosable without
        # logging conversation content, metadata, or database exceptions.
        reason_code = exc.safe_reason_code
        logger.warning(
            "governed_history_replay_rejected",
            extra={
                "correlation_id": correlation_id,
                "reason_code": reason_code,
                "failure_class": "governed_history_replay",
                "projection_view": view,
            },
        )
        # A truncated/oversized history is an incomplete backend projection;
        # an unsupported/unauthenticated projection is intentionally 409.
        status = (
            502 if reason_code in {"history_message_limit", "history_byte_limit"}
            else 409
        )
        raise HTTPException(
            status_code=status,
            detail="Complete governed replay is unavailable",
            headers={
                # This is a fixed, allow-listed classification from the
                # canonical projection owner, never user content or metadata.
                "X-Karen-History-Replay-Reason": reason_code,
                "X-Correlation-Id": correlation_id,
            },
        ) from exc
    except Exception as exc:
        logger.error("History attestation unavailable", extra={
            "correlation_id": correlation_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(
            status_code=503, detail="History verification unavailable",
        ) from exc
    return JSONResponse(
        status_code=200, content=history,
        headers={"Cache-Control": "private, no-store"},
    )


# The AG-UI SDK can send a JSON body without a Content-Type header.
# FastAPI then treats a model-typed body as raw bytes and Pydantic emits 422
# model_attributes_type even for valid JSON. Keep decoding at the thin ingress
# and leave all execution, ownership, and policy decisions unchanged.
AG_UI_MAX_REQUEST_BYTES = 262144


async def _parse_ag_ui_request(http_request: Request) -> AGUIRunRequest:
    """Bound and decode the AG-UI transport independently of media-type hints."""
    body = bytearray()
    async for chunk in http_request.stream():
        if len(body) + len(chunk) > AG_UI_MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="AG-UI request exceeds size limit")
        body.extend(chunk)
    if not body:
        raise HTTPException(status_code=422, detail="Invalid AG-UI request")
    try:
        return AGUIRunRequest.model_validate_json(bytes(body))
    except ValidationError as exc:
        # Pydantic exceptions can embed message contents and must not enter logs
        # or the public HTTP response.
        raise HTTPException(status_code=422, detail="Invalid AG-UI request") from None


@router.post("/chat/ag-ui")
async def stream_ag_ui_chat(
    http_request: Request,
    request: AGUIRunRequest = Depends(_parse_ag_ui_request),
    user: Dict[str, Any] = Depends(get_chat_execution_context),
):
    """AG-UI-compatible wire adapter; never a second chat execution path."""
    features = get_runtime_settings().features
    if not features.enable_ag_ui_bridge:
        raise HTTPException(status_code=404, detail="AG-UI bridge is disabled")
    # AG-UI may carry only a bounded resource lookup hint. Never trust the
    # client-supplied context, tools, or state as authorization.
    workspace_ref = request.forwardedProps.get("workspace_run_id")
    requested_provider = request.forwardedProps.get("preferred_llm_provider")
    requested_model = request.forwardedProps.get("preferred_model")
    selected_attachments = request.forwardedProps.get("attachment_references", [])
    requested_scope = request.forwardedProps.get("model_connection_scope", "shared")
    raw_credential_id = request.forwardedProps.get("personal_credential_id")
    model_selection: Optional[ChatRunModelSelection] = None
    # Only declared request hints are accepted. ChatRuntime remains responsible
    # for provider eligibility, permissions, model routing, and fallback.
    if (
        set(request.forwardedProps) - {
            "workspace_run_id", "preferred_llm_provider", "preferred_model",
            "attachment_references", "model_connection_scope", "personal_credential_id",
        }
        or type(requested_scope) is not str
        or requested_scope not in {"shared", "personal"}
        or (requested_scope == "shared" and "personal_credential_id" in request.forwardedProps)
        or (requested_scope == "personal" and type(raw_credential_id) is not str)
        or (workspace_ref is not None and (
            not isinstance(workspace_ref, str)
            or not 1 <= len(workspace_ref) <= 128
        ))
        or ((requested_provider is None) != (requested_model is None))
        or any(
            not isinstance(value, str)
            or not value.strip()
            or len(value) > limit
            for value, limit in (
                (requested_provider, 100),
                (requested_model, 200),
            )
            if value is not None
        )
    ):
        raise HTTPException(status_code=422, detail="Unsupported AG-UI request hints")
    try:
        selected_attachments = validate_draft_attachment_references(selected_attachments)
        if "model_connection_scope" in request.forwardedProps:
            if not isinstance(requested_provider, str) or not isinstance(requested_model, str):
                raise ValueError("explicit_model_connection_required")
            credential_id = None
            if requested_scope == "personal":
                credential_id = uuid.UUID(raw_credential_id)
                if str(credential_id) != raw_credential_id:
                    raise ValueError("invalid_credential_locator")
            model_selection = ChatRunModelSelection(
                requested_scope, requested_provider, requested_model, credential_id,
            )
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(
            status_code=422, detail="Invalid attachment references or model connection",
        ) from None
    if requested_scope == "shared" and (
        requested_provider is not None or requested_model is not None
    ):
        from ai_karen_engine.services.formatting.settings_manager import get_settings_manager

        user_roles = set(user.get("roles") or [])
        if (
            not (user_roles & {"admin", "super_admin"})
            and not bool(
                get_settings_manager().get_setting(
                    "llm_providers.allow_user_model_switching", True
                )
            )
        ):
            requested_provider = None
            requested_model = None
            model_selection = None
    # Reject ungoverned client-provided tools, shared state and context.
    if request.tools or request.state or request.context:
        raise HTTPException(
            status_code=422,
            detail="Client-supplied tools, state and context are not supported by Karen",
        )
    try:
        user_id, _tenant_id = _require_execution_identity(user)
        current_text = request.latest_user_message()
        durable_runs = getattr(features, "enable_ag_ui_durable_runs", False)
        submission_id = request.latest_user_submission_id() if durable_runs else None
        draft_revision = draft_revision_from_submission_id(submission_id)
        attachment_digest = draft_attachment_digest_from_submission_id(submission_id)
        if model_selection is not None and (
            not durable_runs or draft_revision is None
            or (model_selection.scope == "personal" and (
                attachment_digest is not None or selected_attachments or workspace_ref is not None
            ))
        ):
            raise ValueError("durable_model_connection_required")
        # Both reserved draft identity versions require durable admission.
        if not durable_runs and str(request.messages[-1].get("id", "")).startswith(("draft-v1-", "draft-v2-")):
            raise ValueError("durable_draft_submission_unavailable")
        if draft_revision is not None and attachment_digest is None and selected_attachments:
            raise ValueError("draft_attachment_submission_unavailable")
        # Do not admit new attached sends or v2 identities during source-only
        # rollout. Empty/omitted references cannot bypass the v2 boundary.
        if (selected_attachments or attachment_digest is not None) and not ag_ui_attachment_submission_enabled(features):
            raise HTTPException(status_code=404, detail="AG-UI attachment submission unavailable")
        correlation_id = http_request.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        response_id = str(uuid.uuid4())
        # Assistant-ui's canonical threadId is Karen's already-persisted
        # conversation UUID. Resolve its owner and actual runtime session
        # using the SAME runtime gateway as existing conversation ingress.
        # A foreign or missing thread must never silently create a new one.
        session_id = SecurityValidator.sanitize_session_id(request.threadId)
        conversation_id = None
        try:
            uuid.UUID(request.threadId)
        except (TypeError, ValueError):
            # Attachment-bound drafts must already belong to a persisted
            # conversation; never bootstrap one from an opaque session hint.
            if attachment_digest is not None or model_selection is not None:
                raise ValueError("durable_draft_conversation_required")
            # Historical opaque AG-UI session ids retain their existing path.
            pass
        else:
            from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
                get_conversation_runtime_gateway,
            )
            lookup_context = _execution_context(
                user=user,
                session_id=session_id,
                conversation_id=request.threadId,
                request_id=response_id,
                correlation_id=correlation_id,
            )
            try:
                owned = await get_conversation_runtime_gateway().get_owned_snapshot(
                    lookup_context, message_limit=0,
                )
            except PermissionError as exc:
                # Do not disclose the existence of another user's conversation.
                raise HTTPException(
                    status_code=404, detail="Conversation is unavailable",
                ) from exc
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid conversation identity",
                ) from exc
            except RuntimeError as exc:
                # Missing conversations and backend storage failures are not
                # interchangeable. Preserve fail-closed ownership checks while
                # surfacing infrastructure failure as a retryable condition.
                if str(exc) == "conversation_not_found":
                    raise HTTPException(
                        status_code=404, detail="Conversation is unavailable",
                    ) from exc
                raise HTTPException(
                    status_code=503, detail="Conversation lookup temporarily unavailable",
                ) from exc
            conversation_id = str(owned.conversation.id)
            session_id = SecurityValidator.sanitize_session_id(
                str(owned.conversation.session_id)
            )
        canonical_request = _stream_execution_request(
            request=ChatStreamRequest(
                message=current_text,
                attachment_references=selected_attachments,
                session_id=session_id,
                conversation_id=conversation_id,
                # The durable path binds planner idempotency to the original
                # submitted user message, not a regenerated SDK run ID.
                # Keep the historical key only for the legacy bridge.
                planner_idempotency_key=uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    (
                        f"ag-ui-submission-planner:{request.threadId}:{submission_id}"
                        if submission_id is not None else
                        f"ag-ui-planner:{request.threadId}:{request.runId}"
                    ),
                ),
                workspace_run_id=workspace_ref,
                preferred_llm_provider=requested_provider,
                preferred_model=requested_model,
                model_connection_scope=requested_scope,
            ),
            user=user,
            session_id=session_id,
            correlation_id=correlation_id,
            response_id=response_id,
        )
        if (
            (attachment_digest is not None or model_selection is not None)
            and canonical_request.messages[-1]["content"] != current_text
        ):
            # Do not admit one draft text and execute a transformed turn.
            raise ValueError("bound_draft_text_changed")
        if workspace_ref:
            canonical_request.metadata["verified_workspace_run"] = (
                await _verified_workspace_run_reference(run_id=workspace_ref, user=user)
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid AG-UI request") from exc

    # CK-07A: admission is durable, scoped, and must precede any model work.
    # The legacy bridge remains unchanged until operators enable the opt-in
    # feature following migration 43. SDK stop remains explicitly denied.
    run_lease: Optional[ChatRunLease] = None
    if durable_runs:
        try:
            run_lease = await get_chat_run_coordinator().admit(
                canonical_request.context, request.runId, submission_id=submission_id,
                **({"submitted_text": current_text} if draft_revision is not None else {}),
                **({"submitted_attachment_references": canonical_request.attachment_references}
                   if attachment_digest is not None else {}),
                **({"model_selection": model_selection} if model_selection is not None else {}),
            )
            canonical_request.runtime_run_lease = run_lease
        except PersonalModelAdmissionDenied as exc:
            raise HTTPException(
                status_code=403, detail="Selected model connection is unavailable or not authorized",
            ) from exc
        except DraftSubmissionConflict as exc:
            raise HTTPException(
                status_code=409, detail="Saved draft changed before execution admission",
            ) from exc
        except ChatRunConflict as exc:
            raise HTTPException(
                status_code=409, detail="Chat execution has already been admitted",
            ) from exc
        except Exception as exc:
            logger.error(
                "Durable chat run admission failed",
                extra={
                    "correlation_id": correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            raise HTTPException(
                status_code=503, detail="Chat run admission unavailable",
            ) from exc

    get_structured_logger().log_event(
        event="chat_stream_started",
        user_id=user_id,
        details={
            "endpoint": "/api/chat/ag-ui",
            "correlation_id": correlation_id,
            "response_id": response_id,
            # Caller-issued AG-UI run correlation is not a durable ledger ID.
            "ag_ui_transport_run_id": request.runId,
            "conversation_id": canonical_request.context.conversation_id,
            "transport": "ag-ui",
        },
    )
    return StreamingResponse(
        _ag_ui_sse(
            canonical_request,
            thread_id=request.threadId,
            run_id=request.runId,
            run_lease=run_lease,
        ),
        media_type="text/event-stream",
        headers={
            "X-Correlation-Id": correlation_id,
            "X-Response-Id": response_id,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )



@router.get("/chat/ag-ui/runs/{thread_id}/{run_id}/status")
async def get_ag_ui_chat_run_status(
    thread_id: str,
    run_id: str,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Read only an owned durable run's persisted state. Never reissue a stop."""
    return await _read_ag_ui_status(thread_id, run_id, user, by_submission=False)


async def _ag_ui_submission_status_principal(
    request: Request,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
    view: Optional[Literal["admission", "connection"]] = None,
) -> Dict[str, Any]:
    """Private connection recovery requires the original fresh session witness."""
    if view != "connection":
        return user
    principal = await get_chat_execution_context(request)
    # Preserve existing ordinary status auth and deny inconsistent identity
    # across the two canonical authentication observations.
    if _require_execution_identity(principal) != _require_execution_identity(user):
        raise HTTPException(status_code=403, detail="Authenticated identity changed")
    return principal


@router.get("/chat/ag-ui/submissions/{thread_id}/{submission_id}/status")
async def get_ag_ui_chat_submission_status(
    thread_id: str,
    submission_id: str,
    user: Dict[str, Any] = Depends(_ag_ui_submission_status_principal),
    view: Optional[Literal["admission", "connection"]] = None,
):
    """Observe the exact original submission without starting another execution."""
    if view == "connection":
        return await _read_ag_ui_submission_connection(thread_id, submission_id, user)
    return await _read_ag_ui_status(
        thread_id, submission_id, user, by_submission=True,
        observe_absence=view == "admission",
    )


async def _read_ag_ui_submission_connection(
    thread_id: str, submission_id: str, user: Dict[str, Any],
) -> JSONResponse:
    features = get_runtime_settings().features
    if not features.enable_ag_ui_bridge or not getattr(features, "enable_ag_ui_durable_runs", False):
        raise HTTPException(status_code=404, detail="Connection recovery unavailable")
    try:
        thread = str(uuid.UUID(thread_id))
        revision = draft_revision_from_submission_id(submission_id)
        if revision is None:
            raise ValueError("invalid draft identity")
        digest = draft_attachment_digest_from_submission_id(submission_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid draft identity") from exc
    request_id = str(uuid.uuid4())
    context = _execution_context(
        user=user, session_id=thread, conversation_id=thread,
        request_id=request_id, correlation_id=request_id,
    )
    try:
        receipt = await get_chat_run_coordinator().read_submission_model_connection(
            context, submission_id=submission_id,
        )
        source = receipt["binding_source"]
        source_id = receipt["source_submission_id"]
        selection = receipt["model_connection_selection"]
        check = receipt["connection_check"]
        if (
            source not in {"admitted", "prepared_retry", "not_admitted"}
            or (source == "admitted" and source_id != submission_id)
            or (source == "prepared_retry" and (
                draft_revision_from_submission_id(source_id) != revision - 1
                or draft_attachment_digest_from_submission_id(source_id) != digest
            ))
            or (source == "not_admitted" and (source_id is not None or selection is not None))
            or (selection is not None and type(selection) is not ChatRunModelSelection)
            or (selection is not None and selection.scope == "personal" and digest is not None)
            or check not in (
                {"current_consent", "unavailable"}
                if selection is not None and selection.scope == "personal"
                else {"not_applicable"}
            )
        ):
            raise RuntimeError("invalid_connection_recovery_receipt")
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Connection recovery unavailable") from exc
    except Exception as exc:
        if isinstance(exc, RuntimeError) and str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Connection recovery unavailable") from exc
        logger.error("Connection recovery unavailable", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Connection recovery unavailable") from exc
    return JSONResponse(content={
        "submissionId": submission_id,
        "binding_source": source, "source_submission_id": source_id,
        "model_connection_selection": None if selection is None else json.loads(selection.to_json()),
        "connection_check": check,
    }, headers={"Cache-Control": "private, no-store"})


async def _read_ag_ui_status(
    thread_id: str, identity: str, user: Dict[str, Any], *, by_submission: bool,
    observe_absence: bool = False,
):
    features = get_runtime_settings().features
    if (
        not features.enable_ag_ui_bridge
        or not getattr(features, "enable_ag_ui_durable_runs", False)
    ):
        raise HTTPException(status_code=404, detail="Run status unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identity):
        raise HTTPException(status_code=422, detail="Invalid run identity")
    if observe_absence:
        try:
            if not by_submission or draft_revision_from_submission_id(identity) is None:
                raise ValueError("invalid draft identity")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid run identity") from exc
    try:
        thread = str(uuid.UUID(thread_id))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid conversation identity") from exc
    request_id = str(uuid.uuid4())
    context = _execution_context(
        user=user, session_id=thread, conversation_id=thread,
        request_id=request_id, correlation_id=request_id,
    )
    try:
        coordinator = get_chat_run_coordinator()
        result = (
            await coordinator.read_submission_status(context, submission_id=identity)
            if by_submission else await coordinator.read_status(context, run_id=identity)
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
        logger.error("Chat run status unavailable", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Chat run status unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid run identity") from exc
    if result is None:
        if observe_absence:
            # Only an authorized exact ledger read may attest absence.
            # This is not a lease, retry grant or guarantee against a race.
            return JSONResponse(
                content={"submissionId": identity, "status": "not_admitted"},
                headers={"Cache-Control": "private, no-store"},
            )
        raise HTTPException(status_code=404, detail="Chat run unavailable")
    if (
        not isinstance(result, dict)
        or result.get("status") not in {
            "running", "cancelling", "cancelled", "completed",
            "failed", "orphaned", "interrupted",
        }
        or type(result.get("cancel_requested")) is not bool
        or type(result.get("cancellation_confirmed")) is not bool
        or (result["cancellation_confirmed"] and (
            result["status"] != "cancelled" or not result["cancel_requested"]
        ))
    ):
        raise HTTPException(status_code=503, detail="Chat run status unavailable")
    # Publish only the fixed observation fields, never internal ledger data.
    public: Dict[str, Any] = {
        "status": result["status"],
        "cancel_requested": result["cancel_requested"],
        "cancellation_confirmed": result["cancellation_confirmed"],
    }
    if by_submission:
        run_id = result.get("runId")
        if (
            not isinstance(run_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id)
            or result.get("submissionId") != identity
        ):
            raise HTTPException(status_code=503, detail="Chat run status unavailable")
        public.update({"runId": run_id, "submissionId": identity})
    return JSONResponse(
        content=public,
        headers={"Cache-Control": "private, no-store"},
    )


class AGUIDraftRetryRequest(BaseModel):
    """Explicit retry preparation; this request cannot start a model run."""

    model_config = ConfigDict(extra="forbid", strict=True)
    submitted_text: StrictStr = Field(min_length=1, max_length=10000)
    attachment_references: list[dict[StrictStr, StrictStr]] = Field(max_length=12)

    @field_validator("attachment_references")
    @classmethod
    def validate_references(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return validate_draft_attachment_references(value)


async def _ag_ui_draft_retry(
    thread_id: str, submission_id: str, user: Dict[str, Any],
    payload: Optional[AGUIDraftRetryRequest],
) -> JSONResponse:
    features = get_runtime_settings().features
    if not features.enable_ag_ui_bridge or not getattr(features, "enable_ag_ui_durable_runs", False):
        raise HTTPException(status_code=404, detail="Draft retry unavailable")
    try:
        thread = str(uuid.UUID(thread_id))
        revision = draft_revision_from_submission_id(submission_id)
        if revision is None or revision >= 9007199254740990:
            raise ValueError("invalid_draft_retry_identity")
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid draft retry identity") from exc
    # Preserve authenticated read-only observation of historical runs even
    # when attached execution is disabled; deny new attached retry mutation.
    if payload is not None and (
        draft_attachment_digest_from_submission_id(submission_id) is not None
        or payload.attachment_references
    ) and not ag_ui_attachment_submission_enabled(features):
        raise HTTPException(status_code=404, detail="Draft retry unavailable")
    request_id = str(uuid.uuid4())
    context = _execution_context(
        user=user, session_id=thread, conversation_id=thread,
        request_id=request_id, correlation_id=request_id,
    )
    try:
        coordinator = get_chat_run_coordinator()
        if payload is None:
            result = await coordinator.read_failed_draft_revision(
                context, submission_id=submission_id,
            )
        else:
            result = await coordinator.advance_failed_draft_revision(
                context, submission_id=submission_id,
                submitted_text=payload.submitted_text,
                attachment_references=payload.attachment_references,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Draft retry unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid draft retry request") from exc
    except Exception as exc:
        if isinstance(exc, RuntimeError) and str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Draft retry unavailable") from exc
        logger.error("Draft retry unavailable", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Draft retry unavailable") from exc
    if payload is None:
        if (
            not isinstance(result, dict)
            or set(result) != {"eligible", "prepared_revision", "prepared_current"}
            or type(result["eligible"]) is not bool
            or type(result["prepared_current"]) is not bool
            or (result["prepared_revision"] is not None and (
                type(result["prepared_revision"]) is not int
                or result["prepared_revision"] != revision + 1
            ))
            or (result["eligible"] and result["prepared_revision"] is not None)
            or (result["prepared_current"] and result["prepared_revision"] is None)
        ):
            raise HTTPException(status_code=503, detail="Invalid draft retry receipt")
        public = result
    else:
        if result is None:
            raise HTTPException(status_code=409, detail="Draft retry is no longer eligible")
        if type(result) is not int or result != revision + 1:
            raise HTTPException(status_code=503, detail="Invalid draft retry receipt")
        public = {"revision": result}
    return JSONResponse(
        content={"submission_id": submission_id, **public},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/chat/ag-ui/draft-retry/{thread_id}/{submission_id}")
async def get_ag_ui_draft_retry(
    thread_id: str, submission_id: str,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Observe an owned retained draft, without advancing or executing it."""
    return await _ag_ui_draft_retry(thread_id, submission_id, user, None)


@router.post("/chat/ag-ui/draft-retry/{thread_id}/{submission_id}")
async def post_ag_ui_draft_retry(
    thread_id: str, submission_id: str, payload: AGUIDraftRetryRequest,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Prepare exactly one new draft revision; execution remains separate."""
    return await _ag_ui_draft_retry(thread_id, submission_id, user, payload)


@router.post("/chat/ag-ui/runs/{thread_id}/{run_id}/cancel")
async def cancel_ag_ui_chat_run(
    thread_id: str,
    run_id: str,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Request exactly one owner-scoped run stop; the worker confirms outcome.

    The SDK thread ID is NOT a bearer capability. The Runtime coordinator
    revalidates the authenticated principal, conversation ownership, and
    canonical PostgreSQL principal-scoped row before signaling anything.
    """
    features = get_runtime_settings().features
    if (
        not features.enable_ag_ui_bridge
        or not getattr(features, "enable_ag_ui_durable_runs", False)
    ):
        raise HTTPException(status_code=404, detail="Run cancellation unavailable")

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
        raise HTTPException(status_code=422, detail="Invalid run identity")
    try:
        thread = str(uuid.UUID(thread_id))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid conversation identity") from exc
    request_id = str(uuid.uuid4())
    context = _execution_context(
        user=user,
        session_id=thread,
        conversation_id=thread,
        request_id=request_id,
        correlation_id=request_id,
    )
    try:
        status = await get_chat_run_coordinator().request_cancel(
            context, run_id=run_id,
        )
    except PermissionError as exc:
        # Foreign and absent run IDs must be indistinguishable.
        raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
    except RuntimeError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail="Chat run unavailable") from exc
        logger.error("Chat run cancellation unavailable", extra={
            "correlation_id": request_id, "error_type": type(exc).__name__,
        })
        raise HTTPException(status_code=503, detail="Chat cancellation unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid run identity") from exc

    if status is None:
        raise HTTPException(status_code=404, detail="Chat run unavailable")

    get_structured_logger().log_event(
        event="chat_run_cancel_decision",
        user_id=context.user_id,
        details={
            "tenant_id": context.tenant_id,
            "conversation_id": thread,
            "transport_run_id": run_id,
            "request_id": request_id,
            "status": status,
        },
    )
    if status == "cancelling":
        # This is an accepted intent, NOT proof the model has stopped.
        return JSONResponse(
            status_code=202,
            content={"status": "cancelling", "cancel_requested": True,
                     "cancellation_confirmed": False},
            headers={"Cache-Control": "private, no-store"},
        )
    if status == "cancelled":
        return JSONResponse(
            status_code=200,
            content={"status": "cancelled", "cancel_requested": True,
                     "cancellation_confirmed": True},
            headers={"Cache-Control": "private, no-store"},
        )
    # Completed/failed/orphaned cannot be retrospectively reported as stopped.
    return JSONResponse(
        status_code=409,
        content={"detail": "This chat run is no longer cancellable"},
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/chat/approvals/{approval_id}/resume")
async def resume_approved_chat(
    approval_id: str,
    http_request: Request,
    user: Dict[str, Any] = Depends(get_chat_execution_context),
):
    """Resume an approved request through the canonical streaming runtime."""
    correlation_id = http_request.headers.get("X-Correlation-Id", str(uuid.uuid4()))
    response_id = str(uuid.uuid4())
    principal = UserData.ensure(user)

    try:
        runtime_request = await get_approval_service().build_resume_request(
            approval_id,
            user=principal,
            request_id=response_id,
            correlation_id=correlation_id,
            fresh_permissions=list(user.get("permissions") or []),
            stream=True,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Approval not found") from exc
    except ApprovalScopeError as exc:
        raise HTTPException(status_code=403, detail="Approval scope denied") from exc
    except ApprovalStateError as exc:
        raise HTTPException(status_code=409, detail="Approval cannot be resumed") from exc

    return StreamingResponse(
        _sse(runtime_request),
        media_type="text/event-stream",
        headers={
            "X-Correlation-Id": correlation_id,
            "X-Response-Id": response_id,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.get("/models")
async def get_available_models(
    http_request: Request,
    user: Dict[str, Any] = Depends(bypass_user_context_func),
):
    """Delegate user-scoped model discovery to the canonical runtime orchestrator."""
    correlation_id = http_request.headers.get("X-Correlation-Id", str(uuid.uuid4()))
    structured_logger = get_structured_logger()

    try:
        user_id, _ = _require_execution_identity(user)
        orchestrator = await get_chat_runtime().get_orchestrator()
        get_models = getattr(orchestrator, "get_available_models", None)
        if not callable(get_models):
            raise HTTPException(status_code=501, detail="Model listing not supported")

        models = await get_models(user_context=user)
        structured_logger.log_event(
            event="chat_models_listed",
            user_id=user_id,
            details={"correlation_id": correlation_id, "count": len(models)},
        )
        return {"models": models, "count": len(models)}

    except HTTPException:
        raise
    except Exception as exc:
        structured_logger.log_error(
            error="Unable to list available models",
            endpoint="/api/models",
            user_id=str(user.get("user_id") or "unknown"),
            correlation_id=correlation_id,
            context="model_listing_error",
        )
        raise HTTPException(status_code=500, detail="Unable to list available models") from exc


# Keep the Card Studio transport adjacent to the canonical chat ingress.
# This is only route registration; runtime policy and repository own execution.
from ai_karen_engine.api_routes.chat.card_studio import router as card_studio_router

router.include_router(card_studio_router)
