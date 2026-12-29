"""Canonical execution adapters for durable automation definitions.

This service owns product-level task/job lifecycle transitions and scheduled
principal revalidation. It never selects providers or executes agents directly;
saved task content always reaches ChatRuntime through execute_task_definition.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
import logging
import uuid
from urllib.parse import urlsplit
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.auth.auth_service import get_auth_service
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.config.runtime import get_runtime_settings
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionResult,
    ChatExecutionStatus,
)
from ai_karen_engine.core.runtime.outcome.contracts import project_governed_tool_receipt
from ai_karen_engine.core.runtime.outcome.store import get_outcome_store
from ai_karen_engine.core.runtime.task_output_verification import assess_structured_output
from ai_karen_engine.core.runtime.task_execution import (
    build_task_execution_context, execute_task_definition,
)
from ai_karen_engine.persistence.repositories.automation_repository import (
    SqlAutomationRepository,
    TaskExecutionRequestConflict,
    get_automation_repository,
)
from ai_karen_engine.services.automation.claim_lease import (
    ClaimLeaseLost,
    run_with_claim_heartbeat,
)
from ai_karen_engine.services.auth.auth_service import UserStatus
from ai_karen_engine.services.auth.fresh_user_lookup import get_fresh_user_by_id


class AutomationExecutionError(RuntimeError):
    """Automation target reached runtime but did not complete successfully."""


class AutomationReviewConflict(AutomationExecutionError):
    """Review has already happened or the requested attempt is no longer current."""


class AutomationReviewForbidden(PermissionError):
    """Only the authenticated task creator can attest to completion."""


class AutomationTaskExecutionForbidden(PermissionError):
    """The original or current principal cannot start an owned task."""


class AutomationTaskBusy(AutomationExecutionError):
    """A task already has a live owner or an unreconciled legacy owner."""


class AutomationTaskAwaitingReview(AutomationTaskBusy):
    """The previous deliverable is terminal but still awaiting human review.

    A durable product state, not a transient conflict: the schedule can advance
    and record the occurrence as blocked while acceptance stays with a reviewer.
    """


def claim_busy_error(
    task: Optional[Dict[str, Any]],
) -> AutomationExecutionError | AutomationTargetNotFound:
    """Classify why a task could not start a new occurrence."""
    if task is None:
        return AutomationTargetNotFound("Task not found")
    if str(task.get("status") or "") == "ReviewRequired":
        return AutomationTaskAwaitingReview(
            "The previous deliverable is awaiting review; no new occurrence was started"
        )
    return AutomationTaskBusy("Task has an active or unreconciled execution claim")


class ScheduledSourceClaimLost(ClaimLeaseLost, AutomationExecutionError):
    """The persisted scheduler source cannot authorize target admission."""


@dataclass(frozen=True)
class ScheduledSourceClaim:
    kind: str
    row_id: str
    claim_token: str


class AutomationTaskClaimLost(ClaimLeaseLost, AutomationExecutionError):
    """A stale or expired owner cannot publish the current task result."""


logger = logging.getLogger(__name__)


class AutomationTargetNotFound(LookupError):
    """Automation target does not exist in the tenant."""


class AutomationPrincipalUnavailable(PermissionError):
    """Saved schedule owner is no longer an authorized active principal."""


@dataclass(frozen=True)
class SavedTaskExecution:
    task: Dict[str, Any]
    result: ChatExecutionResult


def _role_values(roles: Any) -> list[str]:
    return [str(getattr(role, "value", role)) for role in (roles or [])]


async def resolve_scheduled_principal(
    *,
    user_id: str,
    tenant_id: str,
    db_session: Optional[AsyncSession] = None,
) -> UserData:
    """Resolve fresh authority; lock the account for transactional admission."""
    auth = await get_auth_service()
    if db_session is None:
        account = await get_fresh_user_by_id(
            auth, user_id=user_id, tenant_id=tenant_id,
        )
    else:
        account = await auth.lock_user_account_in_transaction(
            user_id=user_id, tenant_id=tenant_id, db_session=db_session,
        )
    if account is None:
        raise AutomationPrincipalUnavailable("Schedule owner no longer exists in tenant")
    if account.status != UserStatus.ACTIVE:
        raise AutomationPrincipalUnavailable("Schedule owner is not active")
    if str(account.tenant_id or "") != str(tenant_id):
        raise AutomationPrincipalUnavailable("Schedule owner tenant changed")
    principal = UserData(
        user_id=account.id,
        email=account.email,
        username=account.username,
        roles=_role_values(account.roles),
        permissions=[
            str(item)
            for item in (getattr(account, "permissions", None) or [])
            if str(item).strip()
        ],
        tenant_id=account.tenant_id,
        full_name=account.full_name,
        preferences=dict(account.preferences or {}),
        is_active=True,
        is_verified=bool(account.is_verified),
    )
    if not principal.permissions:
        try:
            perms = get_rbac_manager().get_user_permissions(principal)
            principal.permissions = sorted(str(getattr(p, "value", p)) for p in perms)
        except Exception:
            principal.permissions = []
    return principal


def bounded_evidence_ref(value: Any) -> Optional[str]:
    """Bounded observable identifier, shared by runtime receipts and job step results."""
    if not isinstance(value, str):
        return None
    return value[:160] if value.strip() else None


def bounded_source_ref(value: Any) -> Dict[str, Optional[str]]:
    """One inspectable source reference; identical shaping to the task result receipt."""
    if not isinstance(value, dict):
        return {"title": None, "url": None}
    title = value.get("title") or value.get("name")
    title = title[:240] if isinstance(title, str) else None
    url = value.get("url")
    if isinstance(url, str):
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"https", "http"}
                or not parsed.hostname
                or len(url) > 1600
                or parsed.username
                or parsed.password
            ):
                url = None
        except ValueError:
            url = None
    else:
        url = None
    return {"title": title, "url": url}


def _runtime_result_receipt(result: ChatExecutionResult) -> Dict[str, Any]:
    """Capture observable runtime output, never model claims of goal completion."""
    answer = result.answer or ""
    metadata = result.metadata
    max_chars = get_runtime_settings().task_verification.max_answer_chars
    if not 2400 <= max_chars <= 262144:
        raise AutomationExecutionError("Task verification answer limit is invalid")

    return {
        "runtime_status": result.status.value,
        "correlation_id": bounded_evidence_ref(metadata.correlation_id),
        "response_id": bounded_evidence_ref(metadata.response_id),
        "assistant_message_id": bounded_evidence_ref(metadata.assistant_message_id),
        "conversation_id": bounded_evidence_ref(metadata.conversation_id),
        "response_source": bounded_evidence_ref(metadata.response_source),
        "actual_provider": bounded_evidence_ref(metadata.actual_provider),
        "actual_model": bounded_evidence_ref(metadata.actual_model),
        "degraded_mode": bool(metadata.degraded_mode),
        "answer_preview": answer[:2400],
        "answer_text": answer[:max_chars],
        "answer_truncated": len(answer) > max_chars,
        "artifact_count": len(result.artifacts),
        "attachment_count": len(result.attachments),
        "source_count": len(result.sources),
        "source_refs_truncated": len(result.sources) > 20,
        "sources": [bounded_source_ref(item) for item in result.sources[:20]],
        "citation_count": len(result.citations),
        "independently_verified": False,
    }


async def list_saved_task_tool_receipts(
    task_id: str,
    *,
    user: UserData,
    execution_id: str,
    limit: int = 50,
    repository: Optional[SqlAutomationRepository] = None,
) -> list[Dict[str, Any]]:
    """Inspect exact-attempt Medusa bridge receipts, never model-origin proof."""
    tenant_id = str(user.tenant_id or "").strip()
    user_id = str(user.user_id or "").strip()
    if not tenant_id or tenant_id == "default" or not user_id:
        raise AutomationReviewForbidden("Authenticated identity is required")
    try:
        attempt = str(uuid.UUID(execution_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Task execution_id must be a UUID") from exc

    repo = repository or get_automation_repository()
    task = await repo.get_task(task_id, tenant_id, created_by=user_id)
    if task is None or str(task.get("created_by") or "") != user_id:
        raise AutomationTargetNotFound("Task not found")
    if str(task.get("executionId") or "") != attempt:
        raise AutomationReviewConflict("Selected task attempt is no longer current")
    request_id = (task.get("resultReceipt") or {}).get("execution_request_id")
    if not isinstance(request_id, str) or not request_id:
        # Historic/legacy attempts lack this link. No invented correlations.
        return []
    events = await get_outcome_store().list_governed_tool_receipts_async(
        trajectory_id=request_id, tenant_id=tenant_id,
        user_id=user_id, limit=limit,
    )
    return [project_governed_tool_receipt(event) for event in events]


async def list_saved_task_reviews(
    task_id: str,
    *,
    user: UserData,
    limit: int = 50,
    repository: Optional[SqlAutomationRepository] = None,
) -> list[Dict[str, Any]]:
    """Read durable review receipts only for the authenticated task creator."""
    tenant_id = str(user.tenant_id or "").strip()
    user_id = str(user.user_id or "").strip()
    if not tenant_id or tenant_id == "default" or not user_id:
        raise AutomationReviewForbidden("Authenticated identity is required")
    repo = repository or get_automation_repository()
    task = await repo.get_task(task_id, tenant_id, created_by=user_id)
    if task is None or str(task.get("created_by") or "") != user_id:
        raise AutomationTargetNotFound("Task not found")
    events = await get_outcome_store().list_task_reviews_async(
        task_id, tenant_id=tenant_id, user_id=user_id, limit=limit,
    )
    # The list contract deliberately excludes the answer, tenant metadata
    # and raw event payload, and does not delegate an unscoped store query.
    return [
        {
            "outcome_id": event["outcome_id"],
            "execution_id": event["execution_id"],
            "decision": event["decision"],
            "status": "Success" if event["decision"] == "approve" else "Rejected",
            "review_note": event.get("review_note") or "",
            "reviewed_at": event["reviewed_at"],
            "acceptance_criteria": event.get("acceptance_criteria") or "",
            "receipt_sha256": event["receipt_sha256"],
            "result_receipt": event.get("result_receipt") or {},
            "correlation_id": event.get("correlation_id"),
            "human_attestation": True,
            "independently_verified": False,
        }
        for event in events
    ]


async def review_saved_task(
    task_id: str,
    *,
    user: UserData,
    execution_id: str,
    decision: str,
    note: str = "",
    repository: Optional[SqlAutomationRepository] = None,
) -> Dict[str, Any]:
    """Human verification, guarded by current attempt identity and task owner."""
    tenant_id = str(user.tenant_id or "").strip()
    user_id = str(user.user_id or "").strip()
    if not tenant_id or tenant_id == "default" or not user_id:
        raise AutomationReviewForbidden("Authenticated identity is required")
    if decision not in {"approve", "reject"}:
        raise ValueError("Review decision must be approve or reject")
    if len(note) > 2000:
        raise ValueError("Review note is too long")
    try:
        normalized_attempt = str(uuid.UUID(execution_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Review execution_id must be a UUID") from exc
    repo = repository or get_automation_repository()
    task = await repo.get_task(task_id, tenant_id, created_by=user_id)
    if task is None:
        raise AutomationTargetNotFound("Task not found")
    if str(task.get("created_by") or "") != user_id:
        raise AutomationReviewForbidden("Only the task creator can review outcomes")
    if (
        task.get("status") != "ReviewRequired"
        or str(task.get("executionId") or "") != normalized_attempt
    ):
        raise AutomationReviewConflict("The selected task attempt is not reviewable")
    if decision == "approve":
        receipt = task.get("resultReceipt") or {}
        if task.get("verificationContract") and (
            (receipt.get("machine_verification") or {}).get("status") != "passed"
        ):
            raise AutomationReviewConflict(
                "Declared machine output check has not passed"
            )
        if (
            not receipt.get("answer_text")
            or receipt.get("answer_truncated") is not False
            or receipt.get("source_refs_truncated") is not False
            or int(receipt.get("artifact_count") or 0) > 0
            or int(receipt.get("attachment_count") or 0) > 0
            or len(receipt.get("sources") or []) != int(receipt.get("source_count") or 0)
        ):
            raise AutomationReviewConflict(
                "Complete reviewer-accessible output is required for approval"
            )
    reviewed = await repo.review_task(
        task_id, tenant_id, user_id=user_id, execution_id=normalized_attempt,
        decision=decision, note=note,
    )
    if reviewed is None:
        raise AutomationReviewConflict("The task attempt was already reviewed or replaced")
    receipt = task.get("resultReceipt") or {}
    scheduled_cron_id = bounded_evidence_ref(receipt.get("scheduled_cron_id"))
    sync_cron = getattr(repo, "sync_cron_after_task_review", None)
    if scheduled_cron_id and callable(sync_cron):
        try:
            await sync_cron(
                task_id,
                tenant_id,
                created_by=user_id,
                cron_id=scheduled_cron_id,
                execution_id=normalized_attempt,
                decision=decision,
            )
        except Exception:
            logger.warning(
                "automation.task.review_cron_sync_failed",
                extra={
                    "task_id": task_id, "tenant_id": tenant_id,
                    "user_id": user_id, "cron_id": scheduled_cron_id,
                    "execution_id": normalized_attempt, "decision": decision,
                },
                exc_info=True,
            )
    logger.info(
        "automation.task.review_decided",
        extra={
            "task_id": task_id, "tenant_id": tenant_id, "user_id": user_id,
            "execution_id": normalized_attempt, "decision": decision,
            "status": reviewed["status"],
        },
    )
    return reviewed


def _require_saved_task_execution(user: UserData) -> None:
    """Definition creation, ownership and task execution are separate grants."""
    if (
        user.is_active is not True
        or user.is_verified is not True
        or not get_rbac_manager().has_permission(
            user, Permission.TASK_DEFINITION_EXECUTE_OWN,
        )
    ):
        raise AutomationTaskExecutionForbidden("saved_task_execution_not_authorized")


async def _revalidate_saved_task_execution(
    user: UserData, *, db_session: AsyncSession,
) -> None:
    """Fence current account authority inside the execution claim transaction.

    Fresh privileges cannot augment the original invocation. This account-row
    fence does not certify an active session or authorize agent tools.
    """
    _require_saved_task_execution(user)
    try:
        fresh = await resolve_scheduled_principal(
            user_id=str(user.user_id), tenant_id=str(user.tenant_id),
            db_session=db_session,
        )
    except AutomationPrincipalUnavailable as exc:
        raise AutomationTaskExecutionForbidden("saved_task_principal_unavailable") from exc
    except Exception as exc:
        raise AutomationExecutionError("Saved task authorization unavailable") from exc
    _require_saved_task_execution(fresh)
    manager = get_rbac_manager()
    if (
        str(fresh.user_id) != str(user.user_id)
        or str(fresh.tenant_id) != str(user.tenant_id)
        or not set(_role_values(user.roles)).issubset(_role_values(fresh.roles))
        or not manager.get_user_permissions(user).issubset(manager.get_user_permissions(fresh))
    ):
        raise AutomationTaskExecutionForbidden("saved_task_principal_authority_changed")


async def execute_saved_task(
    task_id: str,
    *,
    user: UserData,
    idempotency_key: uuid.UUID,
    request_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    repository: Optional[SqlAutomationRepository] = None,
) -> SavedTaskExecution:
    """Manual admission requires an original session and explicit request key."""
    if not isinstance(idempotency_key, uuid.UUID) or idempotency_key.version != 4:
        raise ValueError("A UUIDv4 execution request key is required")
    return await _execute_saved_task(
        task_id, user=user, request_id=request_id, correlation_id=correlation_id,
        repository=repository, require_session=True, idempotency_key=idempotency_key,
    )


def owned_execution_claim_settings() -> tuple[int, int]:
    settings = get_runtime_settings().timeouts
    lease = settings.saved_task_claim_lease_seconds
    heartbeat = settings.saved_task_claim_heartbeat_seconds
    if lease < 30 or heartbeat < 1 or 2 * heartbeat >= lease:
        raise AutomationExecutionError("Invalid saved execution claim configuration")
    return lease, heartbeat


def owned_execution_authorizer(
    user: UserData, *, context: Optional[ChatExecutionContext],
) -> Callable[[AsyncSession], Awaitable[None]]:
    """One authorization contract for owned tasks and multi-step jobs."""
    _require_saved_task_execution(user)

    async def authorize(db_session: AsyncSession) -> None:
        if context is None:
            await _revalidate_saved_task_execution(user, db_session=db_session)
            return
        if context.authenticated_user is not user:
            raise AutomationTaskExecutionForbidden("saved_task_principal_authority_changed")
        try:
            await context.revalidate_runtime_task_execution_session(db_session=db_session)
        except PermissionError as exc:
            raise AutomationTaskExecutionForbidden("saved_task_session_not_authorized") from exc
        except Exception as exc:
            raise AutomationExecutionError("Saved task session authorization unavailable") from exc

    return authorize


def scheduled_occurrence_key(
    *, tenant_id: str, owner_id: str, source_id: str, due_at: datetime,
) -> uuid.UUID:
    """Stable identity for the same persisted cron due instant, not its lease."""
    if not all(isinstance(value, str) and value.strip() for value in (
        tenant_id, owner_id, source_id,
    )) or tenant_id == "default":
        raise ValueError("Explicit scheduled occurrence scope required")
    if not isinstance(due_at, datetime) or due_at.utcoffset() is None:
        raise ValueError("Scheduled occurrence requires a timezone-aware due instant")
    return uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([
        "ai-karen:scheduled-occurrence:v1", tenant_id, owner_id, source_id,
        due_at.astimezone(timezone.utc).isoformat(timespec="microseconds"),
    ], separators=(",", ":")))


def legacy_queue_occurrence_key(
    *, tenant_id: str, owner_id: str, item_id: str,
) -> uuid.UUID:
    """Compatibility for already-persisted queue items without a due instant."""
    if not all(isinstance(value, str) and value.strip() for value in (
        tenant_id, owner_id, item_id,
    )) or tenant_id == "default":
        raise ValueError("Explicit legacy queue identity required")
    return uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([
        "ai-karen:legacy-queue-occurrence:v1", tenant_id, owner_id, item_id,
    ], separators=(",", ":")))


def scheduled_source_authorizer(
    source_claim: Optional[ScheduledSourceClaim], *, user: UserData, job_type: str,
    target_id: str, occurrence_key: uuid.UUID,
) -> Callable[[AsyncSession], Awaitable[None]]:
    """Validate and lock persisted source in the target's own transaction.

    Worker-supplied scope is only a lookup hint. Recompute the stable identity
    from the locked row; never trust a payload to authorize a different target.
    """
    if (
        not isinstance(source_claim, ScheduledSourceClaim)
        or source_claim.kind not in ("cron", "queue")
        or not source_claim.row_id
        or not isinstance(occurrence_key, uuid.UUID)
        or occurrence_key.version != 5
    ):
        raise ScheduledSourceClaimLost("Scheduled execution requires a durable source claim")
    try:
        token = str(uuid.UUID(source_claim.claim_token))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ScheduledSourceClaimLost("Invalid scheduler claim identity") from exc

    tenant_id, owner_id = str(user.tenant_id), str(user.user_id)
    expected_kind = "Job" if job_type in ("Job", "Sequence") else job_type

    async def authorize(session: AsyncSession) -> None:
        if not session.in_transaction():
            raise ScheduledSourceClaimLost("Scheduler source requires target transaction")
        if source_claim.kind == "cron":
            record = await SqlAutomationRepository.lock_cron_dispatch_claim(
                session, cron_id=source_claim.row_id, claim_token=token,
                tenant_id=tenant_id, created_by=owner_id,
            )
            if record is None:
                raise ScheduledSourceClaimLost("Cron source claim expired or changed")
            actual_kind = record["job_type"]
            actual_target = record["target_id"]
            key = scheduled_occurrence_key(
                tenant_id=tenant_id, owner_id=owner_id,
                source_id=source_claim.row_id, due_at=record["next_run_at"],
            )
        else:
            from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient

            payload = await PostgresQueueClient.lock_automation_dispatch_claim(
                session, item_id=source_claim.row_id, claim_token=token, tenant_id=tenant_id,
            )
            if (
                not isinstance(payload, dict)
                or payload.get("tenant_id") != tenant_id
                or payload.get("created_by") != owner_id
            ):
                raise ScheduledSourceClaimLost("Queue source claim expired or scope changed")
            actual_kind, actual_target = payload.get("job_type"), payload.get("target_id")
            try:
                if "due_at" in payload or "occurrence_key" in payload:
                    key = scheduled_occurrence_key(
                        tenant_id=tenant_id, owner_id=owner_id,
                        source_id=str(payload.get("cron_id") or source_claim.row_id),
                        due_at=datetime.fromisoformat(payload["due_at"]),
                    )
                    if str(key) != payload["occurrence_key"]:
                        raise ValueError("Mismatched persisted occurrence")
                else:
                    key = legacy_queue_occurrence_key(
                        tenant_id=tenant_id, owner_id=owner_id, item_id=source_claim.row_id,
                    )
            except (KeyError, TypeError, ValueError) as exc:
                raise ScheduledSourceClaimLost("Invalid persisted queue occurrence") from exc
        if actual_kind in ("Job", "Sequence"):
            actual_kind = "Job"
        if actual_kind != expected_kind or actual_target != target_id or key != occurrence_key:
            raise ScheduledSourceClaimLost("Scheduler source target or occurrence changed")

    return authorize


async def enqueue_claimed_cron_occurrence(
    *, source_claim: ScheduledSourceClaim, user: UserData,
    occurrence_key: uuid.UUID,
) -> str:
    """Persist one claimed cron occurrence, without executing its target.

    The account, cron source and queue insertion share one transaction. A
    reclaimed occurrence returns the existing identical queue receipt.
    """
    from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
    from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient
    from ai_karen_engine.services.database.repositories.queue_client import QueueItem

    if not isinstance(source_claim, ScheduledSourceClaim) or source_claim.kind != "cron":
        raise ScheduledSourceClaimLost("Cron enqueue requires a persisted source")
    try:
        token = str(uuid.UUID(source_claim.claim_token))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ScheduledSourceClaimLost("Invalid cron source identity") from exc
    tenant_id, owner_id = str(user.tenant_id), str(user.user_id)
    authorize = owned_execution_authorizer(user, context=None)

    async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
        await authorize(session)

        async def read_source() -> Dict[str, Any]:
            row = await SqlAutomationRepository.lock_cron_dispatch_claim(
                session, cron_id=source_claim.row_id, claim_token=token,
                tenant_id=tenant_id, created_by=owner_id, action="enqueue",
            )
            if row is None or scheduled_occurrence_key(
                tenant_id=tenant_id, owner_id=owner_id,
                source_id=source_claim.row_id, due_at=row["next_run_at"],
            ) != occurrence_key:
                raise ScheduledSourceClaimLost("Cron enqueue source expired or changed")
            return row

        row = await read_source()
        if row["job_type"] not in ("Task", "Job", "Sequence") or not row["target_id"]:
            raise AutomationExecutionError("Invalid persisted cron target")
        now = datetime.now(timezone.utc)
        item = QueueItem(
            id=f"cron-occurrence:{occurrence_key}", queue="automation",
            tenant_id=tenant_id, created_at=now, available_at=now,
            payload={
                "cron_id": source_claim.row_id,
                "target_id": row["target_id"],
                "job_type": row["job_type"],
                "tenant_id": tenant_id,
                "created_by": owner_id,
                "trigger": "cron",
                "due_at": row["next_run_at"].astimezone(timezone.utc).isoformat(timespec="microseconds"),
                "occurrence_key": str(occurrence_key),
            },
        )
        item_id = await PostgresQueueClient.persist_cron_occurrence(session, item)
        if await read_source() != row:
            raise ScheduledSourceClaimLost("Cron enqueue source changed during persistence")
        from ai_karen_engine.services.automation.cron_outcomes import build_cron_outcome

        correlation_id = f"automation:{occurrence_key}"
        await SqlAutomationRepository.record_cron_enqueue_in_transaction(
            session,
            cron_id=source_claim.row_id,
            claim_token=token,
            tenant_id=tenant_id,
            created_by=owner_id,
            correlation_id=correlation_id,
            enqueued_outcome=build_cron_outcome(
                "occurrence_enqueued",
                correlation_id=correlation_id,
            ),
        )
        return item_id


async def _execute_scheduled_saved_task(
    task_id: str,
    *,
    user: UserData,
    occurrence_key: uuid.UUID,
    source_claim: ScheduledSourceClaim,
    scheduled_cron_id: Optional[str] = None,
    request_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    repository: Optional[SqlAutomationRepository] = None,
) -> SavedTaskExecution:
    """Internal scheduler adapter: fresh account authority, no synthetic session."""
    if not isinstance(occurrence_key, uuid.UUID) or occurrence_key.version != 5:
        raise ValueError("A stable scheduled occurrence key is required")
    return await _execute_saved_task(
        task_id, user=user, request_id=request_id, correlation_id=correlation_id,
        repository=repository, require_session=False, idempotency_key=occurrence_key,
        source_claim=source_claim, scheduled_cron_id=scheduled_cron_id,
    )


async def _execute_saved_task(
    task_id: str, *, user: UserData, request_id: Optional[str],
    correlation_id: Optional[str], repository: Optional[SqlAutomationRepository],
    require_session: bool, idempotency_key: uuid.UUID,
    source_claim: Optional[ScheduledSourceClaim] = None,
    scheduled_cron_id: Optional[str] = None,
) -> SavedTaskExecution:
    """One durable execution lifecycle for manual and scheduled invocations."""
    repo = repository or get_automation_repository()
    tenant_id = str(user.tenant_id or "").strip()
    user_id = str(user.user_id or "").strip()
    if not tenant_id or tenant_id == "default" or not user_id:
        raise AutomationExecutionError("Authenticated tenant and user are required")

    _require_saved_task_execution(user)

    lease_seconds, heartbeat_seconds = owned_execution_claim_settings()

    # Caller must own the task before acquiring an execution lease.
    # The SQL claim repeats this authorization condition atomically.
    owned = await repo.get_task(task_id, tenant_id, created_by=user_id)
    if owned is None:
        raise AutomationTargetNotFound("Task not found")
    resolved_request_id = request_id or f"task:{task_id}:{uuid.uuid4()}"
    resolved_correlation_id = correlation_id or resolved_request_id
    context = build_task_execution_context(
        task_id, user=user, request_id=resolved_request_id,
        correlation_id=resolved_correlation_id,
    ) if require_session else None

    authorize_claim = owned_execution_authorizer(user, context=context)
    authorize_source = None if require_session else scheduled_source_authorizer(
        source_claim, user=user, job_type="Task", target_id=task_id,
        occurrence_key=idempotency_key,
    )

    claim_token = str(uuid.uuid4())
    task = await repo.mark_task_running(
        task_id, tenant_id,
        claim_token=claim_token, lease_seconds=lease_seconds,
        created_by=user_id, authorize_claim=authorize_claim,
        idempotency_key=idempotency_key,
        **({"authorize_source": authorize_source} if authorize_source is not None else {}),
    )
    if task is None:
        raise claim_busy_error(await repo.get_task(task_id, tenant_id, created_by=user_id))

    async def renew() -> bool:
        return await repo.renew_task_claim(
            task_id, tenant_id,
            claim_token=claim_token, lease_seconds=lease_seconds,
        )

    try:
        result = await run_with_claim_heartbeat(
            execute_task_definition(
                task,
                user=user,
                request_id=resolved_request_id,
                correlation_id=resolved_correlation_id,
                **({"context": context} if context is not None else {}),
            ),
            renew=renew,
            heartbeat_seconds=heartbeat_seconds,
            lost_error=AutomationTaskClaimLost,
            lost_message="Saved task execution lost its durable ownership",
        )
    except asyncio.CancelledError:
        try:
            await repo.complete_task(
                task_id, tenant_id, claim_token=claim_token,
                status="Failed", last_error="Task execution cancelled",
                result_receipt={"execution_request_id": resolved_request_id},
            )
        except Exception:
            logger.exception(
                "automation.task.cancel_finalization_failed",
                extra={"task_id": task_id, "tenant_id": tenant_id,
                       "correlation_id": resolved_correlation_id},
            )
        raise
    except AutomationTaskClaimLost:
        # Never let an expired owner update the latest task state.
        raise
    except Exception as exc:
        failed = await repo.complete_task(
            task_id, tenant_id, claim_token=claim_token,
            status="Failed", last_error=type(exc).__name__,
            result_receipt={"execution_request_id": resolved_request_id},
        )
        if failed is None:
            raise AutomationTaskClaimLost(
                "Task failed after its execution claim was lost"
            ) from exc
        raise

    successful = (
        result.status in {ChatExecutionStatus.OK, ChatExecutionStatus.DEGRADED}
        and bool(result.answer.strip())
    )
    receipt_payload: Dict[str, Any] = {
        **_runtime_result_receipt(result),
        "execution_request_id": resolved_request_id,
        "machine_verification": assess_structured_output(
            task.get("verificationContract"),
            result.structured_content,
            runtime_status=result.status.value,
            degraded=bool(result.metadata.degraded_mode),
        ),
    }
    safe_cron_id = bounded_evidence_ref(scheduled_cron_id)
    if safe_cron_id:
        receipt_payload["scheduled_cron_id"] = safe_cron_id
    completed = await repo.complete_task(
        task_id, tenant_id,
        claim_token=claim_token,
        status="ReviewRequired" if successful else "Failed",
        last_error=(
            None if successful else
            "runtime_gate" if result.status == ChatExecutionStatus.GATE
            else "runtime_execution_failed"
        ),
        runtime_task_id=result.metadata.correlation_id,
        result_receipt=receipt_payload,
    )
    if completed is None:
        raise AutomationTaskClaimLost(
            "Task result rejected because its execution claim expired or changed"
        )
    if not successful:
        raise AutomationExecutionError("Task execution was not completed")
    logger.info(
        "automation.task.execution_completed",
        extra={
            "task_id": task_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "correlation_id": resolved_correlation_id,
            "request_id": resolved_request_id,
            "runtime_task_id": result.metadata.correlation_id,
            "status": completed["status"],
        },
    )
    return SavedTaskExecution(task=completed, result=result)

async def execute_automation_target(
    *,
    job_type: str,
    target_id: str,
    user: UserData,
    source_id: str,
    occurrence_key: uuid.UUID,
    source_claim: ScheduledSourceClaim,
) -> Dict[str, Any]:
    """Execute or recover the exact terminal receipt without replaying effects."""
    try:
        return await _execute_automation_target(
            job_type=job_type, target_id=target_id, user=user, source_id=source_id,
            occurrence_key=occurrence_key, source_claim=source_claim,
        )
    except TaskExecutionRequestConflict as exc:
        if not exc.execution_id:
            raise
        from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope

        target_type = "Job" if job_type in ("Job", "Sequence") else job_type
        tenant_id, owner_id = str(user.tenant_id), str(user.user_id)
        authorize = owned_execution_authorizer(user, context=None)
        source = scheduled_source_authorizer(
            source_claim, user=user, job_type=job_type,
            target_id=target_id, occurrence_key=occurrence_key,
        )
        async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
            await authorize(session)
            await source(session)
            status = await get_automation_repository().read_scheduled_terminal_status(
                session, tenant_id=tenant_id, created_by=owner_id,
                occurrence_key=occurrence_key, target_type=target_type,
                target_id=target_id, execution_id=exc.execution_id,
            )
            await source(session)
        if status is None:
            raise
        return {
            "target_type": target_type, "target_id": target_id,
            "execution_id": exc.execution_id, "status": status,
            "recovered_terminal": True, "independently_verified": False,
        }


async def _execute_automation_target(
    *,
    job_type: str,
    target_id: str,
    user: UserData,
    source_id: str,
    occurrence_key: uuid.UUID,
    source_claim: ScheduledSourceClaim,
) -> Dict[str, Any]:
    """Execute one durable task or job through its canonical authority."""
    if not isinstance(occurrence_key, uuid.UUID) or occurrence_key.version != 5:
        raise ValueError("A stable scheduled occurrence key is required")
    correlation_id = f"automation:{occurrence_key}"
    scheduled_cron_id: Optional[str] = None
    if source_claim.kind == "cron":
        scheduled_cron_id = source_claim.row_id
    elif source_claim.kind == "queue" and source_id and source_id != source_claim.row_id:
        scheduled_cron_id = source_id
    if job_type == "Task":
        outcome = await _execute_scheduled_saved_task(
            target_id,
            user=user,
            occurrence_key=occurrence_key, source_claim=source_claim,
            scheduled_cron_id=scheduled_cron_id,
            request_id=correlation_id,
            correlation_id=correlation_id,
        )
        return {
            "target_type": "Task",
            "target_id": target_id,
            "runtime_task_id": outcome.result.metadata.correlation_id,
            "status": outcome.task["status"],
            "execution_id": outcome.task.get("executionId"),
        }

    if job_type in {"Job", "Sequence"}:
        from ai_karen_engine.services.job_service import get_job_service

        result = await get_job_service().execute_scheduled_job(
            target_id, user=user, occurrence_key=occurrence_key, source_claim=source_claim,
        )
        return {
            "target_type": "Job",
            "target_id": target_id,
            "status": result["status"],
        }

    raise AutomationExecutionError(f"Unsupported automation target type: {job_type}")


__all__ = [
    "AutomationExecutionError",
    "AutomationPrincipalUnavailable",
    "AutomationTargetNotFound",
    "AutomationTaskBusy",
    "TaskExecutionRequestConflict",
    "AutomationTaskExecutionForbidden",
    "AutomationReviewConflict",
    "AutomationReviewForbidden",
    "review_saved_task",
    "list_saved_task_reviews",
    "list_saved_task_tool_receipts",
    "AutomationTaskClaimLost",
    "ScheduledSourceClaim", "ScheduledSourceClaimLost",
    "bounded_evidence_ref",
    "bounded_source_ref",
    "enqueue_claimed_cron_occurrence",
    "SavedTaskExecution",
    "execute_automation_target",
    "execute_saved_task",
    "resolve_scheduled_principal",
    "scheduled_occurrence_key",
    "legacy_queue_occurrence_key",
]
