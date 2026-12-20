"""Tenant- and owner-fenced persistence for in-flight ChatRuntime executions.

No messages or provider content live here. A CopilotKit transport runId is
untrusted correlation, never a globally authorized task identifier.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.core.runtime.automation_receipt_contract import (
    STANDALONE_TASK_EVENT_VALIDATORS,
    standalone_task_display_event,
)
from ai_karen_engine.core.runtime.presentation_contract import (
    contains_revocable_code_artifact,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.config.runtime import get_runtime_settings
from ai_karen_engine.utils.model_identity import is_valid_model_id
from ai_karen_engine.persistence.repositories.communications_inbox_repository import (
    CommunicationsInboxRepository,
)

logger = logging.getLogger(__name__)

_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_EVENT_TYPES = frozenset({
    "RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
    "TEXT_MESSAGE_END", "ACTIVITY_SNAPSHOT", "TOOL_CALL_START",
    "TOOL_CALL_END", "SUBAGENT_STARTED", "SUBAGENT_FINISHED",
    "SUBAGENT_ERROR", "CUSTOM", "RUN_ERROR", "RUN_FINISHED",
})
_MAX_EVENT_BYTES = 32768
_MAX_EVENTS_PER_RUN = 2048
_MAX_JOURNAL_BYTES = 8 * 1024 * 1024
_MAX_EVENT_READ = 100

# Shared exact transcript binding for the scoped ledger alias r. Payload
# digest recomputation remains with the existing transcript/replay verifier.
_COMMITTED_TRANSCRIPT_EXISTS = """
    EXISTS (
        SELECT 1 FROM conversations c
        JOIN messages u
          ON u.conversation_id = c.conversation_id
         AND u.message_id::text = r.user_message_id::text
         AND u.role = 'user'
        JOIN messages a
          ON a.conversation_id = c.conversation_id
         AND a.message_id::text = r.assistant_message_id::text
         AND a.role = 'assistant'
        WHERE c.conversation_id = r.conversation_id
          AND c.tenant_id = r.tenant_id
          AND c.user_id = r.user_id
          AND r.user_message_id IS NOT NULL
          AND r.assistant_message_id IS NOT NULL
          AND r.assistant_message_digest ~ '^[0-9a-f]{64}$'
          AND u.message_metadata::jsonb ->> 'request_id' = r.request_id
          AND a.message_metadata::jsonb ->> 'request_id' = r.request_id
    )
"""


@dataclass(frozen=True)
class ChatRunModelSelection:
    """Exact requested connection locator, never a credential grant or secret."""

    scope: str
    provider: str
    model: str
    credential_id: Optional[uuid.UUID] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.scope) is not str or self.scope not in {"shared", "personal"}
            or type(self.provider) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}", self.provider) is None
            or self.provider.casefold() == "auto"
            or not is_valid_model_id(self.model)
            or self.model.casefold() == "auto"
            or (self.scope == "shared" and self.credential_id is not None)
            or (self.scope == "personal" and (
                type(self.credential_id) is not uuid.UUID or self.credential_id.int == 0
            ))
        ):
            raise ValueError("invalid_chat_run_model_selection")

    def to_json(self) -> str:
        return json.dumps({
            "scope": self.scope, "provider": self.provider, "model": self.model,
            "credential_id": str(self.credential_id) if self.credential_id is not None else None,
        })


@dataclass(frozen=True)
class ChatRunLease:
    """Server-generated execution/lease identity scoped to one authenticated run."""

    execution_id: str
    lease_token: str
    tenant_id: str
    user_id: str
    conversation_id: str
    transport_run_id: str
    request_id: str
    correlation_id: str
    submission_id: Optional[str] = None
    model_selection: Optional[ChatRunModelSelection] = field(default=None, repr=False)


def draft_revision_from_submission_id(submission_id: Optional[str]) -> Optional[int]:
    """Recognize the reserved original-draft identity; no client authority."""
    if submission_id is None or not submission_id.startswith(("draft-v1-", "draft-v2-")):
        return None
    pattern = (
        r"draft-v2-([1-9][0-9]{0,15})-[a-f0-9]{64}"
        if submission_id.startswith("draft-v2-")
        else r"draft-v1-([1-9][0-9]{0,15})"
    )
    match = re.fullmatch(pattern, submission_id)
    if match is None or int(match[1]) > 9007199254740990:
        raise ValueError("invalid_draft_submission_identity")
    return int(match[1])


def draft_attachment_digest_from_submission_id(submission_id: Optional[str]) -> Optional[str]:
    """Read the durable v2 selection digest; it grants no content permission."""
    if submission_id is None or not submission_id.startswith("draft-v2-"):
        return None
    draft_revision_from_submission_id(submission_id)
    return submission_id.rsplit("-", 1)[1]


def _retry_draft_revision(submission_id: str) -> int:
    if not isinstance(submission_id, str):
        raise ValueError("invalid_draft_retry_identity")
    revision = draft_revision_from_submission_id(submission_id)
    if revision is None or revision >= 9007199254740990:
        raise ValueError("invalid_draft_retry_identity")
    return revision


# Shared predicates for observation and mutation. Only the transaction
# performing the CAS can authorize the revision advance.
_DRAFT_RETRY_TERMINAL = """
    status IN ('failed', 'cancelled')
    AND terminal_at IS NOT NULL
    AND lease_token IS NULL AND lease_expires_at IS NULL
    AND user_message_id IS NULL AND assistant_message_id IS NULL
    AND assistant_message_digest IS NULL
"""
_DRAFT_RETRY_NO_UNRESOLVED = """
    NOT EXISTS (
        SELECT 1 FROM public.runtime_chat_runs r
        WHERE r.tenant_id = d.tenant_id AND r.user_id = d.user_id
          AND r.conversation_id = d.conversation_id
          AND r.status IN ('running', 'cancelling', 'orphaned')
    )
"""


class DraftSubmissionConflict(Exception):
    """The original owned draft no longer matches the submitted turn."""


def _uuid(value: str) -> str:
    return str(uuid.UUID(str(value)))


class SqlChatRunRepository:
    """Single PostgreSQL owner for durable chat-run admission and fencing.

    Every operation sets tenant and user PostgreSQL RLS context. The database
    mutation additionally matches both identities and the execution lease.
    """

    @staticmethod
    def _lease_seconds() -> int:
        return get_runtime_settings().timeouts.chat_run_lease_seconds

    @staticmethod
    def _attention_enabled() -> bool:
        return get_runtime_settings().features.enable_communications_terminal_producer

    @staticmethod
    async def _reconcile_attention(
        *, tenant_id: str, user_id: str, conversation_id: str,
    ) -> None:
        """Post-commit projection failure never changes the runtime result."""
        try:
            count = await CommunicationsInboxRepository().reconcile_pending(
                tenant_id=tenant_id, user_id=user_id, conversation_id=conversation_id,
            )
            logger.info("communications.terminal_projection_committed", extra={
                "tenant_id": tenant_id, "user_id": user_id,
                "conversation_id": conversation_id, "admitted_count": count,
            })
        except Exception as exc:
            logger.warning("communications.terminal_projection_pending", extra={
                "tenant_id": tenant_id, "user_id": user_id,
                "conversation_id": conversation_id, "error_type": type(exc).__name__,
            })

    async def admit(
        self,
        *,
        tenant_id: str,
        user_id: str,
        conversation_id: str,
        transport_run_id: str,
        request_id: str,
        correlation_id: str,
        submission_id: Optional[str] = None,
        submitted_text: Optional[str] = None,
        submitted_attachment_references: Optional[list[dict[str, str]]] = None,
        model_selection: Optional[ChatRunModelSelection] = None,
    ) -> Optional[ChatRunLease]:
        if submission_id is not None and (
            not isinstance(submission_id, str) or not _RUN_ID_PATTERN.fullmatch(submission_id)
        ):
            raise ValueError("invalid_chat_submission_id")
        draft_revision = draft_revision_from_submission_id(submission_id)
        attachment_digest = draft_attachment_digest_from_submission_id(submission_id)
        if model_selection is not None and (
            type(model_selection) is not ChatRunModelSelection
            or draft_revision is None
            or (model_selection.scope == "personal" and attachment_digest is not None)
        ):
            raise ValueError("invalid_chat_run_model_selection")
        selection_json = model_selection.to_json() if model_selection is not None else None
        from ai_karen_engine.services.database.repositories.conversation_repository import (
            draft_attachment_selection_digest,
            validate_draft_attachment_references,
        )
        selected = validate_draft_attachment_references(
            [] if submitted_attachment_references is None else submitted_attachment_references
        )
        if (
            (attachment_digest is None and selected)
            or (attachment_digest is not None and (
                not selected or draft_attachment_selection_digest(selected) != attachment_digest
            ))
        ):
            raise DraftSubmissionConflict("composer_draft_submission_conflict")
        if draft_revision is not None and (
            not isinstance(submitted_text, str) or not submitted_text.strip()
            or len(submitted_text) > 10000
        ):
            raise ValueError("invalid_draft_submission_text")
        if not _RUN_ID_PATTERN.fullmatch(transport_run_id):
            raise ValueError("invalid_transport_run_id")
        if not request_id or not correlation_id:
            raise ValueError("missing_runtime_request_identity")
        tenant = _uuid(tenant_id)
        user = _uuid(user_id)
        conversation = _uuid(conversation_id)
        execution = str(uuid.uuid4())
        token = str(uuid.uuid4())
        attention_enabled = self._attention_enabled()
        marker = (
            ", communications_attention_eligible_at = CASE "
            "WHEN communications_attention_conversation_id IS NOT NULL THEN NOW() ELSE NULL END"
            if attention_enabled else ""
        )
        attention_column = ", communications_attention_conversation_id" if attention_enabled else ""
        attention_value = ", CAST(:conversation AS uuid)" if attention_enabled else ""
        async with async_transaction_scope(tenant, user_id=user) as session:
            # Never silently run without the admission constraints during a
            # rolling upgrade or failed migration. No runtime schema writes.
            readiness = await session.execute(text("""
                SELECT COUNT(*) = 3
                FROM pg_catalog.pg_index
                WHERE indrelid = to_regclass('public.runtime_chat_runs')
                  AND indexrelid IN (
                    to_regclass('public.uq_runtime_chat_run_scoped_transport'),
                    to_regclass('public.runtime_chat_runs_unresolved_idx'),
                    to_regclass('public.runtime_chat_runs_submission_idx')
                  )
                  AND indisunique AND indisvalid AND indisready AND indislive
            """), {})
            if readiness.scalar_one_or_none() is not True:
                raise RuntimeError("chat_run_admission_schema_unavailable")
            # Reconcile expired leases only in the requested conversation.
            # The unresolved-run unique index retains the fence when a lease
            # becomes orphaned. A fresh transport/submission ID cannot bypass
            # uncertainty, even during a concurrent stop or expiry transition.
            await session.execute(
                text(
                    f"""
                    UPDATE public.runtime_chat_runs
                    SET status = 'orphaned', terminal_at = NOW(),
                        lease_token = NULL, lease_expires_at = NULL,
                        terminal_error_code = 'CHAT_RUN_LEASE_EXPIRED',
                        updated_at = NOW(){marker}
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND status IN ('running', 'cancelling')
                      AND lease_expires_at <= NOW()
                    """
                ),
                {"tenant": tenant, "owner": user, "conversation": conversation},
            )
            result = await session.execute(
                text(
                    f"""
                    INSERT INTO public.runtime_chat_runs (
                        execution_id, tenant_id, user_id, conversation_id,
                        transport_run_id, request_id, correlation_id, submission_id,
                        status, lease_token, lease_expires_at,
                        model_connection_selection{attention_column}
                    )
                    VALUES (
                        CAST(:execution AS uuid), CAST(:tenant AS uuid),
                        CAST(:owner AS uuid), CAST(:conversation AS uuid),
                        :run_id, :request_id, :correlation_id, :submission_id,
                        'running', CAST(:token AS uuid),
                        NOW() + make_interval(secs => :ttl),
                        CAST(:model_selection AS jsonb){attention_value}
                    )
                    -- Transport replay, submission replay and a live
                    -- or unresolved conversation execution prevents admission.
                    ON CONFLICT DO NOTHING
                    RETURNING execution_id
                    """
                ),
                {
                    "execution": execution,
                    "tenant": tenant,
                    "owner": user,
                    "conversation": conversation,
                    "run_id": transport_run_id,
                    "submission_id": submission_id,
                    "request_id": request_id,
                    "correlation_id": correlation_id,
                    "token": token,
                    "ttl": self._lease_seconds(),
                    "model_selection": selection_json,
                },
            )
            admitted = result.scalar_one_or_none() is not None
            if admitted and draft_revision is not None:
                # Keep the original text durable until transcript completion.
                # Failure raises inside this transaction, rolling back admission.
                from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
                    PostgresConversationRepository,
                )
                if not await PostgresConversationRepository.lock_matching_submission_draft(
                    session, tenant_id=tenant, user_id=user,
                    conversation_id=conversation, revision=draft_revision,
                    submitted_text=submitted_text,
                    **({"attachment_references": selected} if selected else {}),
                ):
                    raise DraftSubmissionConflict("composer_draft_submission_conflict")
                # Compare after locking the exact retained draft. Retry
                # preparation must commit before this revision can match.
                compatible = await session.execute(text("""
                    SELECT NOT EXISTS (
                        SELECT 1 FROM public.runtime_chat_runs predecessor
                        WHERE predecessor.tenant_id = CAST(:tenant AS uuid)
                          AND predecessor.user_id = CAST(:owner AS uuid)
                          AND predecessor.conversation_id = CAST(:conversation AS uuid)
                          AND predecessor.retry_prepared_revision = :revision
                          AND predecessor.model_connection_selection IS DISTINCT FROM
                              CAST(:model_selection AS jsonb)
                    )
                """), {
                    "tenant": tenant, "owner": user, "conversation": conversation,
                    "revision": draft_revision, "model_selection": selection_json,
                })
                if compatible.scalar_one_or_none() is not True:
                    raise DraftSubmissionConflict("composer_draft_model_selection_conflict")
        if attention_enabled and not admitted:
            await self._reconcile_attention(
                tenant_id=tenant, user_id=user, conversation_id=conversation,
            )
        if not admitted:
            return None
        return ChatRunLease(
            execution_id=execution,
            lease_token=token,
            tenant_id=tenant,
            user_id=user,
            conversation_id=conversation,
            transport_run_id=transport_run_id,
            request_id=request_id,
            correlation_id=correlation_id,
            submission_id=submission_id,
            model_selection=model_selection,
        )

    async def renew(self, lease: ChatRunLease) -> bool:
        """CAS heartbeat: a lost/expired lease can never regain ownership."""
        async with async_transaction_scope(lease.tenant_id, user_id=lease.user_id) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.runtime_chat_runs
                    SET lease_expires_at = NOW() + make_interval(secs => :ttl),
                        updated_at = NOW()
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND lease_token = CAST(:token AS uuid)
                      AND lease_expires_at > NOW()
                      AND status = 'running'
                      AND cancel_requested_at IS NULL
                    RETURNING execution_id
                    """
                ),
                self._scope(lease, ttl=self._lease_seconds()),
            )
            return result.scalar_one_or_none() is not None

    async def lock_active_lease(self, lease: ChatRunLease, *, db_session: AsyncSession) -> bool:
        """Hold the original active lease against Stop and reclaim until commit."""
        if not db_session.in_transaction():
            return False
        scope = self._scope(
            lease, run_id=lease.transport_run_id, request_id=lease.request_id,
            correlation_id=lease.correlation_id, submission_id=lease.submission_id,
        )
        # Check again after acquisition: wall-clock expiry can occur while
        # waiting for a conflicting writer, even without a row update.
        predicate = """
            WHERE execution_id = CAST(:execution AS uuid)
              AND tenant_id = CAST(:tenant AS uuid)
              AND user_id = CAST(:owner AS uuid)
              AND conversation_id = CAST(:conversation AS uuid)
              AND transport_run_id = :run_id
              AND request_id = :request_id
              AND correlation_id = :correlation_id
              AND submission_id IS NOT DISTINCT FROM CAST(:submission_id AS text)
              AND lease_token = CAST(:token AS uuid)
              AND status = 'running' AND cancel_requested_at IS NULL
              AND lease_expires_at > clock_timestamp()
        """
        locked = await db_session.execute(text(
            "SELECT 1 FROM public.runtime_chat_runs " + predicate + " FOR UPDATE"
        ), scope)
        if locked.scalar_one_or_none() is None:
            return False
        fresh = await db_session.execute(text(
            "SELECT 1 FROM public.runtime_chat_runs " + predicate
        ), scope)
        return fresh.scalar_one_or_none() is not None

    async def finish(
        self,
        lease: ChatRunLease,
        *,
        status: str,
        error_code: Optional[str] = None,
    ) -> bool:
        """Exactly one fenced terminal transition, before signaling success."""
        # A successful durable run can only be written by the canonical
        # conversation repository IN THE SAME transaction as both messages.
        if status == "completed":
            raise ValueError("chat_run_completion_requires_atomic_transcript_commit")
        if status not in {"failed", "cancelled"}:
            raise ValueError("invalid_chat_run_terminal_status")
        if error_code is not None and (
            len(error_code) > 64
            or re.fullmatch(r"[A-Z0-9_]+", error_code) is None
        ):
            raise ValueError("invalid_chat_run_error_code")
        attention_enabled = self._attention_enabled()
        marker = (
            ", communications_attention_eligible_at = CASE "
            "WHEN communications_attention_conversation_id IS NOT NULL THEN NOW() ELSE NULL END"
            if attention_enabled and status == "failed" else ""
        )
        async with async_transaction_scope(lease.tenant_id, user_id=lease.user_id) as session:
            result = await session.execute(
                text(
                    f"""
                    UPDATE public.runtime_chat_runs
                    SET status = :status, terminal_at = NOW(), updated_at = NOW(),
                        terminal_error_code = :error_code,
                        lease_token = NULL, lease_expires_at = NULL{marker}
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND lease_token = CAST(:token AS uuid)
                      AND lease_expires_at > NOW()
                      AND (
                          (:status = 'cancelled' AND status IN ('running', 'cancelling'))
                          OR (:status != 'cancelled' AND status = 'running'
                              AND cancel_requested_at IS NULL)
                      )
                    RETURNING execution_id
                    """
                ),
                self._scope(lease, status=status, error_code=error_code),
            )
            transitioned = result.scalar_one_or_none() is not None
        if attention_enabled:
            await self._reconcile_attention(
                tenant_id=lease.tenant_id, user_id=lease.user_id,
                conversation_id=lease.conversation_id,
            )
        return transitioned

    async def committed_turn(
        self,
        lease: ChatRunLease,
        *,
        user_message_id: str,
        assistant_message_id: str,
        expected_assistant_digest: str | None = None,
        db_session: AsyncSession | None = None,
    ) -> bool:
        """Read-only proof that the completed run and BOTH messages committed.

        A terminal receipt is not inferred from a model COMPLETE chunk. The
        repository must have atomically committed the scoped run and the two
        idempotent canonical transcript messages. Reconciliation supplies the
        digest of the locked assistant row and its already-scoped transaction;
        no second authorization or storage snapshot is opened in that case.
        """
        try:
            user_message = _uuid(user_message_id)
            assistant_message = _uuid(assistant_message_id)
        except (TypeError, ValueError, AttributeError):
            return False
        if expected_assistant_digest is not None and (
            not isinstance(expected_assistant_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_assistant_digest) is None
        ):
            return False
        if db_session is not None and expected_assistant_digest is None:
            return False

        async def observe(session: AsyncSession) -> bool:
            result = await session.execute(
                text(f"""
                    SELECT 1
                    FROM public.runtime_chat_runs r
                    WHERE r.execution_id = CAST(:execution AS uuid)
                      AND r.tenant_id = CAST(:tenant AS uuid)
                      AND r.user_id = CAST(:owner AS uuid)
                      AND r.conversation_id = CAST(:conversation AS uuid)
                      AND r.transport_run_id = :transport_run_id
                      AND r.request_id = :request_id
                      AND r.correlation_id = :correlation_id
                      AND r.status = 'completed'
                      AND r.terminal_at IS NOT NULL
                      AND r.user_message_id = CAST(:user_message AS uuid)
                      AND r.assistant_message_id = CAST(:assistant_message AS uuid)
                      AND (CAST(:expected_digest AS text) IS NULL
                           OR r.assistant_message_digest = CAST(:expected_digest AS text))
                      AND {_COMMITTED_TRANSCRIPT_EXISTS}
                    LIMIT 1
                """),
                {
                    **self._scope(lease),
                    "transport_run_id": lease.transport_run_id,
                    "request_id": lease.request_id,
                    "correlation_id": lease.correlation_id,
                    "user_message": user_message,
                    "assistant_message": assistant_message,
                    "expected_digest": expected_assistant_digest,
                },
            )
            return result.scalar_one_or_none() is not None

        if db_session is not None:
            return await observe(db_session)
        async with async_transaction_scope(
            lease.tenant_id, user_id=lease.user_id,
        ) as session:
            return await observe(session)

    async def append_projected_event(
        self, lease: ChatRunLease, *, event: Mapping[str, Any],
    ) -> int:
        """Append one actual AG-UI projection under fenced, scoped SQL row lock.

        No provider payload is accepted, and no event can authorize inference,
        tools, actions or an invented completion. Every sequence number is
        serialized by locking its parent run, including terminal writers.
        """
        event_type = event.get("type") if isinstance(event, Mapping) else None
        if not isinstance(event_type, str) or event_type not in _EVENT_TYPES:
            raise ValueError("invalid_chat_projection_event")
        if not isinstance(event, dict):
            event = dict(event)
        # Every explicit top-level AG-UI run identity must match the
        # tenant/owner-scoped lease, including error and content events.
        # Only RUN_STARTED and RUN_FINISHED require both fields; other
        # canonical AG-UI event types legitimately omit them.
        if (
            (
                event_type in {"RUN_STARTED", "RUN_FINISHED"}
                and ("threadId" not in event or "runId" not in event)
            )
            or (
                "threadId" in event
                and event["threadId"] != lease.conversation_id
            )
            or (
                "runId" in event
                and event["runId"] != lease.transport_run_id
            )
        ):
            raise ValueError("chat_projection_identity_mismatch")
        if event_type == "CUSTOM" and (
            not isinstance(event.get("name"), str)
            or event.get("name") not in {
            "karen.presentation.v1", "karen.presentation.withheld.v1",
            "karen.execution_receipt.v1",
            "karen.response_integrity.v1", "karen.citations",
            "karen.agent_step", "karen.tool_activity", "karen.learning_decision",
            "karen.approval_required", "karen.status", "karen.warning",
            "karen.checkpoint",
            *STANDALONE_TASK_EVENT_VALIDATORS,
            }
        ):
            raise ValueError("unsupported_chat_projection_custom_event")
        standalone_event = event_type == "CUSTOM" and event.get("name") in STANDALONE_TASK_EVENT_VALIDATORS
        if standalone_event:
            validated = STANDALONE_TASK_EVENT_VALIDATORS[event["name"]](event.get("value"))
            if set(event) != {"type", "name", "value"} or validated is None or validated != event.get("value"):
                raise ValueError("invalid_chat_projection_standalone_event")
        if event_type == "CUSTOM" and event.get("name") == "karen.execution_receipt.v1":
            value = event.get("value")
            if not isinstance(value, Mapping) or (
                "runtime_request_id" in value
                and value["runtime_request_id"] != lease.request_id
            ):
                raise ValueError("chat_projection_identity_mismatch")
        # The coordinator sanitizes observed projections, but this repository
        # is the final durable write boundary. Reuse the canonical detector to
        # reject any source-bearing presentation from a future direct caller.
        # A sanitized withheld marker is the only durable code-artifact proof.
        if (
            event_type == "CUSTOM"
            and event.get("name") == "karen.presentation.v1"
            and contains_revocable_code_artifact(event)
        ):
            raise ValueError("chat_projection_revocable_code_not_durable")
        # A withheld presentation is a fixed source-free journal marker.
        # Reject any extra fields or caller-supplied payload under this name.
        if event_type == "CUSTOM" and event.get("name") == "karen.presentation.withheld.v1":
            if (
                set(event) != {"type", "name", "value"}
                or event.get("value") != {"reason": "revocable_code_not_replayable"}
            ):
                raise ValueError("invalid_chat_projection_withheld_marker")
        try:
            encoded = json.dumps(
                event, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("unserializable_chat_projection_event") from exc
        if len(encoded.encode("utf-8")) > _MAX_EVENT_BYTES:
            raise ValueError("chat_projection_event_size_limit")

        async with async_transaction_scope(
            lease.tenant_id, user_id=lease.user_id,
        ) as session:
            locked = await session.execute(
                text("""
                    SELECT status, lease_token, lease_expires_at,
                           cancel_requested_at, terminal_at,
                           assistant_message_id, assistant_message_digest
                    FROM public.runtime_chat_runs
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND transport_run_id = :run_id
                      AND request_id = :request_id
                      AND correlation_id = :correlation_id
                    FOR UPDATE
                """),
                {
                    **self._scope(lease),
                    "run_id": lease.transport_run_id,
                    "request_id": lease.request_id,
                    "correlation_id": lease.correlation_id,
                },
            )
            row = locked.mappings().one_or_none()
            if row is None:
                raise ValueError("chat_projection_run_unavailable")
            status = str(row["status"])
            if standalone_event:
                # No running/cancelled run may publish a save receipt or a
                # confirmation proposal. Match the exact committed assistant
                # payload, not merely a well-shaped event or a terminal label.
                allowed = False
                if status == "completed" and row["terminal_at"] is not None and row["assistant_message_id"] is not None:
                    from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
                        PostgresConversationRepository,
                    )

                    verified = await PostgresConversationRepository.lock_verified_completed_response(
                        session, tenant_id=lease.tenant_id, user_id=lease.user_id,
                        conversation_id=lease.conversation_id,
                        assistant_message_id=str(row["assistant_message_id"]),
                    )
                    if verified is not None:
                        execution_id, digest, assistant = verified
                        allowed = (
                            execution_id == lease.execution_id
                            and digest == row["assistant_message_digest"]
                            and assistant.metadata.get("source") == "chat_runtime"
                            and assistant.metadata.get("request_id") == lease.request_id
                            and standalone_task_display_event(assistant.metadata) == (event["name"], event["value"])
                        )
            elif event_type == "RUN_FINISHED":
                allowed = (
                    status == "completed"
                    and row["terminal_at"] is not None
                    and row["assistant_message_id"] is not None
                    and isinstance(row["assistant_message_digest"], str)
                    and re.fullmatch(r"[0-9a-f]{64}", row["assistant_message_digest"])
                    is not None
                )
            elif event_type == "RUN_ERROR":
                allowed = (
                    status in {"failed", "cancelled", "orphaned"}
                    and row["terminal_at"] is not None
                )
            elif event_type == "TEXT_MESSAGE_END" and status in {"failed", "cancelled"}:
                # A runtime failure is committed before its AG-UI terminal
                # envelope is projected. Close only an already observed
                # assistant message; this is not a transcript or success receipt.
                allowed = (
                    row["terminal_at"] is not None
                    and row["lease_token"] is None
                    and row["lease_expires_at"] is None
                    and set(event) == {"type", "messageId"}
                    and event["messageId"] == f"assistant-{lease.transport_run_id}"
                )
                if allowed:
                    observed = await session.execute(text("""
                        SELECT COUNT(*) FILTER (WHERE event_type = 'TEXT_MESSAGE_START'
                                   AND event_payload::jsonb ->> 'role' = 'assistant') AS starts,
                               COUNT(*) FILTER (WHERE event_type = 'TEXT_MESSAGE_END') AS ends
                        FROM public.runtime_chat_run_events
                        WHERE execution_id = CAST(:execution AS uuid)
                          AND tenant_id = CAST(:tenant AS uuid)
                          AND user_id = CAST(:owner AS uuid)
                          AND conversation_id = CAST(:conversation AS uuid)
                          AND event_payload::jsonb ->> 'messageId' = :message_id
                    """), self._scope(lease, message_id=event["messageId"]))
                    message = observed.mappings().one()
                    allowed = int(message["starts"]) == 1 and int(message["ends"]) == 0
            elif status == "completed" and (
                event_type == "TEXT_MESSAGE_END"
                or (
                    event_type == "CUSTOM"
                    and event.get("name") in {
                        "karen.execution_receipt.v1",
                        "karen.response_integrity.v1",
                    }
                )
            ):
                # Canonical COMPLETE projects message-end and bounded
                # receipts BEFORE RUN_FINISHED, after the atomic transcript
                # transaction has already committed. Allow exactly those
                # observed final-envelope events, not fresh model tokens.
                allowed = (
                    row["terminal_at"] is not None
                    and row["assistant_message_id"] is not None
                    and isinstance(row["assistant_message_digest"], str)
                    and re.fullmatch(r"[0-9a-f]{64}", row["assistant_message_digest"])
                    is not None
                )
            else:
                allowed = (
                    status == "running"
                    and str(row["lease_token"]) == lease.lease_token
                    and row["cancel_requested_at"] is None
                    and row["lease_expires_at"] is not None
                )
                if allowed:
                    fresh = await session.execute(
                        text("""
                            SELECT 1
                            FROM public.runtime_chat_runs
                            WHERE execution_id = CAST(:execution AS uuid)
                              AND tenant_id = CAST(:tenant AS uuid)
                              AND user_id = CAST(:owner AS uuid)
                              AND conversation_id = CAST(:conversation AS uuid)
                              AND lease_token = CAST(:token AS uuid)
                              AND lease_expires_at > clock_timestamp()
                              AND status = 'running'
                              AND cancel_requested_at IS NULL
                        """),
                        self._scope(lease),
                    )
                    allowed = fresh.scalar_one_or_none() is not None
            if not allowed:
                raise ValueError("chat_projection_run_not_active")
            aggregate = await session.execute(
                text("""
                    SELECT COALESCE(MAX(event_seq), 0) AS last_seq,
                           COALESCE(SUM(octet_length(event_payload::text)), 0) AS bytes,
                           COUNT(*) FILTER (
                               WHERE event_type IN ('RUN_FINISHED', 'RUN_ERROR')
                           ) AS terminal_count,
                           COUNT(*) AS recorded_count
                    FROM public.runtime_chat_run_events
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                """),
                self._scope(lease),
            )
            counter = aggregate.mappings().one()
            if int(counter["recorded_count"]) != int(counter["last_seq"]):
                raise RuntimeError("chat_projection_journal_sequence_gap")
            seq = int(counter["last_seq"]) + 1
            if seq > _MAX_EVENTS_PER_RUN or int(counter["bytes"]) + len(
                encoded.encode("utf-8")
            ) > _MAX_JOURNAL_BYTES:
                raise ValueError("chat_projection_journal_limit")
            # Row locking serializes all observations. Once a terminal event
            # has committed, even a normally permitted completed-run envelope
            # must not appear after it or resurrect the replay stream.
            if int(counter["terminal_count"]) > 0:
                if event_type in {"RUN_FINISHED", "RUN_ERROR"}:
                    raise ValueError("chat_projection_terminal_already_recorded")
                raise ValueError("chat_projection_post_terminal_event")
            if standalone_event:
                duplicate = await session.execute(text("""
                    SELECT 1 FROM public.runtime_chat_run_events
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND event_type = 'CUSTOM'
                      AND event_payload::jsonb ->> 'name' = :name
                    LIMIT 1
                """), self._scope(lease, name=event["name"]))
                if duplicate.scalar_one_or_none() is not None:
                    raise ValueError("chat_projection_duplicate_standalone_event")
            written = await session.execute(
                text("""
                    INSERT INTO public.runtime_chat_run_events (
                        execution_id, tenant_id, user_id, conversation_id,
                        event_seq, event_type, event_payload
                    ) VALUES (
                        CAST(:execution AS uuid), CAST(:tenant AS uuid),
                        CAST(:owner AS uuid), CAST(:conversation AS uuid),
                        :seq, :event_type, CAST(:event_payload AS jsonb)
                    ) RETURNING event_seq
                """),
                self._scope(
                    lease, seq=seq, event_type=event_type, event_payload=encoded,
                ),
            )
            saved_seq = written.scalar_one_or_none()
            if saved_seq != seq:
                raise RuntimeError("chat_projection_journal_commit_unverified")
        return seq

    async def read_projected_events(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        transport_run_id: str, after: int = 0, limit: int = 50,
    ) -> Optional[dict[str, Any]]:
        """Return observed events only; recovery never runs inference.

        An expired in-flight run is reported as interrupted. A committed
        transcript is NOT converted into a synthetic journal terminal.
        """
        if not _RUN_ID_PATTERN.fullmatch(transport_run_id):
            raise ValueError("invalid_transport_run_id")
        if type(after) is not int or not 0 <= after <= _MAX_EVENTS_PER_RUN:
            raise ValueError("invalid_chat_event_cursor")
        if type(limit) is not int or not 1 <= limit <= _MAX_EVENT_READ:
            raise ValueError("invalid_chat_event_page_limit")
        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "run_id": transport_run_id, "after": after, "limit": limit + 1,
        }
        async with async_transaction_scope(
            scope["tenant"], user_id=scope["owner"],
        ) as session:
            # SHARE lock gives state and events one coherent snapshot while
            # serializing against the append and terminal-row write.
            result = await session.execute(
                text("""
                    SELECT execution_id, status, lease_expires_at, terminal_at
                    FROM public.runtime_chat_runs
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND transport_run_id = :run_id
                    FOR SHARE
                """),
                scope,
            )
            run = result.mappings().one_or_none()
            if run is None:
                return None
            # Match the canonical run-status reader: a terminal label alone
            # is never proof of a committed terminal transition. Do not return
            # terminalConfirmed=True for an incomplete or unrecognized row.
            run_status = str(run["status"])
            if run_status not in {
                "running", "cancelling", "completed",
                "failed", "cancelled", "orphaned",
            }:
                raise RuntimeError("unrecognized_chat_run_status")
            if run_status in {
                "completed", "failed", "cancelled", "orphaned",
            } and run["terminal_at"] is None:
                raise RuntimeError("unverified_chat_run_terminal")
            events = await session.execute(
                text("""
                    SELECT event_seq, event_payload
                    FROM public.runtime_chat_run_events
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND event_seq > :after
                    ORDER BY event_seq ASC
                    LIMIT :limit
                """),
                {**scope, "execution": str(run["execution_id"])},
            )
            records = events.mappings().all()
            # The run SHARE lock freezes appends and terminal transitions for
            # this entire snapshot. Derive both the journal high-water mark and
            # terminal observation from the same scoped event set.
            observed = await session.execute(
                text("""
                    SELECT COALESCE(MAX(event_seq), 0) AS last_seq,
                           MIN(event_type) FILTER (
                               WHERE event_type IN ('RUN_FINISHED', 'RUN_ERROR')
                           ) AS terminal_type,
                           COUNT(*) FILTER (
                               WHERE event_type IN ('RUN_FINISHED', 'RUN_ERROR')
                           ) AS terminal_count,
                           COUNT(*) AS recorded_count,
                           MAX(event_seq) FILTER (
                               WHERE event_type IN ('RUN_FINISHED', 'RUN_ERROR')
                           ) AS terminal_seq
                    FROM public.runtime_chat_run_events
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                """),
                {**scope, "execution": str(run["execution_id"])},
            )
            journal = observed.mappings().one()
            latest_seq = int(journal["last_seq"])
            terminal_count = int(journal["terminal_count"])
            if int(journal["recorded_count"]) != latest_seq:
                raise RuntimeError("chat_projection_journal_sequence_gap")
            if after > latest_seq:
                raise ValueError("chat_projection_cursor_ahead_of_journal")
            if terminal_count > 1:
                raise RuntimeError("chat_run_journal_multiple_terminals")
            journal_terminal_type = journal["terminal_type"]
            journal_terminal_seen = terminal_count == 1
            if journal_terminal_seen and (
                int(journal["terminal_seq"]) != latest_seq
            ):
                raise RuntimeError("chat_run_journal_post_terminal_event")
            expected_seq = after
            for record in records:
                seq = int(record["event_seq"])
                if seq != expected_seq + 1:
                    raise RuntimeError("chat_projection_journal_sequence_gap")
                expected_seq = seq
            if after < latest_seq and not records:
                raise RuntimeError("chat_projection_journal_sequence_gap")
            if journal_terminal_type is not None and (
                (
                    str(run["status"]) == "completed"
                    and journal_terminal_type != "RUN_FINISHED"
                )
                or (
                    str(run["status"]) in {"failed", "cancelled", "orphaned"}
                    and journal_terminal_type != "RUN_ERROR"
                )
                or str(run["status"]) in {"running", "cancelling"}
            ):
                raise RuntimeError("chat_run_journal_terminal_state_mismatch")
            # Snapshot-local DB clock, not a client-supplied time estimate.
            if run["status"] in {"running", "cancelling"}:
                fresh = await session.execute(
                    text("""
                        SELECT 1 FROM public.runtime_chat_runs
                        WHERE execution_id = CAST(:execution AS uuid)
                          AND lease_expires_at > clock_timestamp()
                    """),
                    {"execution": str(run["execution_id"])},
                )
                alive = fresh.scalar_one_or_none() is not None
            else:
                alive = False
        more = len(records) > limit
        page = records[:limit]
        state = str(run["status"])
        if state in {"running", "cancelling"} and not alive:
            state = "interrupted"
        return {
            "threadId": scope["conversation"],
            "runId": transport_run_id,
            "owner_user_id": scope["owner"],
            "owner_tenant_id": scope["tenant"],
            "events": [
                {"seq": int(rec["event_seq"]), "event": (
                    json.loads(rec["event_payload"])
                    if isinstance(rec["event_payload"], str)
                    else rec["event_payload"]
                )}
                for rec in page
            ],
            "nextCursor": int(page[-1]["event_seq"]) if page else after,
            "hasMore": more,
            "runStatus": state,
            "terminalConfirmed": state in {
                "completed", "failed", "cancelled", "orphaned",
            },
            "journalTerminalObserved": journal_terminal_seen,
            "continuationAvailable": False,
            "responseSource": "observed_event_journal",
        }

    async def completed_agent_activity(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        db_session: Optional[AsyncSession] = None,
    ) -> dict[str, tuple[str, str, str, list[dict[str, Any]]]]:
        """Owner-scoped, finalized journal steps correlated to saved messages.

        No inference occurs here. Only completed runs with a committed assistant
        message and an observed successful journal terminal can contribute.
        """
        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
        }
        async with (
            nullcontext(db_session) if db_session is not None else
            async_transaction_scope(scope["tenant"], user_id=scope["owner"])
        ) as session:
            result = await session.execute(text("""
                SELECT r.assistant_message_id::text AS message_id,
                       r.request_id, r.assistant_message_digest,
                       r.transport_run_id, e.event_seq, e.event_type,
                       e.event_payload
                FROM public.runtime_chat_runs r
                JOIN conversations c ON c.conversation_id = r.conversation_id
                  AND c.tenant_id = r.tenant_id AND c.user_id = r.user_id
                JOIN messages a ON a.conversation_id = c.conversation_id
                  AND a.message_id::text = r.assistant_message_id::text
                  AND a.role = 'assistant'
                JOIN messages u ON u.conversation_id = c.conversation_id
                  AND u.message_id::text = r.user_message_id::text
                  AND u.role = 'user'
                JOIN public.runtime_chat_run_events e
                  ON e.execution_id = r.execution_id
                  AND e.tenant_id = r.tenant_id AND e.user_id = r.user_id
                  AND e.conversation_id = r.conversation_id
                  AND (e.event_type IN ('RUN_FINISHED', 'RUN_ERROR')
                    OR (e.event_type = 'CUSTOM'
                      AND e.event_payload ->> 'name' = 'karen.agent_step'))
                WHERE r.tenant_id = CAST(:tenant AS uuid)
                  AND r.user_id = CAST(:owner AS uuid)
                  AND r.conversation_id = CAST(:conversation AS uuid)
                  AND r.status = 'completed' AND r.terminal_at IS NOT NULL
                  AND r.user_message_id IS NOT NULL
                  AND r.assistant_message_id IS NOT NULL
                  AND a.message_metadata::jsonb ->> 'request_id' = r.request_id
                  AND u.message_metadata::jsonb ->> 'request_id' = r.request_id
                ORDER BY r.created_at, r.execution_id, e.event_seq
                LIMIT 50001
            """), scope)
            rows = result.mappings().all()
        if len(rows) > 50000:
            raise RuntimeError("chat_activity_replay_limit_exceeded")
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            message_id = str(row["message_id"])
            saved = grouped.get(message_id)
            if saved is None:
                if len(grouped) >= 500:
                    raise RuntimeError("chat_activity_message_limit_exceeded")
                digest = str(row["assistant_message_digest"])
                if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                    raise RuntimeError("chat_activity_invalid_digest")
                saved = {
                    "request_id": str(row["request_id"]), "digest": digest,
                    "run_id": str(row["transport_run_id"]), "terminal": False,
                    "events": [],
                }
                grouped[message_id] = saved
            if (saved["request_id"] != str(row["request_id"])
                    or saved["digest"] != str(row["assistant_message_digest"])
                    or saved["run_id"] != str(row["transport_run_id"])):
                raise RuntimeError("chat_activity_multiple_run_owners")
            event = row["event_payload"]
            if isinstance(event, str):
                event = json.loads(event)
            if not isinstance(event, dict):
                raise RuntimeError("chat_activity_invalid_journal_payload")
            if row["event_type"] in {"RUN_FINISHED", "RUN_ERROR"}:
                if (row["event_type"] != "RUN_FINISHED"
                        or saved["terminal"] or event.get("type") != "RUN_FINISHED"
                        or event.get("runId") != saved["run_id"]
                        or event.get("threadId") != scope["conversation"]):
                    raise RuntimeError("chat_activity_terminal_mismatch")
                saved["terminal"] = True
            else:
                if saved["terminal"]:
                    raise RuntimeError("chat_activity_post_terminal_event")
                saved["events"].append({
                    "seq": int(row["event_seq"]), "event": event,
                })
                if len(saved["events"]) > 100:
                    raise RuntimeError("chat_activity_step_limit_exceeded")
        if any(not saved["terminal"] and saved["events"] for saved in grouped.values()):
            raise RuntimeError("chat_activity_journal_incomplete")
        return {
            message_id: (
                saved["request_id"], saved["digest"],
                saved["run_id"], saved["events"],
            )
            for message_id, saved in grouped.items()
            if saved["terminal"] and saved["events"]
        }

    async def completed_replay_attestations(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        db_session: Optional[AsyncSession] = None,
    ) -> dict[str, tuple[str, str]]:
        """Read message ID to (request ID, saved digest) under owner RLS.

        The result maps only exact assistant message UUIDs to the request ID
        whose transcript and completion committed in the same transaction.
        No message payload, hidden tool content, or SDK state is returned.
        """
        scope = {
            "tenant": _uuid(tenant_id),
            "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
        }
        async with (
            nullcontext(db_session) if db_session is not None else
            async_transaction_scope(scope["tenant"], user_id=scope["owner"])
        ) as session:
            result = await session.execute(
                text(f"""
                    SELECT r.assistant_message_id::text AS message_id,
                           r.request_id, r.assistant_message_digest
                    FROM public.runtime_chat_runs r
                    WHERE r.tenant_id = CAST(:tenant AS uuid)
                      AND r.user_id = CAST(:owner AS uuid)
                      AND r.conversation_id = CAST(:conversation AS uuid)
                      AND r.status = 'completed'
                      AND r.terminal_at IS NOT NULL
                      AND {_COMMITTED_TRANSCRIPT_EXISTS}
                    ORDER BY r.created_at, r.execution_id
                    LIMIT 501
                """),
                scope,
            )
            rows = result.mappings().all()
            if len(rows) > 500:
                raise RuntimeError("chat_replay_attestation_limit_exceeded")
            return {
                str(row["message_id"]): (
                    str(row["request_id"]),
                    str(row["assistant_message_digest"]),
                )
                for row in rows
            }

    async def lock_exact_completed_response(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        assistant_message_id: str, db_session: AsyncSession,
    ) -> tuple[str, str, str, str] | None:
        """Lock one unambiguous run in the caller's owner-scoped transaction.

        Returns execution ID, request ID, saved digest and user message ID, not authorization
        to mutate. The caller must subsequently lock the conversation and
        transcript pair and revalidate their identity and canonical digest.
        Unlike history replay, this lookup has no transcript page limit.
        """
        scope = {
            "tenant": _uuid(tenant_id),
            "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "message": _uuid(assistant_message_id),
        }
        result = await db_session.execute(
            text(f"""
                SELECT r.execution_id::text AS execution_id,
                       r.request_id, r.assistant_message_digest,
                       r.user_message_id::text AS user_message_id
                FROM public.runtime_chat_runs r
                WHERE r.tenant_id = CAST(:tenant AS uuid)
                  AND r.user_id = CAST(:owner AS uuid)
                  AND r.conversation_id = CAST(:conversation AS uuid)
                  AND r.assistant_message_id = CAST(:message AS uuid)
                  AND r.status = 'completed'
                  AND r.terminal_at IS NOT NULL
                  AND {_COMMITTED_TRANSCRIPT_EXISTS}
                ORDER BY r.execution_id
                LIMIT 2
                FOR UPDATE OF r
            """),
            scope,
        )
        rows = result.mappings().all()
        if len(rows) != 1:
            return None
        row = rows[0]
        return (
            str(row["execution_id"]), str(row["request_id"]),
            str(row["assistant_message_digest"]), str(row["user_message_id"]),
        )

    async def completed(self, lease: ChatRunLease) -> bool:
        """Check terminal status while upstream finishes post-commit telemetry."""
        async with async_transaction_scope(
            lease.tenant_id, user_id=lease.user_id,
        ) as session:
            result = await session.execute(
                text("""
                    SELECT 1
                    FROM public.runtime_chat_runs
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND transport_run_id = :transport_run_id
                      AND request_id = :request_id
                      AND correlation_id = :correlation_id
                      AND status = 'completed'
                      AND terminal_at IS NOT NULL
                """),
                {
                    **self._scope(lease),
                    "transport_run_id": lease.transport_run_id,
                    "request_id": lease.request_id,
                    "correlation_id": lease.correlation_id,
                },
            )
            return result.scalar_one_or_none() is not None

    async def request_cancel(
        self,
        *,
        tenant_id: str,
        user_id: str,
        conversation_id: str,
        transport_run_id: str,
    ) -> Optional[str]:
        """Atomically request stop for ONE owned run; never cancel by thread alone.

        Row locking serializes stop with terminal transition. A repeated stop
        returns 'cancelling', not a second side effect. Terminal statuses are
        immutable. A missing or foreign run returns None without disclosure.
        """
        if not _RUN_ID_PATTERN.fullmatch(transport_run_id):
            raise ValueError("invalid_transport_run_id")
        scope = {
            "tenant": _uuid(tenant_id),
            "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "run_id": transport_run_id,
        }
        attention_enabled = self._attention_enabled()
        marker = (
            ", communications_attention_eligible_at = CASE "
            "WHEN lease_expires_at <= NOW() AND communications_attention_conversation_id IS NOT NULL THEN NOW() "
            "ELSE communications_attention_eligible_at END"
            if attention_enabled else ""
        )
        async with async_transaction_scope(scope["tenant"], user_id=scope["owner"]) as session:
            locked = await session.execute(
                text(
                    """
                    SELECT status, lease_expires_at
                    FROM public.runtime_chat_runs
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND transport_run_id = :run_id
                    FOR UPDATE
                    """
                ),
                scope,
            )
            row = locked.mappings().one_or_none()
            if row is None:
                return None
            status = str(row["status"])
            if status in {"running", "cancelling"}:
                # Repeated stops on an expired cancelling worker must not lie.
                # Lease expiry is checked inside the same transaction.
                result = await session.execute(
                    text(
                        f"""
                        UPDATE public.runtime_chat_runs
                        SET status = CASE
                                WHEN lease_expires_at > NOW() THEN 'cancelling'
                                ELSE 'orphaned'
                            END,
                            cancel_requested_at = CASE
                                WHEN lease_expires_at > NOW()
                                    THEN COALESCE(cancel_requested_at, NOW())
                                ELSE NULL
                            END,
                            terminal_at = CASE
                                WHEN lease_expires_at > NOW() THEN NULL
                                ELSE NOW()
                            END,
                            terminal_error_code = CASE
                                WHEN lease_expires_at > NOW() THEN NULL
                                ELSE 'CHAT_RUN_LEASE_EXPIRED'
                            END,
                            lease_token = CASE
                                WHEN lease_expires_at > NOW() THEN lease_token
                                ELSE NULL
                            END,
                            updated_at = NOW(){marker}
                        WHERE tenant_id = CAST(:tenant AS uuid)
                          AND user_id = CAST(:owner AS uuid)
                          AND conversation_id = CAST(:conversation AS uuid)
                          AND transport_run_id = :run_id
                          AND status IN ('running', 'cancelling')
                        RETURNING status
                        """
                    ),
                    scope,
                )
                next_status = result.scalar_one_or_none()
                if next_status is None:
                    raise RuntimeError("chat_run_cancel_concurrent_state_changed")
                status = str(next_status)
        if attention_enabled and status in {"failed", "orphaned"}:
            await self._reconcile_attention(
                tenant_id=scope["tenant"], user_id=scope["owner"],
                conversation_id=scope["conversation"],
            )
        return status

    async def read_failed_draft_revision(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        submission_id: str,
    ) -> dict[str, Any]:
        """Observe eligibility and causal preparation in one scoped SQL snapshot."""
        revision = _retry_draft_revision(submission_id)
        digest = draft_attachment_digest_from_submission_id(submission_id)
        from ai_karen_engine.services.database.repositories.conversation_repository import (
            draft_attachment_selection_digest,
            validate_draft_attachment_references,
        )

        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "submission_id": submission_id, "revision": revision,
        }
        # An existing successor execution, even terminal and retaining its
        # draft, owns its own recovery identity. Do not advertise it as a
        # fresh prepared submission from the original failed run.
        scope["successor_id"] = (
            f"draft-v2-{revision + 1}-{digest}" if digest is not None
            else f"draft-v1-{revision + 1}"
        )
        observation: dict[str, Any] = {
            "eligible": False, "prepared_revision": None, "prepared_current": False,
        }
        async with async_transaction_scope(
            scope["tenant"], user_id=scope["owner"],
        ) as session:
            result = await session.execute(text(f"""
                SELECT r.retry_prepared_revision, d.draft_text, d.attachment_references
                FROM public.runtime_chat_runs r
                LEFT JOIN public.conversation_composer_drafts d
                  ON d.tenant_id = r.tenant_id AND d.user_id = r.user_id
                  AND d.conversation_id = r.conversation_id
                  AND d.revision = COALESCE(r.retry_prepared_revision, :revision)
                  AND {_DRAFT_RETRY_NO_UNRESOLVED}
                  AND (
                    r.retry_prepared_revision IS NULL OR NOT EXISTS (
                        SELECT 1 FROM public.runtime_chat_runs successor
                        WHERE successor.tenant_id = r.tenant_id
                          AND successor.user_id = r.user_id
                          AND successor.conversation_id = r.conversation_id
                          AND successor.submission_id = :successor_id
                    )
                  )
                WHERE r.tenant_id = CAST(:tenant AS uuid)
                  AND r.user_id = CAST(:owner AS uuid)
                  AND r.conversation_id = CAST(:conversation AS uuid)
                  AND r.submission_id = :submission_id
                  AND {_DRAFT_RETRY_TERMINAL}
            """), scope)
            row = result.mappings().one_or_none()
            if row is None:
                return observation
            prepared = row["retry_prepared_revision"]
            if prepared is not None and (type(prepared) is not int or prepared != revision + 1):
                raise RuntimeError("invalid_durable_retry_receipt")
            observation["prepared_revision"] = prepared
            saved = row["draft_text"]
            if not isinstance(saved, str) or not saved.strip() or len(saved.strip()) > 10000:
                return observation
            refs = validate_draft_attachment_references(row["attachment_references"])
            if (
                (digest is None and refs)
                or (digest is not None and (
                    not refs or draft_attachment_selection_digest(refs) != digest
                ))
            ):
                return observation
            observation["eligible"] = prepared is None
            observation["prepared_current"] = prepared is not None
            return observation

    async def advance_failed_draft_revision(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        submission_id: str, submitted_text: str,
        attachment_references: list[dict[str, str]],
    ) -> Optional[int]:
        """Advance exactly one retained failed/cancelled draft; never execute.

        The caller must have authorized an explicit retry of this submission.
        Terminal execution evidence remains immutable. Record only the causal
        retry receipt on the original row, in the same transaction as the CAS.
        Repeated requests cannot advance twice or overwrite the receipt.
        Normal admission still checks the new revision and all runtime policy.
        """
        revision = _retry_draft_revision(submission_id)
        digest = draft_attachment_digest_from_submission_id(submission_id)
        from ai_karen_engine.services.database.repositories.conversation_repository import (
            draft_attachment_selection_digest,
            validate_draft_attachment_references,
        )
        from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
            PostgresConversationRepository,
        )

        selected = validate_draft_attachment_references(attachment_references)
        if (
            not isinstance(submitted_text, str) or not submitted_text.strip()
            or len(submitted_text) > 10000
            or (digest is None and selected)
            or (digest is not None and (
                not selected or draft_attachment_selection_digest(selected) != digest
            ))
        ):
            raise ValueError("invalid_draft_retry_identity")
        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "submission_id": submission_id, "revision": revision,
        }
        async with async_transaction_scope(
            scope["tenant"], user_id=scope["owner"],
        ) as session:
            # Ledger row before draft lock, as with admission/completion.
            # Require durable terminal evidence with no transcript binding or
            # residual lease. An expired/interrupted run is not retryable.
            eligible = await session.execute(text(f"""
                SELECT execution_id FROM public.runtime_chat_runs
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND user_id = CAST(:owner AS uuid)
                  AND conversation_id = CAST(:conversation AS uuid)
                  AND submission_id = :submission_id
                  AND {_DRAFT_RETRY_TERMINAL}
                  AND retry_prepared_revision IS NULL
                FOR UPDATE
            """), scope)
            execution_id = eligible.scalar_one_or_none()
            if execution_id is None:
                return None
            if not await PostgresConversationRepository.lock_matching_submission_draft(
                session, tenant_id=scope["tenant"], user_id=scope["owner"],
                conversation_id=scope["conversation"], revision=revision,
                submitted_text=submitted_text, attachment_references=selected,
            ):
                return None
            # Do not rewrite the retained text or references. An unresolved
            # conversation run still owns its fence. A concurrent admission
            # of the old revision must subsequently fail the exact draft lock;
            # admission of the new revision still uses the unique run ledger.
            advanced = await session.execute(text(f"""
                UPDATE public.conversation_composer_drafts d
                SET revision = d.revision + 1, updated_at = clock_timestamp()
                WHERE d.tenant_id = CAST(:tenant AS uuid)
                  AND d.user_id = CAST(:owner AS uuid)
                  AND d.conversation_id = CAST(:conversation AS uuid)
                  AND d.revision = :revision
                  AND {_DRAFT_RETRY_NO_UNRESOLVED}
                RETURNING revision
            """), scope)
            result = advanced.scalar_one_or_none()
            if result is None:
                return None
            if type(result) is not int or result != revision + 1:
                raise RuntimeError("invalid_retry_revision_advance")
            recorded = await session.execute(text(f"""
                UPDATE public.runtime_chat_runs
                SET retry_prepared_revision = :prepared_revision,
                    retry_prepared_at = clock_timestamp()
                WHERE execution_id = CAST(:execution AS uuid)
                  AND tenant_id = CAST(:tenant AS uuid)
                  AND user_id = CAST(:owner AS uuid)
                  AND conversation_id = CAST(:conversation AS uuid)
                  AND submission_id = :submission_id
                  AND {_DRAFT_RETRY_TERMINAL}
                  AND retry_prepared_revision IS NULL
                RETURNING retry_prepared_revision
            """), {**scope, "execution": str(execution_id), "prepared_revision": result})
            marker = recorded.scalar_one_or_none()
            if type(marker) is not int or marker != result:
                # Never commit a draft advance without its causal evidence.
                raise RuntimeError("retry_receipt_not_recorded")
            return result

    async def read_status(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        transport_run_id: str,
    ) -> Optional[dict[str, Any]]:
        """Read one tenant/owner-scoped durable outcome, without mutation.

        A transport run ID is correlation only, never a bearer authorization.
        This works even when the optional AG-UI event journal is disabled.
        """
        if not _RUN_ID_PATTERN.fullmatch(transport_run_id):
            raise ValueError("invalid_transport_run_id")
        row = await self._read_exact_status_row(
            tenant_id=tenant_id, user_id=user_id, conversation_id=conversation_id,
            transport_run_id=transport_run_id,
        )
        return None if row is None else self._project_run_status(row)

    async def read_submission_status(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        submission_id: str,
    ) -> Optional[dict[str, Any]]:
        """Observe the exact original submission, never the newest unrelated run.

        Internal ledger read only. The runtime must reauthorize the conversation
        before exposing this observation. This does not grant a run lease or
        authorize a retry, cancellation, or new submission.
        """
        if not isinstance(submission_id, str) or not _RUN_ID_PATTERN.fullmatch(
            submission_id
        ):
            raise ValueError("invalid_chat_submission_id")
        row = await self._read_exact_status_row(
            tenant_id=tenant_id, user_id=user_id, conversation_id=conversation_id,
            submission_id=submission_id,
        )
        if row is None:
            return None
        run_id = row["transport_run_id"]
        if (
            not isinstance(run_id, str)
            or not _RUN_ID_PATTERN.fullmatch(run_id)
            or row["submission_id"] != submission_id
        ):
            raise RuntimeError("unverified_chat_run_recovery_identity")
        return {
            "runId": run_id,
            "submissionId": submission_id,
            **self._project_run_status(row),
        }

    async def read_submission_model_connection(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        submission_id: str,
    ) -> tuple[str, Optional[str], Optional[ChatRunModelSelection]]:
        """Read exact admission or its causal retry predecessor, never a grant."""
        revision = draft_revision_from_submission_id(submission_id)
        if revision is None:
            raise ValueError("invalid_chat_submission_id")
        digest = draft_attachment_digest_from_submission_id(submission_id)
        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
            "submission_id": submission_id, "revision": revision,
        }
        # One snapshot: exact admission wins. Otherwise observe the same
        # predecessor revision fence as admit(), not the latest unrelated run.
        # Ambiguous predecessors fail closed through one_or_none().
        async with async_transaction_scope(scope["tenant"], user_id=scope["owner"]) as session:
            result = await session.execute(text("""
                SELECT r.submission_id,
                       CAST(r.model_connection_selection AS text) AS selection_json
                FROM public.runtime_chat_runs r
                WHERE r.tenant_id = CAST(:tenant AS uuid)
                  AND r.user_id = CAST(:owner AS uuid)
                  AND r.conversation_id = CAST(:conversation AS uuid)
                  AND (
                    r.submission_id = :submission_id OR (
                      r.retry_prepared_revision = :revision AND NOT EXISTS (
                        SELECT 1 FROM public.runtime_chat_runs exact
                        WHERE exact.tenant_id = r.tenant_id
                          AND exact.user_id = r.user_id
                          AND exact.conversation_id = r.conversation_id
                          AND exact.submission_id = :submission_id
                      )
                    )
                  )
                LIMIT 2
            """), scope)
            row = result.mappings().one_or_none()
        if row is None:
            return ("not_admitted", None, None)
        source_id = row["submission_id"]
        try:
            if source_id == submission_id:
                source = "admitted"
            else:
                if (
                    draft_revision_from_submission_id(source_id) != revision - 1
                    or draft_attachment_digest_from_submission_id(source_id) != digest
                ):
                    raise ValueError("invalid causal predecessor")
                source = "prepared_retry"
            raw = row["selection_json"]
            selection = None
            if raw is not None:
                values = json.loads(raw)
                if not isinstance(values, dict) or set(values) != {"scope", "provider", "model", "credential_id"}:
                    raise ValueError("invalid selection")
                locator = values["credential_id"]
                credential = None if locator is None else uuid.UUID(locator)
                if credential is not None and str(credential) != locator:
                    raise ValueError("invalid locator")
                selection = ChatRunModelSelection(values["scope"], values["provider"], values["model"], credential)
                if selection.scope == "personal" and digest is not None:
                    raise ValueError("invalid personal attachment selection")
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            raise RuntimeError("invalid_durable_model_connection") from exc
        return (source, source_id, selection)

    async def _read_exact_status_row(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        transport_run_id: Optional[str] = None,
        submission_id: Optional[str] = None,
    ) -> Optional[Mapping[str, Any]]:
        if (transport_run_id is None) == (submission_id is None):
            raise ValueError("invalid_chat_run_status_selector")
        # Only these two fixed predicates are interpolated; identities are
        # bound parameters. one_or_none must reject ambiguous ledger rows.
        predicate = (
            "transport_run_id = :run_id" if transport_run_id is not None
            else "submission_id = :submission_id"
        )
        scope = {
            "tenant": _uuid(tenant_id),
            "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
        }
        if transport_run_id is not None:
            scope["run_id"] = transport_run_id
        elif submission_id is not None:
            scope["submission_id"] = submission_id
        async with async_transaction_scope(
            scope["tenant"], user_id=scope["owner"],
        ) as session:
            result = await session.execute(
                text(f"""
                    SELECT transport_run_id, submission_id, status,
                           cancel_requested_at IS NOT NULL AS stop_requested,
                           terminal_at IS NOT NULL AS terminal_recorded,
                           lease_expires_at > clock_timestamp() AS lease_live,
                       CASE WHEN r.status = 'completed'
                            THEN {_COMMITTED_TRANSCRIPT_EXISTS}
                            ELSE TRUE END AS completion_bound
                    FROM public.runtime_chat_runs r
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND {predicate}
                """),
                scope,
            )
            return result.mappings().one_or_none()

    @staticmethod
    def _project_run_status(row: Mapping[str, Any]) -> dict[str, Any]:
        status = str(row["status"])
        if status not in {
            "running", "cancelling", "cancelled", "completed",
            "failed", "orphaned",
        }:
            raise RuntimeError("unrecognized_chat_run_status")
        requested = row["stop_requested"] is True
        terminal = row["terminal_recorded"] is True
        if status in {"completed", "cancelled", "failed", "orphaned"} and not terminal:
            raise RuntimeError("unverified_chat_run_terminal")
        if status == "completed" and row.get("completion_bound") is not True:
            raise RuntimeError("unverified_chat_run_completion_binding")
        if status in {"running", "cancelling"} and row["lease_live"] is not True:
            status = "interrupted"
        return {
            "status": status,
            "cancel_requested": requested,
            "cancellation_confirmed": (
                status == "cancelled" and requested and terminal
            ),
        }

    async def read_recovery_run(
        self, *, tenant_id: str, user_id: str, conversation_id: str,
        db_session: Optional[AsyncSession] = None,
    ) -> Optional[dict[str, Any]]:
        """Observe the active run or newest unresolved terminal without executing.

        Unresolved rows take precedence over historical resolved rows. An
        orphaned run is not a verified completion. No lease or request payload leaves
        this repository; neither identifier grants authority.
        """
        scope = {
            "tenant": _uuid(tenant_id), "owner": _uuid(user_id),
            "conversation": _uuid(conversation_id),
        }
        async with (
            nullcontext(db_session) if db_session is not None else
            async_transaction_scope(scope["tenant"], user_id=scope["owner"])
        ) as session:
            result = await session.execute(text(f"""
                SELECT transport_run_id, submission_id, status,
                       cancel_requested_at IS NOT NULL AS stop_requested,
                       terminal_at IS NOT NULL AS terminal_recorded,
                       lease_expires_at > clock_timestamp() AS lease_live,
                       CASE WHEN r.status = 'completed'
                            THEN {_COMMITTED_TRANSCRIPT_EXISTS}
                            ELSE TRUE END AS completion_bound
                FROM public.runtime_chat_runs r
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND user_id = CAST(:owner AS uuid)
                  AND conversation_id = CAST(:conversation AS uuid)
                ORDER BY CASE WHEN status IN ('running', 'cancelling', 'orphaned')
                              THEN 0 ELSE 1 END,
                         created_at DESC, execution_id DESC
                LIMIT 1
            """), scope)
            row = result.mappings().one_or_none()
        if row is None:
            return None
        status = self._project_run_status(row)["status"]
        if status in {"completed", "failed", "cancelled"}:
            return None
        run_id, submission_id = row["transport_run_id"], row["submission_id"]
        if (
            not isinstance(run_id, str) or not _RUN_ID_PATTERN.fullmatch(run_id)
            or (submission_id is not None and (
                not isinstance(submission_id, str)
                or not _RUN_ID_PATTERN.fullmatch(submission_id)
            ))
        ):
            raise RuntimeError("unverified_chat_run_recovery_identity")
        return {"runId": run_id, "submissionId": submission_id, "status": status}

    async def cancel_requested(self, lease: ChatRunLease) -> bool:
        """Observe an authorized stop without accepting a caller's SDK token."""
        async with async_transaction_scope(lease.tenant_id, user_id=lease.user_id) as session:
            result = await session.execute(
                text(
                    """
                    SELECT status
                    FROM public.runtime_chat_runs
                    WHERE execution_id = CAST(:execution AS uuid)
                      AND tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                      AND lease_token = CAST(:token AS uuid)
                      AND lease_expires_at > NOW()
                      AND status = 'cancelling'
                      AND cancel_requested_at IS NOT NULL
                    """
                ),
                self._scope(lease),
            )
            return result.scalar_one_or_none() == "cancelling"

    @staticmethod
    def _scope(lease: ChatRunLease, **extra: object) -> dict[str, object]:
        return {
            "execution": lease.execution_id,
            "tenant": lease.tenant_id,
            "owner": lease.user_id,
            "conversation": lease.conversation_id,
            "token": lease.lease_token,
            **extra,
        }
