"""CK-07 runtime-owned durable admission and leased stream finality.

The canonical ChatRuntime executes the model. This coordinator only maintains
the durable run identity and guards the transport terminal against stale leases.
No SDK provider, prompt, memory store or duplicate executor is introduced.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Optional

import anyio

from ai_karen_engine.config.runtime import get_runtime_settings
from ai_karen_engine.core.logging import get_structured_logger
from ai_karen_engine.core.model_runtime.provider_contracts import NativeRetirementUnverified
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    PersonalModelAdmissionDenied,
    ChatStreamChunk,
    ChatStreamEventType,
)
from ai_karen_engine.persistence.repositories.chat_run_repository import (
    ChatRunLease,
    ChatRunModelSelection,
    SqlChatRunRepository,
)
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    get_conversation_runtime_gateway,
)

logger = logging.getLogger(__name__)

_TERMINAL_ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


def _validated_terminal_error_code(chunk: ChatStreamChunk) -> str:
    meta = chunk.metadata if isinstance(chunk.metadata, dict) else {}
    raw = meta.get("error_code")
    if isinstance(raw, str) and _TERMINAL_ERROR_CODE_RE.fullmatch(raw):
        return raw
    return "CHAT_RUNTIME_ERROR"


def _heartbeat_seconds() -> int:
    return get_runtime_settings().timeouts.chat_run_heartbeat_seconds


class ChatRunConflict(Exception):
    """Scoped transport identity has already been admitted."""


class ChatRunLeaseLost(Exception):
    """This execution is no longer authorized to report success."""


class ChatRunCancellationRequested(Exception):
    """A different authorized worker/request has requested this run to stop."""


class ChatRunCoordinator:
    """Runtime authority for one canonical run record and fenced stream."""

    def __init__(self, repository: Optional[SqlChatRunRepository] = None) -> None:
        self._repository = repository or SqlChatRunRepository()

    async def admit(
        self, context: ChatExecutionContext, run_id: str, *,
        submission_id: Optional[str] = None,
        submitted_text: Optional[str] = None,
        submitted_attachment_references: Optional[list[dict[str, str]]] = None,
        model_selection: Optional[ChatRunModelSelection] = None,
    ) -> ChatRunLease:
        context.require_authenticated_user()
        # Reauthorize against the canonical repository at run-admission time.
        # Ingress verification alone must not become the execution authority.
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        if model_selection is not None:
            if type(model_selection) is not ChatRunModelSelection:
                raise ValueError("invalid_chat_run_model_selection")
            if model_selection.scope == "personal":
                # A requested UUID is only a locator. Verify the current owned,
                # consented metadata before committing it; policy and secret
                # release independently revalidate at execution time.
                from ai_karen_engine.core.expression.settings import (
                    get_expression_settings, personal_model_external_policy_allowed,
                )
                from ai_karen_engine.services.identity_vault.credential_vault_service import (
                    get_credential_vault_service,
                )

                denial = "personal_model_chat_admission_denied"
                if not personal_model_external_policy_allowed(get_expression_settings().policies):
                    raise PersonalModelAdmissionDenied(denial)
                try:
                    await context.revalidate_runtime_attachment_session()
                    candidate = await get_credential_vault_service().find_unambiguous_owned_model_key_candidate(
                        context=context, provider_id=model_selection.provider,
                        consented_model_id=model_selection.model,
                        expected_credential_id=model_selection.credential_id,
                    )
                except PermissionError:
                    raise PersonalModelAdmissionDenied(denial) from None
                if candidate != model_selection.credential_id:
                    raise PersonalModelAdmissionDenied(denial)
        lease = await self._repository.admit(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            transport_run_id=run_id,
            request_id=context.request_id or context.correlation_id,
            correlation_id=context.correlation_id,
            **({"submission_id": submission_id} if submission_id is not None else {}),
            **({"submitted_text": submitted_text} if submitted_text is not None else {}),
            **({"submitted_attachment_references": submitted_attachment_references}
               if submitted_attachment_references is not None else {}),
            **({"model_selection": model_selection} if model_selection is not None else {}),
        )
        if lease is None:
            raise ChatRunConflict("chat_run_already_exists")
        return lease

    async def request_cancel(
        self, context: ChatExecutionContext, *, run_id: str,
    ) -> Optional[str]:
        """Verify owner again; atomically signal the ONE scoped execution."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        return await self._repository.request_cancel(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            transport_run_id=run_id,
        )

    async def read_status(
        self, context: ChatExecutionContext, *, run_id: str,
    ) -> Optional[dict[str, Any]]:
        """Authenticate ownership again, then read the canonical run row."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        return await self._repository.read_status(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            transport_run_id=run_id,
        )

    async def read_submission_status(
        self, context: ChatExecutionContext, *, submission_id: str,
    ) -> Optional[dict[str, Any]]:
        """Reauthorize the owner before reading exact submission evidence."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        return await self._repository.read_submission_status(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            submission_id=submission_id,
        )

    async def read_submission_model_connection(
        self, context: ChatExecutionContext, *, submission_id: str,
    ) -> dict[str, Any]:
        """Owner-only selection recovery; current consent is not model availability."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        # Private credential locator metadata requires a fresh session witness.
        await context.revalidate_runtime_attachment_session()
        source, source_id, selection = await self._repository.read_submission_model_connection(
            tenant_id=context.tenant_id, user_id=context.user_id,
            conversation_id=context.require_conversation_id(), submission_id=submission_id,
        )
        connection_check = "not_applicable"
        if selection is not None and selection.scope == "personal":
            from ai_karen_engine.core.expression.settings import (
                get_expression_settings, personal_model_external_policy_allowed,
            )
            from ai_karen_engine.services.identity_vault.credential_vault_service import (
                get_credential_vault_service,
            )
            connection_check = "unavailable"
            if personal_model_external_policy_allowed(get_expression_settings().policies):
                candidate = await get_credential_vault_service().find_unambiguous_owned_model_key_candidate(
                    context=context, provider_id=selection.provider,
                    consented_model_id=selection.model, expected_credential_id=selection.credential_id,
                )
                if candidate == selection.credential_id:
                    connection_check = "current_consent"
        return {
            "binding_source": source, "source_submission_id": source_id,
            "model_connection_selection": selection,
            "connection_check": connection_check,
        }

    async def read_failed_draft_revision(
        self, context: ChatExecutionContext, *, submission_id: str,
    ) -> dict[str, Any]:
        """Observe eligibility and durable preparation; never grant execution."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        return await self._repository.read_failed_draft_revision(
            tenant_id=context.tenant_id, user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            submission_id=submission_id,
        )

    async def advance_failed_draft_revision(
        self, context: ChatExecutionContext, *, submission_id: str,
        submitted_text: str, attachment_references: list[dict[str, str]],
    ) -> Optional[int]:
        """Reauthorize explicit retry and delegate the exact revision CAS."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        return await self._repository.advance_failed_draft_revision(
            tenant_id=context.tenant_id, user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            submission_id=submission_id, submitted_text=submitted_text,
            attachment_references=attachment_references,
        )

    @staticmethod
    def _journal_safe_event(event: dict[str, Any]) -> dict[str, Any]:
        """Persist a source-free observation for revocable code presentations.

        Live delivery remains the original verified event. Durable AG-UI
        observations cannot replay bytes after a source is archived, deleted
        or its owner's permissions change. Keep the journal sequence and
        cursor consistent by writing a harmless marker, not skipping a row.
        """
        from ai_karen_engine.core.runtime.presentation_contract import (
            contains_revocable_code_artifact,
        )

        if (
            isinstance(event, dict)
            and event.get("type") == "CUSTOM"
            and event.get("name") == "karen.presentation.v1"
            and contains_revocable_code_artifact(event)
        ):
            return {
                "type": "CUSTOM",
                "name": "karen.presentation.withheld.v1",
                "value": {"reason": "revocable_code_not_replayable"},
            }
        return event

    async def append_observed_event(
        self, lease: ChatRunLease, event: dict[str, Any],
    ) -> int:
        """Append only journal-safe events, preserving the live wire payload."""
        safe_event = self._journal_safe_event(event)
        try:
            return await self._repository.append_projected_event(
                lease, event=safe_event,
            )
        except ValueError as exc:
            if (
                str(exc) == "chat_projection_run_not_active"
                and isinstance(safe_event, dict)
                and safe_event.get("type") not in {"RUN_FINISHED", "RUN_ERROR"}
                and await self._repository.cancel_requested(lease)
            ):
                raise ChatRunCancellationRequested("chat_run_cancel_requested") from None
            raise

    async def read_observed_events(
        self, context: ChatExecutionContext, *, run_id: str,
        after: int = 0, limit: int = 50,
    ) -> Optional[dict[str, Any]]:
        """Reauthorize an owner; read persisted observations without running AI."""
        context.require_authenticated_user()
        await get_conversation_runtime_gateway().require_owned_conversation(context)
        readback = await self._repository.read_projected_events(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            conversation_id=context.require_conversation_id(),
            transport_run_id=run_id,
            after=after,
            limit=limit,
        )
        if readback is None:
            return None
        # Journal appends already replace revocable code with a source-free
        # marker. Apply that *same* canonical rule on readback as well, so
        # preexisting/legacy rows cannot resurrect archived source on cursor
        # replay. Preserve sequence numbers and all terminal metadata.
        events = readback.get("events")
        if not isinstance(events, list):
            raise RuntimeError("invalid_chat_projection_replay_events")
        safe_events = []
        for entry in events:
            if not isinstance(entry, dict) or not isinstance(entry.get("event"), dict):
                raise RuntimeError("invalid_chat_projection_replay_event")
            safe_events.append({
                **entry,
                "event": self._journal_safe_event(entry["event"]),
            })
        return {**readback, "events": safe_events}

    async def fail_unstarted_event_journal(
        self, lease: ChatRunLease,
    ) -> bool:
        """Only a journal failure before inference may fail the owned run."""
        return await self._repository.finish(
            lease,
            status="failed",
            error_code="CHAT_EVENT_JOURNAL_UNAVAILABLE",
        )

    async def stream(
        self,
        chunks: AsyncIterator[ChatStreamChunk],
        *,
        lease: ChatRunLease,
    ) -> AsyncIterator[ChatStreamChunk]:
        """Renew while a model awaits I/O; commit terminal BEFORE forwarding it.

        A heartbeat timer works even if the model has not yielded a token. A
        failed/expired token cancels the active upstream await rather than
        allowing an unowned model result to announce completion.
        """
        terminal = False
        cleanup_attempted = False
        upstream_closed = False
        next_chunk: Optional[asyncio.Task[ChatStreamChunk]] = None
        last_heartbeat = time.monotonic()

        async def require_active_lease() -> None:
            if await self._repository.renew(lease):
                return
            if await self._repository.cancel_requested(lease):
                raise ChatRunCancellationRequested("chat_run_cancel_requested")
            # Atomic transcript commit may already have completed the run.
            # Continue waiting for its canonical COMPLETE receipt, and
            # validate both message identities before RUN_FINISHED.
            if await self._repository.completed(lease):
                return
            raise ChatRunLeaseLost("chat_run_lease_lost")

        async def close_upstream(*, strict: bool = False) -> None:
            nonlocal next_chunk, cleanup_attempted, upstream_closed
            # A failed cleanup is sticky. A later no-op aclose on a generator
            # which already raised during teardown is not cessation evidence.
            if cleanup_attempted:
                if strict and not upstream_closed:
                    raise ChatRunLeaseLost("chat_run_cleanup_unverified")
                return
            cleanup_attempted = True
            try:
                if next_chunk is not None:
                    task, next_chunk = next_chunk, None
                    if not task.done():
                        task.cancel()
                    owner = asyncio.current_task()
                    cancellation_count = owner.cancelling() if owner else 0
                    try:
                        await task
                    except asyncio.CancelledError:
                        # Distinguish the expected child cancellation from a
                        # new cancellation of the cleanup owner.
                        if not task.cancelled() or (
                            owner is not None and owner.cancelling() > cancellation_count
                        ):
                            raise
                    except StopAsyncIteration:
                        pass
                await chunks.aclose()
                upstream_closed = True
            except BaseException as exc:
                logger.warning(
                    "Chat run upstream cleanup unverified",
                    extra={
                        "execution_id": lease.execution_id,
                        "correlation_id": lease.correlation_id,
                        "error_type": type(exc).__name__,
                    },
                )
                if strict or not isinstance(exc, Exception):
                    raise

        try:
            while True:
                next_chunk = asyncio.create_task(anext(chunks))
                while not next_chunk.done():
                    done, _ = await asyncio.wait(
                        {next_chunk}, timeout=_heartbeat_seconds()
                    )
                    if not done:
                        await require_active_lease()
                        last_heartbeat = time.monotonic()
                try:
                    chunk = await next_chunk
                except StopAsyncIteration:
                    break
                finally:
                    next_chunk = None

                # Fast streams need periodic checks as well as blocked-provider
                # timeouts; otherwise cancellation may be delayed indefinitely.
                if time.monotonic() - last_heartbeat >= _heartbeat_seconds():
                    await require_active_lease()
                    last_heartbeat = time.monotonic()

                # A stopped task can yield one last chunk while stop wins the
                # finality race. Do not project its completion or extra data.
                if chunk.type in {ChatStreamEventType.COMPLETE, ChatStreamEventType.ERROR}:
                    if await self._repository.cancel_requested(lease):
                        raise ChatRunCancellationRequested("chat_run_cancel_requested")

                # A correlation identifier supplied by an upstream chunk is
                # not proof that it belongs to this admitted, scoped lease.
                # Reject even a syntactically valid foreign identifier before
                # forwarding text, tools, error events, or completion.
                if chunk.correlation_id != lease.correlation_id:
                    raise ChatRunLeaseLost("chat_run_correlation_mismatch")

                # Revocable rich presentations are emitted only after a fresh
                # owner/lease check, even on streams faster than the heartbeat.
                # A stop or stolen lease must not expose a queued source card.
                # Leave the existing heartbeat and terminal authority intact.
                if chunk.type == ChatStreamEventType.PRESENTATION:
                    await require_active_lease()
                    last_heartbeat = time.monotonic()

                if chunk.type == ChatStreamEventType.ERROR:
                    await close_upstream(strict=True)
                    terminal_error_code = _validated_terminal_error_code(chunk)
                    if not await self._repository.finish(
                        lease, status="failed", error_code=terminal_error_code
                    ):
                        if await self._repository.cancel_requested(lease):
                            raise ChatRunCancellationRequested("chat_run_cancel_requested")
                        raise ChatRunLeaseLost("chat_run_lease_lost")
                    terminal = True
                    yield chunk
                    break

                if chunk.type == ChatStreamEventType.COMPLETE:
                    meta = chunk.metadata if isinstance(chunk.metadata, dict) else {}
                    gated = meta.get("status") == "gate" or meta.get(
                        "error_code"
                    ) == "CHAT_RUNTIME_GATED"
                    persistence_status = meta.get("transcript_persistence_status")
                    # Only the canonical transcript owner's string receipts
                    # can claim durability. A malformed list/dict must fail
                    # closed, not raise TypeError and obscure the actual cause.
                    persisted = (
                        isinstance(persistence_status, str)
                        and persistence_status in {"persisted", "already_persisted"}
                    )
                    if not gated and persistence_status == "unverified":
                        # The commit may already be durable. Do not attempt a
                        # failed/cancelled transition or manufacture a receipt.
                        terminal = True
                        yield ChatStreamChunk(
                            type=ChatStreamEventType.ERROR,
                            content="Chat persistence is unverified. Check saved history and run status before sending again.",
                            correlation_id=lease.correlation_id,
                            metadata={
                                "error_code": "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED",
                                "transcript_persistence_status": "unverified",
                                "requires_retry": False,
                            },
                        )
                        break
                    error_code = (
                        "CHAT_RUNTIME_GATED" if gated else
                        "CHAT_TRANSCRIPT_NOT_PERSISTED" if not persisted else None
                    )
                    if not error_code:
                        user_message_id = meta.get("user_message_id")
                        assistant_message_id = meta.get("assistant_message_id")
                        committed = (
                            isinstance(user_message_id, str)
                            and isinstance(assistant_message_id, str)
                            and await self._repository.committed_turn(
                                lease,
                                user_message_id=user_message_id,
                                assistant_message_id=assistant_message_id,
                            )
                        )
                        if not committed:
                            if await self._repository.cancel_requested(lease):
                                raise ChatRunCancellationRequested("chat_run_cancel_requested")
                            raise ChatRunLeaseLost("chat_run_atomic_commit_not_verified")
                    else:
                        await close_upstream(strict=True)
                        if not await self._repository.finish(
                            lease, status="failed", error_code=error_code,
                        ):
                            if await self._repository.cancel_requested(lease):
                                raise ChatRunCancellationRequested("chat_run_cancel_requested")
                            raise ChatRunLeaseLost("chat_run_lease_lost")
                    terminal = True
                    if error_code:
                        yield ChatStreamChunk(
                            type=ChatStreamEventType.ERROR,
                            content=(
                                "The chat runtime is currently not accepting execution. "
                                "Check maintenance or runtime status, then try again."
                                if gated else
                                "Chat response could not be confirmed in saved history."
                            ),
                            correlation_id=lease.correlation_id,
                            metadata={"error_code": error_code},
                        )
                    else:
                        yield chunk
                    break

                yield chunk

            if not terminal:
                await close_upstream(strict=True)
                terminal = await self._repository.finish(
                    lease,
                    status="failed",
                    error_code="CHAT_SSE_MISSING_TERMINAL",
                )
                if not terminal and await self._repository.cancel_requested(lease):
                    raise ChatRunCancellationRequested("chat_run_cancel_requested")
                raise ChatRunLeaseLost("chat_run_missing_terminal")
        except ChatRunCancellationRequested:
            await close_upstream(strict=True)
            if not await self._repository.finish(
                lease, status="cancelled", error_code="CHAT_STREAM_CANCELLED",
            ):
                raise ChatRunLeaseLost("chat_run_lease_lost")
            terminal = True
            get_structured_logger().log_event(
                event="chat_run_cancelled",
                user_id=lease.user_id,
                details={
                    "tenant_id": lease.tenant_id,
                    "conversation_id": lease.conversation_id,
                    "execution_id": lease.execution_id,
                    "request_id": lease.request_id,
                    "correlation_id": lease.correlation_id,
                    "status": "cancelled",
                },
            )
            raise
        except NativeRetirementUnverified:
            # Do not release the unresolved admission fence. Lease expiry
            # will project interruption/orphaning, never cancellation success.
            await close_upstream(strict=True)
            raise
        except BaseException as exc:
            # Connection cancellation must not become a successful assistant
            # turn. The runtime generator itself owns provider cleanup.
            # ASGI disconnects cancel an AnyIO scope at every checkpoint.
            # Shield retirement AND the fenced terminal transaction together;
            # shielding only the child await leaves the durable run unresolved.
            with anyio.CancelScope(shield=True):
                if not terminal and (not cleanup_attempted or upstream_closed):
                    await close_upstream(strict=True)
                    try:
                        await self._repository.finish(
                            lease,
                            status="cancelled" if isinstance(
                                exc, (asyncio.CancelledError, GeneratorExit)
                            ) else "failed",
                            error_code=(
                                "CHAT_STREAM_CANCELLED"
                                if isinstance(exc, (asyncio.CancelledError, GeneratorExit))
                                else "CHAT_RUN_LEASE_LOST"
                            ),
                        )
                    except Exception as cleanup_exc:
                        logger.error(
                            "Chat run terminal cleanup failed",
                            extra={
                                "execution_id": lease.execution_id,
                                "correlation_id": lease.correlation_id,
                                "error_type": type(cleanup_exc).__name__,
                            },
                        )
            raise
        finally:
            with anyio.CancelScope(shield=True):
                await close_upstream()


def get_chat_run_coordinator() -> ChatRunCoordinator:
    """Construct a stateless coordinator; PostgreSQL is the only shared store."""
    return ChatRunCoordinator()
