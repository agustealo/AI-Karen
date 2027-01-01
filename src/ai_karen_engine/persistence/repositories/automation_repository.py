"""Canonical PostgreSQL automation repository.

Owns durable task, job, cron, and scheduler state. HTTP routes and runtime
workers delegate here rather than maintaining process-local or file-backed
registries. Schema creation is migration-owned.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

import hashlib
import json
import re
import uuid
from datetime import datetime, time as clock_time, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Mapping, Optional, Awaitable, Callable

from sqlalchemy import text

from ai_karen_engine.core.runtime.automation_receipt_contract import (
    StandaloneTaskSaveResult,
    validate_standalone_task_save_receipt,
)
from ai_karen_engine.core.runtime.outcome.contracts import UserFeedbackType, UserOutcome
from ai_karen_engine.core.runtime.outcome.store import PostgresOutcomeStore
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.services.automation.cron_outcomes import (
    build_cron_outcome,
    derive_cron_blocker,
    normalize_cron_outcome_for_consumer,
)

_CRON_LEASE_SECONDS = 900


def job_machine_verification_receipt(receipt: Any) -> Dict[str, Any]:
    """Retain only the canonical verifier's bounded, non-goal evidence.

    A schema pass is never independent verification of external work. This
    projection is shared by the job service and the durable step journal.
    """
    if not isinstance(receipt, dict) or receipt.get("independently_verified") is not False:
        raise ValueError("Invalid job machine verification evidence")
    status = receipt.get("status")
    if status == "not_configured":
        if set(receipt) != {"status", "independently_verified"}:
            raise ValueError("Unexpected unconfigured verification evidence")
        return dict(receipt)
    reason = receipt.get("reason")
    contract_hash, output_hash = receipt.get("contract_sha256"), receipt.get("output_sha256")
    if (
        not isinstance(status, str) or status not in {"passed", "failed"}
        or not isinstance(reason, str)
        or receipt.get("contract_version") != "structured-output.v1"
        or receipt.get("scope") != "runtime_structured_content_only"
        or not isinstance(contract_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", contract_hash)
        or (output_hash is not None and (
            not isinstance(output_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", output_hash)
        ))
        or (status == "passed" and (
            reason != "structured_output_conforms_to_schema" or output_hash is None
        ))
        or (status == "failed" and reason not in {
            "runtime_not_healthy", "structured_output_missing", "structured_output_oversized",
            "structured_output_not_json", "schema_mismatch",
        })
    ):
        raise ValueError("Invalid job machine verification evidence")
    projected = {
        "status": status, "reason": reason, "contract_version": "structured-output.v1",
        "contract_sha256": contract_hash, "scope": "runtime_structured_content_only",
        "independently_verified": False,
    }
    if output_hash is not None:
        projected["output_sha256"] = output_hash
    return projected

# The same SQL and parameter normalization are used by the standalone CRUD and
# the atomic chat task+schedule commit. Avoid a second persistence authority.
_TASK_INSERT_SQL = """\nINSERT INTO public.automation_tasks (
                        task_id, tenant_id, created_by, name, description,
                        primary_agent, primary_agent_instructions, task_type, sub_agents,
                        acceptance_criteria, verification_contract
                    ) VALUES (
                        :task_id, CAST(:tenant_id AS uuid), CAST(:created_by AS uuid),
                        :name, :description, :primary_agent,
                        :primary_agent_instructions, :task_type,
                        CAST(:sub_agents AS jsonb), :acceptance_criteria,
                        CAST(:verification_contract AS jsonb)
                    )\n"""
_CRON_INSERT_SQL = """\nINSERT INTO public.automation_cron_jobs (
                        cron_id, tenant_id, created_by, task_name, schedule,
                        timezone_id, local_time,
                        job_type, target_id, enabled, action, next_run_at
                    ) VALUES (
                        :cron_id, CAST(:tenant_id AS uuid), CAST(:created_by AS uuid),
                        :task_name, :schedule, :timezone_id, :local_time,
                        :job_type, :target_id,
                        :enabled, :action, :next_run_at
                    )\n"""


def _task_insert_values(tenant_id: str, created_by: str, record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "task_id": record["id"],
        "tenant_id": tenant_id,
        "created_by": created_by,
        "name": record["name"],
        "description": record["description"],
        "primary_agent": record["primaryAgent"],
        "primary_agent_instructions": record.get("primaryAgentInstructions", ""),
        "task_type": record["taskType"],
        "sub_agents": json.dumps(record.get("subAgents") or []),
        "acceptance_criteria": record.get("acceptanceCriteria") or "",
        "verification_contract": json.dumps(record.get("verificationContract") or {}),
    }


_LEGACY_JOB_INSERT_SQL = """
INSERT INTO public.automation_jobs (
    job_id, tenant_id, created_by, name, description, tasks,
    trigger, status, last_results, last_run_at, last_error,
    created_at, updated_at, claim_token, claim_expires_at,
    abandoned_execution_id
) VALUES (
    :job_id, CAST(:tenant_id AS uuid), CAST(:created_by AS uuid),
    :name, :description, CAST(:tasks AS jsonb), :trigger,
    :status, CAST(:last_results AS jsonb), :last_run_at,
    :last_error, COALESCE(:created_at, now()),
    COALESCE(:updated_at, now()), CAST(:claim_token AS uuid),
    :claim_expires_at, CAST(:abandoned_execution_id AS uuid)
)
"""


def _job_insert_values(tenant_id: str, created_by: str, record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "job_id": record["id"],
        "tenant_id": tenant_id,
        "created_by": created_by,
        "name": record["name"],
        "description": record["description"],
        "tasks": json.dumps(record.get("tasks") or []),
        "trigger": record.get("trigger", "Manual Run"),
        "status": record.get("status") or "Pending",
        "last_results": json.dumps(record.get("last_results") or []),
        "last_run_at": record.get("last_run"),
        "last_error": record.get("last_error"),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "claim_token": record.get("claim_token"),
        "claim_expires_at": record.get("claim_expires_at"),
        "abandoned_execution_id": record.get("abandoned_execution_id"),
    }


def _cron_insert_values(tenant_id: str, created_by: str, record: Dict[str, Any], next_run_at: datetime) -> Dict[str, Any]:
    return {
        "cron_id": record["id"],
        "tenant_id": tenant_id,
        "created_by": created_by,
        "task_name": record["taskName"],
        "schedule": record["schedule"],
        "timezone_id": record.get("timezone_id") or "UTC",
        "local_time": record.get("local_time"),
        "job_type": record["type"],
        "target_id": record["targetId"],
        "enabled": record["enabled"],
        "action": record["action"],
        "next_run_at": next_run_at,
    }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalized_uuid(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Automation attempt identity must be a UUID") from exc


def _task_row(row: Any) -> Dict[str, Any]:
    data = dict(row)
    last_run = data.get("last_run_at")
    return {
        "id": data["task_id"],
        "name": data["name"],
        "description": data["description"],
        "acceptanceCriteria": data.get("acceptance_criteria") or "",
        "verificationContract": dict(data.get("verification_contract") or {}),
        "primaryAgent": data["primary_agent"],
        "primaryAgentInstructions": data["primary_agent_instructions"],
        "taskType": data["task_type"],
        "subAgents": list(data.get("sub_agents") or []),
        "lastRun": last_run.strftime("%Y-%m-%d %H:%M UTC") if last_run else None,
        "status": data["status"],
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
        "lastError": data.get("last_error"),
        "runCount": int(data.get("run_count") or 0),
        "runtimeTaskId": data.get("runtime_task_id"),
        "executionId": (
            str(data["execution_id"])
            if data.get("execution_id") and data.get("status") != "Running"
            else None
        ),
        "resultReceipt": dict(data.get("result_receipt") or {}),
        "reviewedAt": data["reviewed_at"].isoformat() if data.get("reviewed_at") else None,
        "reviewedBy": str(data["reviewed_by"]) if data.get("reviewed_by") else None,
        "reviewNote": data.get("review_note"),
        "created_by": str(data["created_by"]),
        "tenant_id": str(data["tenant_id"]),
    }


class JobRevisionConflictError(RuntimeError):
    """Raised when editing a job with a stale revision or active execution claim."""


def compute_job_revision(data: Mapping[str, Any]) -> str:
    updated_at = data.get("updated_at")
    updated_iso = updated_at.isoformat() if hasattr(updated_at, "isoformat") else str(updated_at or "")
    payload = {
        "updated_at": updated_iso,
        "name": str(data.get("name") or ""),
        "description": str(data.get("description") or ""),
        "tasks": list(data.get("tasks") or []),
        "trigger": str(data.get("trigger") or "Manual Run"),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]


def _job_row(row: Any) -> Dict[str, Any]:
    data = dict(row)
    return {
        "id": data["job_id"],
        "name": data["name"],
        "description": data["description"],
        "tasks": list(data.get("tasks") or []),
        "trigger": data["trigger"],
        "status": data["status"],
        "last_results": list(data.get("last_results") or []),
        "last_run": data.get("last_run_at"),
        "last_error": data.get("last_error"),
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
        "revision": compute_job_revision(data),
        "created_by": str(data["created_by"]),
        "tenant_id": str(data["tenant_id"]),
    }


def _cron_row(row: Any) -> Dict[str, Any]:
    data = dict(row)
    enabled = bool(data["enabled"])
    next_run = data["next_run_at"]
    timezone_id = str(data.get("timezone_id") or "UTC")
    local_datetime = (
        next_run.astimezone(ZoneInfo(timezone_id)).isoformat()
        if next_run and enabled else None
    )
    wall_time = data.get("local_time")
    if isinstance(wall_time, clock_time):
        wall_time = wall_time.strftime("%H:%M:%S")
    last_outcome, sanitized_error = normalize_cron_outcome_for_consumer(
        data.get("last_outcome"),
        data.get("last_error"),
    )
    current_blocker = derive_cron_blocker(last_outcome)
    return {
        "id": data["cron_id"],
        "taskName": data["task_name"],
        "schedule": data["schedule"],
        "timezone_id": timezone_id,
        "local_time": wall_time,
        "timestamp_utc": next_run.astimezone(timezone.utc).isoformat() if next_run and enabled else None,
        "local_datetime": local_datetime,
        "type": data["job_type"],
        "targetId": data["target_id"],
        "enabled": enabled,
        "action": data["action"],
        "nextRun": next_run.isoformat() if enabled and next_run else "Disabled",
        "next_run_at": next_run,
        "last_scheduled_occurrence_at": data.get("last_scheduled_occurrence_at"),
        "last_run_at": data.get("last_run_at"),
        "last_successful_delivery_at": data.get("last_successful_delivery_at"),
        "last_execution_id": str(data["last_execution_id"]) if data.get("last_execution_id") else None,
        "last_error": sanitized_error,
        "last_outcome": last_outcome,
        "current_blocker": current_blocker,
        "claim_token": str(data["claim_token"]) if data.get("claim_token") else None,
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
        "created_by": str(data["created_by"]),
        "tenant_id": str(data["tenant_id"]),
    }


class JobReferenceRecoveryRequired(RuntimeError):
    """Unresolved legacy sequence references must be recovered before a new claim."""


class TaskExecutionRequestConflict(RuntimeError):
    """A consumed request cannot admit another execution."""

    def __init__(self, *, execution_id: Optional[str] = None) -> None:
        super().__init__("Execution request already consumed or conflicts")
        self.execution_id = execution_id


class SqlAutomationRepository:
    """Single durable source of truth for automation definitions and cron claims."""

    @staticmethod
    def _timer_snapshot(row: Any) -> Dict[str, Any]:
        data = dict(row)
        deadline = data["deadline_at"]
        observed_at = data["observed_at"]
        status = str(data["status"])
        if status == "active" and deadline <= observed_at:
            status = "expired"
        return {
            "timer_id": str(data["timer_id"]),
            "duration_seconds": int(data["duration_seconds"]),
            "title": str(data["title"]),
            "status": status,
            "started_at": data["started_at"].isoformat(),
            "deadline_at": deadline.isoformat(),
            "cancelled_at": (
                data["cancelled_at"].isoformat()
                if data["cancelled_at"] is not None else None
            ),
            "observed_at": observed_at.isoformat(),
            "scheduler_source": "postgresql_timer_ledger",
            "durable": True,
            "reminder_scheduled": False,
            "notification_delivered": False,
        }

    async def create_owned_timer(
        self,
        *,
        tenant_id: str,
        owner_id: str,
        duration_seconds: int,
        title: str,
        idempotency_key: uuid.UUID,
        correlation_id: str,
    ) -> Dict[str, Any]:
        """Persist exactly one countdown per scoped idempotency key.

        DB server time owns the deadline. The insert and replay read share
        one transaction; conflicting replay payloads must not mutate it.
        """
        if not 1 <= duration_seconds <= 86400:
            raise ValueError("Timer duration must be between 1 and 86400 seconds")
        if not title.strip() or len(title) > 240:
            raise ValueError("Invalid timer title")
        if not correlation_id.strip() or len(correlation_id) > 128:
            raise ValueError("Invalid correlation ID")
        async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
            row = (await session.execute(text("""
                INSERT INTO public.automation_timers (
                    timer_id, tenant_id, owner_id, idempotency_key,
                    duration_seconds, title, deadline_at, correlation_id
                ) VALUES (
                    :timer_id, CAST(:tenant_id AS uuid), CAST(:owner_id AS uuid),
                    CAST(:idempotency_key AS uuid), :duration_seconds,
                    :title, now() + make_interval(secs => :duration_seconds),
                    :correlation_id
                )
                ON CONFLICT (tenant_id, owner_id, idempotency_key) DO NOTHING
                RETURNING *, now() AS observed_at
            """), {
                "timer_id": str(uuid.uuid4()), "tenant_id": tenant_id,
                "owner_id": owner_id, "idempotency_key": str(idempotency_key),
                "duration_seconds": duration_seconds, "title": title.strip(),
                "correlation_id": correlation_id,
            })).mappings().one_or_none()
            if row is None:
                row = (await session.execute(text("""
                    SELECT *, now() AS observed_at
                    FROM public.automation_timers
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND owner_id = CAST(:owner_id AS uuid)
                      AND idempotency_key = CAST(:idempotency_key AS uuid)
                """), {
                    "tenant_id": tenant_id, "owner_id": owner_id,
                    "idempotency_key": str(idempotency_key),
                })).mappings().one()
                if (
                    int(row["duration_seconds"]) != duration_seconds
                    or str(row["title"]) != title.strip()
                ):
                    raise ValueError("Timer idempotency key conflicts with a different request")
            return self._timer_snapshot(row)

    async def get_owned_timer(
        self, *, tenant_id: str, owner_id: str, timer_id: uuid.UUID,
    ) -> Optional[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
            row = (await session.execute(text("""
                SELECT *, now() AS observed_at
                FROM public.automation_timers
                WHERE timer_id = CAST(:timer_id AS uuid)
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND owner_id = CAST(:owner_id AS uuid)
            """), {
                "timer_id": str(timer_id), "tenant_id": tenant_id,
                "owner_id": owner_id,
            })).mappings().one_or_none()
            return self._timer_snapshot(row) if row is not None else None

    async def list_owned_timers(
        self, *, tenant_id: str, owner_id: str, limit: int = 20,
    ) -> List[Dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("Invalid timer list limit")
        async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
            rows = (await session.execute(text("""
                SELECT *, now() AS observed_at
                FROM public.automation_timers
                WHERE tenant_id = CAST(:tenant_id AS uuid)
                  AND owner_id = CAST(:owner_id AS uuid)
                ORDER BY started_at DESC, timer_id DESC
                LIMIT :limit
            """), {
                "tenant_id": tenant_id, "owner_id": owner_id, "limit": limit,
            })).mappings().all()
            return [self._timer_snapshot(row) for row in rows]

    async def cancel_owned_timer(
        self, *, tenant_id: str, owner_id: str, timer_id: uuid.UUID,
    ) -> Optional[Dict[str, Any]]:
        """Cancel if active; otherwise return the unchanged scoped record."""
        async with async_transaction_scope(tenant_id, user_id=owner_id) as session:
            row = (await session.execute(text("""
                UPDATE public.automation_timers
                SET status = 'cancelled', cancelled_at = now(), updated_at = now()
                WHERE timer_id = CAST(:timer_id AS uuid)
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND owner_id = CAST(:owner_id AS uuid)
                  AND status = 'active'
                  AND deadline_at > now()
                RETURNING *, now() AS observed_at
            """), {
                "timer_id": str(timer_id), "tenant_id": tenant_id,
                "owner_id": owner_id,
            })).mappings().one_or_none()
            if row is None:
                row = (await session.execute(text("""
                    SELECT *, now() AS observed_at
                    FROM public.automation_timers
                    WHERE timer_id = CAST(:timer_id AS uuid)
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND owner_id = CAST(:owner_id AS uuid)
                """), {
                    "timer_id": str(timer_id), "tenant_id": tenant_id,
                    "owner_id": owner_id,
                })).mappings().one_or_none()
            return self._timer_snapshot(row) if row is not None else None

    async def create_task(
        self,
        *,
        tenant_id: str,
        created_by: str,
        record: Dict[str, Any],
    ) -> Dict[str, Any]:
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(_TASK_INSERT_SQL + " RETURNING *"),
                _task_insert_values(tenant_id, created_by, record),
            )
            return _task_row(result.mappings().one())

    async def create_legacy_job_bundle(
        self,
        *,
        tenant_id: str,
        created_by: str,
        task_records: List[Dict[str, Any]],
        job_record: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Atomically materialize legacy steps and point one job at them.

        This is a migration-only repository operation. It deliberately does
        not overwrite an existing task or job. A retry is idempotent only when
        the existing owner-scoped definitions exactly match the deterministic
        migration payload; any collision or partial mismatch rolls back the
        whole bundle and leaves the legacy source available for investigation.
        """
        if not task_records or not job_record.get("tasks"):
            raise ValueError("Legacy job migration requires at least one task reference")

        status = str(job_record.get("status") or "Pending")
        if status not in {"Pending", "Success", "Failed", "Abandoned"}:
            raise ValueError("Legacy job migration received an unsupported status")
        abandoned_execution_id = job_record.get("abandoned_execution_id")
        normalized_abandoned_execution_id = _normalized_uuid(abandoned_execution_id)
        if status == "Abandoned" and not abandoned_execution_id:
            raise ValueError("Abandoned legacy jobs require an attempt identity")
        if status != "Abandoned" and abandoned_execution_id:
            raise ValueError("Only abandoned legacy jobs may retain an attempt identity")

        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            task_rows: Dict[str, Dict[str, Any]] = {}
            for task_record in task_records:
                task_id = str(task_record.get("id") or "").strip()
                if not task_id or task_id in task_rows:
                    raise ValueError("Legacy job migration contains duplicate task identity")
                existing = (await session.execute(text("""
                    SELECT * FROM public.automation_tasks
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                    FOR UPDATE
                """), {
                    "task_id": task_id, "tenant_id": tenant_id,
                })).mappings().one_or_none()
                if existing is not None:
                    if str(existing["created_by"]) != str(created_by):
                        raise ValueError("Legacy task identity is owned by another principal")
                    if any((
                        existing["name"] != task_record["name"],
                        existing["description"] != task_record["description"],
                        existing["primary_agent"] != task_record["primaryAgent"],
                        existing["primary_agent_instructions"] != task_record.get("primaryAgentInstructions", ""),
                        existing["task_type"] != task_record["taskType"],
                        list(existing.get("sub_agents") or []) != list(task_record.get("subAgents") or []),
                        (existing.get("acceptance_criteria") or "")
                        != (task_record.get("acceptanceCriteria") or ""),
                        dict(existing.get("verification_contract") or {}) != dict(task_record.get("verificationContract") or {}),
                    )):
                        raise ValueError("Existing legacy task definition conflicts with migration payload")
                    task_rows[task_id] = _task_row(existing)
                    continue
                inserted = await session.execute(
                    text(_TASK_INSERT_SQL + " RETURNING *"),
                    _task_insert_values(tenant_id, created_by, task_record),
                )
                task_rows[task_id] = _task_row(inserted.mappings().one())

            existing_job = (await session.execute(text("""
                SELECT * FROM public.automation_jobs
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                FOR UPDATE
            """), {
                "job_id": job_record["id"], "tenant_id": tenant_id,
            })).mappings().one_or_none()
            already_present = existing_job is not None
            if existing_job is not None:
                if str(existing_job["created_by"]) != str(created_by):
                    raise ValueError("Legacy job identity is owned by another principal")
                if any((
                    existing_job["name"] != job_record["name"],
                    existing_job["description"] != job_record["description"],
                    list(existing_job.get("tasks") or []) != list(job_record["tasks"]),
                    existing_job["trigger"] != job_record.get("trigger", "Manual Run"),
                    existing_job["status"] != status,
                    list(existing_job.get("last_results") or []) != list(job_record.get("last_results") or []),
                    (existing_job.get("last_error") or None) != (job_record.get("last_error") or None),
                    _normalized_uuid(existing_job.get("abandoned_execution_id"))
                    != normalized_abandoned_execution_id,
                )):
                    raise ValueError("Existing legacy job conflicts with migration payload")
                job_row = _job_row(existing_job)
                job_row_data = existing_job
            else:
                await session.execute(
                    text(_LEGACY_JOB_INSERT_SQL),
                    _job_insert_values(tenant_id, created_by, job_record),
                )
                # The insert is intentionally followed by an owner-scoped read
                # in the same transaction so a driver cannot report success
                # without a durable row matching the requested identity.
                job_row_result = await session.execute(text("""
                    SELECT * FROM public.automation_jobs
                    WHERE job_id = :job_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    FOR UPDATE
                """), {
                    "job_id": job_record["id"],
                    "tenant_id": tenant_id,
                    "created_by": created_by,
                })
                job_row_data = job_row_result.mappings().one()
                job_row = _job_row(job_row_data)

            if _normalized_uuid(job_row_data.get("abandoned_execution_id")) != (
                normalized_abandoned_execution_id
            ):
                raise ValueError("Legacy job attempt identity verification failed")

            if list(job_row.get("tasks") or []) != list(job_record["tasks"]):
                raise ValueError("Legacy job reference verification failed")
            if any(
                task_id not in task_rows
                for task_id in (str(step.get("task_id") or "") for step in job_record["tasks"])
            ):
                raise ValueError("Legacy job contains an unresolved task reference")

            return {
                "job": job_row,
                "task_ids": list(task_rows),
                "already_present": already_present,
            }

    async def get_task(
        self, task_id: str, tenant_id: str, *, created_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    SELECT * FROM public.automation_tasks
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND (
                          CAST(:created_by AS uuid) IS NULL
                          OR created_by = CAST(:created_by AS uuid)
                      )
                    """
                ),
                {"task_id": task_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            row = result.mappings().one_or_none()
            return _task_row(row) if row else None

    async def list_tasks(
        self,
        tenant_id: str,
        *,
        status: Optional[str] = None,
        agent_name: Optional[str] = None,
        created_by: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["tenant_id = CAST(:tenant_id AS uuid)"]
        params: Dict[str, Any] = {"tenant_id": tenant_id}
        if created_by is not None:
            clauses.append("created_by = CAST(:created_by AS uuid)")
            params["created_by"] = created_by
        if status:
            clauses.append("status = :status")
            params["status"] = status
        if agent_name:
            clauses.append("primary_agent = :agent_name")
            params["agent_name"] = agent_name
        query = (
            "SELECT * FROM public.automation_tasks WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC"
        )
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(text(query), params)
            return [_task_row(row) for row in result.mappings().all()]

    async def delete_task(
        self, task_id: str, tenant_id: str, *, created_by: str
    ) -> bool:
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM public.automation_tasks
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    RETURNING task_id
                    """
                ),
                {"task_id": task_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            return result.scalar_one_or_none() is not None

    @staticmethod
    async def _reject_consumed_execution_request(
        session: AsyncSession, *, tenant_id: str, created_by: str,
        idempotency_key: uuid.UUID, target_type: str, target_id: str,
    ) -> None:
        consumed = (await session.execute(text("""
            SELECT target_type, target_id, execution_id
            FROM public.automation_execution_requests
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND idempotency_key = CAST(:idempotency_key AS uuid)
        """), {
            "tenant_id": tenant_id, "created_by": created_by,
            "idempotency_key": str(idempotency_key),
        })).mappings().one_or_none()
        if consumed is not None:
            raise TaskExecutionRequestConflict(
                execution_id=str(consumed["execution_id"])
                if (consumed["target_type"], consumed["target_id"]) == (target_type, target_id)
                else None,
            )

    async def _reconcile_consumed_scheduled_request(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        created_by: str,
        idempotency_key: uuid.UUID,
        target_id: str,
        replacement_execution_id: Optional[str],
    ) -> tuple[str, Optional[str]]:
        """Classify a consumed scheduled-occurrence request.

        Returns (outcome, consumed_execution_id):
        - 'clear': nothing consumed; the caller may consume the key.
        - 'recycled': the previous attempt is neither live nor terminal and the
          request row was moved to the replacement execution.
        - 'recoverable': a terminal claim-less attempt exists; the caller should
          raise a conflict carrying its execution id so the outer recovery path
          can read the durable terminal receipt.
        - 'busy': another attempt still owns the occurrence, or the row moved
          underneath this caller.
        - 'conflict': a foreign target owns the key.
        """
        consumed = (await session.execute(text("""
            SELECT target_type, target_id, execution_id
            FROM public.automation_execution_requests
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND idempotency_key = CAST(:idempotency_key AS uuid)
        """), {
            "tenant_id": tenant_id, "created_by": created_by,
            "idempotency_key": str(idempotency_key),
        })).mappings().one_or_none()
        if consumed is None:
            return "clear", None
        consumed_execution_id = str(consumed["execution_id"])
        if (str(consumed["target_type"]), str(consumed["target_id"])) != ("Task", target_id):
            return "conflict", None

        state = (await session.execute(text("""
            SELECT status,
                   (claim_token IS NOT NULL
                    AND claim_expires_at > clock_timestamp()) AS live
            FROM public.automation_tasks
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND task_id = :task_id
              AND execution_id = CAST(:execution_id AS uuid)
        """), {
            "tenant_id": tenant_id, "created_by": created_by,
            "task_id": target_id, "execution_id": consumed_execution_id,
        })).mappings().one_or_none()
        if state is not None:
            if state["live"]:
                return "busy", consumed_execution_id
            if str(state["status"]) in {"ReviewRequired", "Success", "Rejected", "Failed"}:
                return "recoverable", consumed_execution_id
        if not replacement_execution_id:
            return "busy", consumed_execution_id

        moved = (await session.execute(text("""
            UPDATE public.automation_execution_requests
            SET execution_id = CAST(:replacement AS uuid),
                accepted_at = clock_timestamp()
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND idempotency_key = CAST(:idempotency_key AS uuid)
              AND execution_id = CAST(:execution_id AS uuid)
            RETURNING execution_id
        """), {
            "tenant_id": tenant_id, "created_by": created_by,
            "idempotency_key": str(idempotency_key),
            "execution_id": consumed_execution_id,
            "replacement": replacement_execution_id,
        })).scalar_one_or_none()
        if moved is None:
            return "busy", consumed_execution_id
        return "recycled", consumed_execution_id

    async def read_scheduled_terminal_status(
        self, session: AsyncSession, *, tenant_id: str, created_by: str,
        occurrence_key: uuid.UUID, target_type: str, target_id: str,
        execution_id: str,
    ) -> Optional[str]:
        """Read terminal evidence for the exact consumed occurrence.

        The caller holds fresh account and scheduler source authority in this
        transaction. A consumed request alone is not terminal evidence.
        """
        if not session.in_transaction() or occurrence_key.version != 5:
            raise ValueError("Scoped scheduled occurrence transaction required")
        token = str(uuid.UUID(execution_id))
        params = {
            "tenant_id": tenant_id, "created_by": created_by,
            "occurrence_key": str(occurrence_key), "target_type": target_type,
            "target_id": target_id, "execution_id": token,
            "request_id": f"automation:{occurrence_key}",
            "terminal_id": f"out_job_terminal_{token.replace('-', '')}",
        }
        receipt = (await session.execute(text("""
            SELECT execution_id FROM public.automation_execution_requests
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND idempotency_key = CAST(:occurrence_key AS uuid)
              AND target_type = :target_type AND target_id = :target_id
              AND execution_id = CAST(:execution_id AS uuid)
        """), params)).scalar_one_or_none()
        if receipt is None:
            return None
        if target_type == "Task":
            # Only the matching current task attempt is recoverable.
            return (await session.execute(text("""
                SELECT status FROM public.automation_tasks
                WHERE tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND task_id = :target_id
                  AND execution_id = CAST(:execution_id AS uuid)
                  AND claim_token IS NULL
                  AND status IN ('ReviewRequired', 'Success', 'Rejected', 'Failed')
                  AND result_receipt->>'execution_request_id' = :request_id
            """), params)).scalar_one_or_none()
        if target_type == "Job":
            # The append-only terminal journal survives later attempts.
            # Abandonment and partial step evidence are not terminal proof.
            return (await session.execute(text("""
                SELECT payload->'metadata'->>'status' FROM public.outcome_records
                WHERE tenant_id = CAST(:tenant_id AS uuid)
                  AND user_id = CAST(:created_by AS uuid)
                  AND outcome_id = :terminal_id
                  AND source = 'runtime.execution'
                  AND trajectory_id = 'job:' || :target_id
                  AND payload->>'execution_id' = :execution_id
                  AND payload->'metadata'->>'event_type' = 'automation.job.execution_terminal'
                  AND payload->'metadata'->>'receipt_version' = 'automation-job-terminal.v1'
                  AND payload->'metadata'->>'status' IN ('Success', 'Failed')
                  AND payload->'metadata'->'independently_verified' = 'false'::jsonb
                  AND payload->'metadata'->'external_effects_verified' = 'false'::jsonb
            """), params)).scalar_one_or_none()
        raise ValueError("Unsupported scheduled target type")

    async def _consume_execution_request(
        self, session: AsyncSession, *, tenant_id: str, created_by: str,
        idempotency_key: uuid.UUID, target_type: str, target_id: str,
        execution_id: str,
    ) -> None:
        accepted = await session.execute(text("""
            INSERT INTO public.automation_execution_requests (
                tenant_id, created_by, idempotency_key, target_type, target_id, execution_id
            ) VALUES (
                CAST(:tenant_id AS uuid), CAST(:created_by AS uuid),
                CAST(:idempotency_key AS uuid), :target_type, :target_id,
                CAST(:execution_id AS uuid)
            )
            ON CONFLICT (tenant_id, created_by, idempotency_key)
            DO NOTHING RETURNING execution_id
        """), {
            "tenant_id": tenant_id, "created_by": created_by,
            "idempotency_key": str(idempotency_key), "target_type": target_type,
            "target_id": target_id, "execution_id": execution_id,
        })
        if accepted.scalar_one_or_none() is None:
            # Our own recycled consumption from this transaction is not a
            # conflict; only a foreign or concurrent winner is.
            existing = (await session.execute(text("""
                SELECT execution_id FROM public.automation_execution_requests
                WHERE tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND idempotency_key = CAST(:idempotency_key AS uuid)
            """), {
                "tenant_id": tenant_id, "created_by": created_by,
                "idempotency_key": str(idempotency_key),
            })).scalar_one_or_none()
            if existing is not None and str(existing) == str(execution_id):
                return
            # A racing request may have won after the earlier lookup.
            # Raising rolls back the target claim and its start evidence.
            await self._reject_consumed_execution_request(
                session, tenant_id=tenant_id, created_by=created_by,
                idempotency_key=idempotency_key, target_type=target_type, target_id=target_id,
            )
            raise TaskExecutionRequestConflict()

    async def mark_task_running(
        self,
        task_id: str,
        tenant_id: str,
        *,
        claim_token: str,
        lease_seconds: int,
        created_by: str,
        authorize_claim: Callable[[AsyncSession], Awaitable[None]],
        idempotency_key: Optional[uuid.UUID] = None,
        authorize_source: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Atomically authorize and acquire the task; refuse an existing owner.

        Manual UUIDv4 and scheduled UUIDv5 requests consume their owner-scoped
        key only with an accepted claim and start receipt. A replay never
        acquires a fresh lease.

        Concurrent UPDATEs serialize on the PostgreSQL row. The later caller
        sees the committed Running claim and gets no row. Claim tokens are
        never returned by the public task row projection.
        """
        if lease_seconds <= 0:
            raise ValueError("Task lease_seconds must be positive")
        if not callable(authorize_claim):
            raise PermissionError("saved_task_claim_authorization_required")
        token = str(uuid.UUID(claim_token))
        if idempotency_key is not None and (
            not isinstance(idempotency_key, uuid.UUID) or idempotency_key.version not in (4, 5)
        ):
            raise ValueError("A UUIDv4 or UUIDv5 execution request key is required")
        if idempotency_key is not None and idempotency_key.version == 5 and not callable(authorize_source):
            raise PermissionError("scheduled_source_authorization_required")
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            # Lock fresh account authority before the task row and hold it
            # through the execution-start receipt and transaction commit.
            await authorize_claim(session)
            if authorize_source is not None:
                await authorize_source(session)
            if idempotency_key is not None:
                if authorize_source is not None and idempotency_key.version == 5:
                    outcome, consumed_execution_id = await self._reconcile_consumed_scheduled_request(
                        session, tenant_id=tenant_id, created_by=created_by,
                        idempotency_key=idempotency_key, target_id=task_id,
                        replacement_execution_id=token,
                    )
                    if outcome in {"recoverable", "busy"}:
                        raise TaskExecutionRequestConflict(execution_id=consumed_execution_id)
                    if outcome == "conflict":
                        raise TaskExecutionRequestConflict()
                else:
                    await self._reject_consumed_execution_request(
                        session, tenant_id=tenant_id, created_by=created_by,
                        idempotency_key=idempotency_key, target_type="Task", target_id=task_id,
                    )
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET status = 'Running',
                        claim_token = CAST(:claim_token AS uuid),
                        claim_expires_at = clock_timestamp() + make_interval(secs => :lease_seconds),
                        runtime_task_id = NULL,
                        execution_id = CAST(:claim_token AS uuid),
                        result_receipt = '{}'::jsonb,
                        reviewed_at = NULL,
                        reviewed_by = NULL,
                        review_note = NULL,
                        last_run_at = now(),
                        last_error = NULL,
                        run_count = run_count + 1,
                        updated_at = now()
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                      AND (
                          status NOT IN ('Running', 'ReviewRequired')
                          OR (
                              claim_token IS NOT NULL
                              AND claim_expires_at <= clock_timestamp()
                          )
                      )
                    RETURNING *
                    """
                ),
                {
                    "task_id": task_id,
                    "tenant_id": tenant_id,
                    "claim_token": token,
                    "lease_seconds": lease_seconds,
                    "created_by": created_by,
                },
            )
            row = result.mappings().one_or_none()
            if row is None:
                if idempotency_key is not None:
                    if authorize_source is not None and idempotency_key.version == 5:
                        # We already reconciled this occurrence above; a failed
                        # claim here is a busy task or a concurrent winner, not
                        # a fresh conflict. Never recycle the row again.
                        outcome, consumed_execution_id = await self._reconcile_consumed_scheduled_request(
                            session, tenant_id=tenant_id, created_by=created_by,
                            idempotency_key=idempotency_key, target_id=task_id,
                            replacement_execution_id=None,
                        )
                        if outcome in {"recoverable", "busy", "recycled"}:
                            raise TaskExecutionRequestConflict(execution_id=consumed_execution_id)
                        if outcome == "conflict":
                            raise TaskExecutionRequestConflict()
                    else:
                        await self._reject_consumed_execution_request(
                            session, tenant_id=tenant_id, created_by=created_by,
                            idempotency_key=idempotency_key, target_type="Task", target_id=task_id,
                        )
                return None
            # A target-row lock may have delayed the CAS past the source lease.
            # Revalidate the already locked source before consuming the request.
            if authorize_source is not None:
                await authorize_source(session)
            if idempotency_key is not None:
                await self._consume_execution_request(
                    session, tenant_id=tenant_id, created_by=created_by,
                    idempotency_key=idempotency_key, target_type="Task", target_id=task_id,
                    execution_id=token,
                )

            # The accepted, fenced PostgreSQL claim is the only authority for
            # a task execution START. Record one append-only receipt in the
            # exact same transaction. On any persistence failure, the claim
            # and run_count increment roll back rather than inventing a run.
            claimed_at = row["last_run_at"]
            if not isinstance(claimed_at, datetime) or claimed_at.tzinfo is None:
                raise ValueError("Accepted task claim lacks a UTC-aware start instant")
            await PostgresOutcomeStore.append_in_transaction(
                session,
                {
                    "outcome_id": f"out_task_started_{token.replace('-', '')}",
                    "source": "runtime.execution",
                    "trajectory_id": f"task:{task_id}",
                    "task_id": task_id,
                    "execution_id": token,
                    "tenant_id": tenant_id,
                    "user_id": created_by,
                    "recorded_at": claimed_at,
                    "metadata": {
                        "event_type": "automation.task.execution_started",
                        "receipt_version": "automation-task-attempt.v1",
                        "claim_fenced": True,
                    },
                },
            )
            return _task_row(row)

    async def renew_task_claim(
        self,
        task_id: str,
        tenant_id: str,
        *,
        claim_token: str,
        lease_seconds: int,
    ) -> bool:
        """Renew only a still-live ownership token within its tenant."""
        if lease_seconds <= 0:
            raise ValueError("Task lease_seconds must be positive")
        token = str(uuid.UUID(claim_token))
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET claim_expires_at = clock_timestamp() + make_interval(secs => :lease_seconds),
                        updated_at = now()
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND status = 'Running'
                      AND claim_token = CAST(:claim_token AS uuid)
                      AND claim_expires_at > clock_timestamp()
                    RETURNING task_id
                    """
                ),
                {
                    "task_id": task_id,
                    "tenant_id": tenant_id,
                    "claim_token": token,
                    "lease_seconds": lease_seconds,
                },
            )
            return result.scalar_one_or_none() is not None

    async def complete_task(
        self,
        task_id: str,
        tenant_id: str,
        *,
        claim_token: str,
        status: str,
        last_error: Optional[str],
        runtime_task_id: Optional[str] = None,
        result_receipt: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Record runtime execution; only a reviewer may mark goal Success."""
        if status not in {"ReviewRequired", "Failed"}:
            raise ValueError("Execution outcome must be ReviewRequired or Failed")
        token = str(uuid.UUID(claim_token))
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET status = :status,
                        last_error = :last_error,
                        runtime_task_id = :runtime_task_id,
                        result_receipt = CAST(:result_receipt AS jsonb),
                        claim_token = NULL,
                        claim_expires_at = NULL,
                        updated_at = now()
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND status = 'Running'
                      AND claim_token = CAST(:claim_token AS uuid)
                      AND claim_expires_at > clock_timestamp()
                    RETURNING *
                    """
                ),
                {
                    "task_id": task_id,
                    "tenant_id": tenant_id,
                    "claim_token": token,
                    "status": status,
                    "last_error": last_error,
                    "runtime_task_id": runtime_task_id,
                    "result_receipt": json.dumps(result_receipt or {}),
                },
            )
            row = result.mappings().one_or_none()
            return _task_row(row) if row else None

    async def review_task(
        self,
        task_id: str,
        tenant_id: str,
        *,
        user_id: str,
        execution_id: str,
        decision: str,
        note: str,
    ) -> Optional[Dict[str, Any]]:
        """Atomically review only the current, completed attempt by its owner.

        Tenant-scoped compare-and-swap prevents double review and stale tabs
        from approving the wrong execution. Review never re-enters ChatRuntime.
        """
        if decision not in {"approve", "reject"}:
            raise ValueError("Invalid task review decision")
        attempt = str(uuid.UUID(execution_id))
        reviewer = str(uuid.UUID(user_id))
        target = "Success" if decision == "approve" else "Rejected"
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET status = :status,
                        reviewed_at = clock_timestamp(),
                        reviewed_by = CAST(:reviewer AS uuid),
                        review_note = :note,
                        updated_at = clock_timestamp()
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:reviewer AS uuid)
                      AND status = 'ReviewRequired'
                      AND execution_id = CAST(:execution_id AS uuid)
                      AND claim_token IS NULL
                      AND (
                          :decision = 'reject'
                          OR (
                              (
                                  verification_contract = '{}'::jsonb
                                  OR result_receipt #>> '{machine_verification,status}' = 'passed'
                              )
                              AND (result_receipt->>'answer_truncated') = 'false'
                              AND (result_receipt->>'source_refs_truncated') = 'false'
                              AND length(COALESCE(result_receipt->>'answer_text', '')) > 0
                              AND COALESCE((result_receipt->>'artifact_count')::integer, 1) = 0
                              AND COALESCE((result_receipt->>'attachment_count')::integer, 1) = 0
                              AND jsonb_array_length(
                                  CASE WHEN jsonb_typeof(result_receipt->'sources') = 'array'
                                  THEN result_receipt->'sources'
                                  ELSE '[]'::jsonb END
                              ) = COALESCE((result_receipt->>'source_count')::integer, -1)
                          )
                      )
                    RETURNING *
                    """
                ),
                {
                    "task_id": task_id,
                    "tenant_id": tenant_id,
                    "reviewer": reviewer,
                    "execution_id": attempt,
                    "status": target,
                    "decision": decision,
                    "note": note,
                },
            )
            row = result.mappings().one_or_none()
            if row is None:
                return None

            # The event and status change share one PostgreSQL transaction.
            # On missing evidence schema, FK violation or duplicate event ID,
            # an exception rolls back the UPDATE. Never announce fake success.
            data = dict(row)
            receipt_json = json.dumps(
                data.get("result_receipt") or {},
                sort_keys=True, default=str, ensure_ascii=False,
            )
            review_event = {
                **UserOutcome(
                    feedback_type=UserFeedbackType.TASK_COMPLETION_CONFIRMATION,
                ).to_dict(),
                "outcome_id": f"out_task_review_{attempt.replace('-', '')}",
                "source": "user.feedback",
                "trajectory_id": f"task:{task_id}",
                "task_id": task_id,
                "execution_id": attempt,
                "tenant_id": tenant_id,
                "user_id": reviewer,
                "decision": decision,
                "review_status": target,
                "review_note": note,
                "reviewed_at": data["reviewed_at"].isoformat(),
                "recorded_at": data["reviewed_at"],
                "correlation_id": data.get("runtime_task_id"),
                "acceptance_criteria": data.get("acceptance_criteria") or "",
                "result_receipt": data.get("result_receipt") or {},
                "receipt_sha256": hashlib.sha256(
                    receipt_json.encode("utf-8")
                ).hexdigest(),
                "metadata": {
                    "event_type": "automation.task.review",
                    "human_attestation": True,
                    "independently_verified": False,
                },
            }
            await PostgresOutcomeStore.append_in_transaction(
                session, review_event,
            )
            return _task_row(row)

    async def task_summary(
        self,
        tenant_id: str,
        *,
        created_by: str,
        day_start_utc: datetime,
        day_end_utc: datetime,
    ) -> Dict[str, Any]:
        """Count durable accepted execution claims, not cumulative run_count.

        Both bounds are calculated once by the authenticated definition owner
        from an IANA local civil date. Exclusive end handles 23/25-hour DST
        days. Historical claims predating this receipt are not reconstructed.
        """
        if (
            not isinstance(day_start_utc, datetime)
            or not isinstance(day_end_utc, datetime)
            or day_start_utc.tzinfo is None
            or day_end_utc.tzinfo is None
            or day_start_utc >= day_end_utc
        ):
            raise ValueError("Task activity requires increasing aware UTC day bounds")
        start_utc = day_start_utc.astimezone(timezone.utc)
        end_utc = day_end_utc.astimezone(timezone.utc)

        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                        count(*) AS total_definitions,
                        (
                            SELECT count(*)
                            FROM public.outcome_records AS evidence
                            WHERE evidence.tenant_id = CAST(:tenant_id AS uuid)
                              AND evidence.user_id = CAST(:created_by AS uuid)
                              AND evidence.source = 'runtime.execution'
                              AND evidence.recorded_at >= :day_start_utc
                              AND evidence.recorded_at < :day_end_utc
                              AND evidence.payload->'metadata'->>'event_type'
                                  = 'automation.task.execution_started'
                              AND evidence.payload->'metadata'->>'receipt_version'
                                  = 'automation-task-attempt.v1'
                        ) AS tasks_run_today,
                        count(*) FILTER (WHERE status = 'Running') AS active_tasks,
                        count(*) FILTER (WHERE status = 'Failed') AS failed_tasks
                    FROM public.automation_tasks
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    """
                ),
                {
                    "tenant_id": tenant_id,
                    "created_by": created_by,
                    "day_start_utc": start_utc,
                    "day_end_utc": end_utc,
                },
            )
            row = result.mappings().one()
            return {key: int(row[key] or 0) for key in row.keys()}

    async def create_job(
        self,
        *,
        tenant_id: str,
        created_by: str,
        record: Dict[str, Any],
    ) -> Dict[str, Any]:
        status = str(record.get("status") or "Pending")
        if status not in {"Pending", "Running", "Success", "Failed"}:
            status = "Pending"
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(
                    """
                    INSERT INTO public.automation_jobs (
                        job_id, tenant_id, created_by, name, description, tasks,
                        trigger, status, last_results, last_run_at, last_error,
                        created_at, updated_at
                    ) VALUES (
                        :job_id, CAST(:tenant_id AS uuid), CAST(:created_by AS uuid),
                        :name, :description, CAST(:tasks AS jsonb), :trigger,
                        :status, CAST(:last_results AS jsonb), :last_run_at,
                        :last_error, COALESCE(:created_at, now()),
                        COALESCE(:updated_at, now())
                    )
                    RETURNING *
                    """
                ),
                {
                    "job_id": record["id"],
                    "tenant_id": tenant_id,
                    "created_by": created_by,
                    "name": record["name"],
                    "description": record["description"],
                    "tasks": json.dumps(record.get("tasks") or []),
                    "trigger": record.get("trigger", "Manual Run"),
                    "status": status,
                    "last_results": json.dumps(record.get("last_results") or []),
                    "last_run_at": record.get("last_run"),
                    "last_error": record.get("last_error"),
                    "created_at": record.get("created_at"),
                    "updated_at": record.get("updated_at"),
                },
            )
            return _job_row(result.mappings().one())

    async def get_job(
        self, job_id: str, tenant_id: str, *, created_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Return creator-owned job, except deliberate tenant-wide legacy migration reads.

        The governed legacy migration may omit created_by. Interactive services must
        pass their independently authenticated user_id and never trust a client
        supplied creator field.
        """
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT * FROM public.automation_jobs
                    WHERE job_id = :job_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND (CAST(:created_by AS uuid) IS NULL OR created_by = CAST(:created_by AS uuid))
                    """
                ),
                {"job_id": job_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            row = result.mappings().one_or_none()
            return _job_row(row) if row else None

    async def recover_legacy_job_references(
        self, job_id: str, tenant_id: str, *, created_by: str,
        mapping: Dict[str, Dict[str, Any]],
        expected_revision: Optional[str],
        authorize_recovery: Callable[[AsyncSession], Awaitable[None]],
        validate_task: Callable[[Dict[str, Any], int], Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Plan or atomically archive/replace inline steps; never execute a job.

        Called by offline maintenance only. Job and saved definitions are locked
        through the decision and update; the operator must separately quiesce
        API/scheduler/worker admission and drain queued occurrences.
        """
        if not callable(authorize_recovery) or not callable(validate_task):
            raise PermissionError("job_reference_recovery_authorization_required")
        params = {"job_id": job_id, "tenant_id": tenant_id, "created_by": created_by}
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            await authorize_recovery(session)
            row = (await session.execute(text("""
                SELECT * FROM public.automation_jobs
                WHERE job_id = :job_id AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                FOR UPDATE
            """), params)).mappings().one_or_none()
            if row is None:
                raise ValueError("Owned job not found")
            if row["status"] not in {"Pending", "Success", "Failed"} or any(
                row[key] is not None for key in (
                    "claim_token", "claim_expires_at", "abandoned_execution_id",
                )
            ):
                raise ValueError("Job has an active or unreconciled execution attempt")
            source = row["tasks"]
            archive = row["legacy_reference_recovery"]
            if archive is not None:
                if (
                    archive["mapping"] != mapping
                    or archive["replacement_steps"] != source
                    or (expected_revision is not None
                        and archive["plan_revision"] != expected_revision)
                ):
                    raise ValueError("Job already recovered with a different decision")
                return {
                    "job_id": job_id, "status": "already_recovered",
                    "plan_revision": archive["plan_revision"],
                    "steps": len(source),
                }

            active_cron = (await session.execute(text("""
                SELECT cron_id FROM public.automation_cron_jobs
                WHERE tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND target_id = :job_id AND job_type IN ('Job', 'Sequence')
                  AND (enabled OR claim_token IS NOT NULL)
                LIMIT 1
            """), params)).scalar_one_or_none()
            if active_cron is not None:
                raise ValueError("Disable and drain associated schedules before recovery")

            if not isinstance(source, list) or not 1 <= len(source) <= 100:
                raise ValueError("Invalid legacy step collection")
            replacement = []
            inline_indices = set()
            for index, step in enumerate(source):
                if not isinstance(step, dict):
                    raise ValueError(f"Invalid original step {index}")
                task_id = step.get("task_id")
                if task_id is not None and not isinstance(task_id, str):
                    raise ValueError(f"Malformed saved task reference at step {index}")
                if task_id and task_id.strip():
                    if task_id != task_id.strip() or len(task_id) > 128:
                        raise ValueError(f"Malformed saved task reference at step {index}")
                    override = step.get("instructions", "")
                    if override is not None and (
                        not isinstance(override, str) or len(override) > 4000
                    ):
                        raise ValueError(f"Malformed saved task override at step {index}")
                    replacement.append(dict(step))
                    continue
                key = str(index)
                inline_indices.add(key)
                decision = mapping.get(key)
                if decision is None:
                    raise ValueError(f"Missing explicit mapping for inline step {index}")
                override = ""
                if decision["keep_instructions"]:
                    original = step.get("instructions")
                    if not isinstance(original, str) or not original.strip() or len(original) > 4000:
                        raise ValueError(f"Invalid original instructions at step {index}")
                    override = original.strip()
                replacement.append({"task_id": decision["task_id"], "instructions": override})
            if not inline_indices or inline_indices != set(mapping):
                raise ValueError("Mapping must cover exactly the inline step indices")

            # Lock every referenced definition in a stable order. Bind the
            # exact persisted definition contents (not just display names).
            targets = (await session.execute(text("""
                SELECT t.*, to_jsonb(t) AS revision_record
                FROM public.automation_tasks t
                WHERE t.tenant_id = CAST(:tenant_id AS uuid)
                  AND t.created_by = CAST(:created_by AS uuid)
                  AND t.task_id = ANY(CAST(:task_ids AS text[]))
                ORDER BY t.task_id FOR SHARE OF t
            """), {
                **params, "task_ids": sorted({step["task_id"] for step in replacement}),
            })).mappings().all()
            by_id = {target["task_id"]: target for target in targets}
            for index, step in enumerate(replacement):
                target = by_id.get(step["task_id"])
                if target is None:
                    raise ValueError(f"Saved task unavailable at step {index}")
                validate_task(_task_row(target), index)
            revision_data = {
                **params, "status": row["status"],
                "source_updated_at": row["updated_at"].isoformat(),
                "source_steps": source, "replacement_steps": replacement,
                "mapping": mapping,
                "targets": [target["revision_record"] for target in targets],
            }
            revision = hashlib.sha256(json.dumps(
                revision_data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            ).encode("utf-8")).hexdigest()
            result = {
                "job_id": job_id, "status": "planned", "plan_revision": revision,
                "steps": len(replacement),
                "references": [
                    {"index": index, "task_id": step["task_id"],
                     "has_instruction_override": bool(step.get("instructions"))}
                    for index, step in enumerate(replacement)
                ],
            }
            if expected_revision is None:
                return result
            if expected_revision != revision:
                raise ValueError("Recovery plan changed; inspect and generate a fresh plan")
            archive = {
                "version": 1, "plan_revision": revision, "mapping": mapping,
                "source_updated_at": row["updated_at"].isoformat(),
                "source_steps": source, "replacement_steps": replacement,
                "recovered_at": datetime.now(timezone.utc).isoformat(),
            }
            changed = (await session.execute(text("""
                UPDATE public.automation_jobs
                SET tasks = CAST(:replacement AS jsonb),
                    legacy_reference_recovery = CAST(:archive AS jsonb),
                    updated_at = clock_timestamp()
                WHERE job_id = :job_id AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND legacy_reference_recovery IS NULL
                  AND status IN ('Pending', 'Success', 'Failed')
                  AND claim_token IS NULL AND claim_expires_at IS NULL
                  AND abandoned_execution_id IS NULL
                  AND tasks = CAST(:source AS jsonb) AND updated_at = :source_updated_at
                RETURNING *
            """), {
                **params, "replacement": json.dumps(replacement),
                "archive": json.dumps(archive), "source": json.dumps(source),
                "source_updated_at": row["updated_at"],
            })).mappings().one_or_none()
            if (
                changed is None or changed["tasks"] != replacement
                or changed["legacy_reference_recovery"] != archive
                or any(changed[key] != row[key] for key in row
                       if key not in {"tasks", "legacy_reference_recovery", "updated_at"})
            ):
                raise ValueError("Atomic recovery verification failed")
            return {**result, "status": "recovered"}

    async def list_jobs(self, tenant_id: str, *, created_by: str) -> List[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT * FROM public.automation_jobs
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    ORDER BY created_at DESC
                    """
                ),
                {"tenant_id": tenant_id, "created_by": created_by},
            )
            return [_job_row(row) for row in result.mappings().all()]

    async def update_job(
        self,
        job_id: str,
        tenant_id: str,
        *,
        created_by: str,
        expected_revision: str,
        updates: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT * FROM public.automation_jobs
                        WHERE job_id = :job_id
                          AND tenant_id = CAST(:tenant_id AS uuid)
                          AND created_by = CAST(:created_by AS uuid)
                        FOR UPDATE
                        """
                    ),
                    {"job_id": job_id, "tenant_id": tenant_id, "created_by": created_by},
                )
            ).mappings().one_or_none()
            if row is None:
                return None
            if row["status"] == "Running" or any(
                row[key] is not None
                for key in ("claim_token", "claim_expires_at", "abandoned_execution_id")
            ):
                raise JobRevisionConflictError(
                    "Cannot edit a job while an execution attempt is active or unreconciled"
                )
            current_revision = compute_job_revision(row)
            if current_revision != expected_revision:
                raise JobRevisionConflictError(
                    "Job was modified elsewhere; reload before saving"
                )
            updated = (
                await session.execute(
                    text(
                        """
                        UPDATE public.automation_jobs
                        SET name = :name,
                            description = :description,
                            tasks = CAST(:tasks AS jsonb),
                            trigger = :trigger,
                            updated_at = now()
                        WHERE job_id = :job_id
                          AND tenant_id = CAST(:tenant_id AS uuid)
                          AND created_by = CAST(:created_by AS uuid)
                        RETURNING *
                        """
                    ),
                    {
                        "job_id": job_id,
                        "tenant_id": tenant_id,
                        "created_by": created_by,
                        "name": updates["name"],
                        "description": updates["description"],
                        "tasks": json.dumps(updates.get("tasks") or []),
                        "trigger": updates.get("trigger", row["trigger"]),
                    },
                )
            ).mappings().one()
            return _job_row(updated)

    async def delete_job(self, job_id: str, tenant_id: str, *, created_by: str) -> bool:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM public.automation_jobs
                    WHERE job_id = :job_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                      AND status NOT IN ('Running', 'Abandoned')
                    RETURNING job_id
                    """
                ),
                {"job_id": job_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            return result.scalar_one_or_none() is not None

    async def mark_job_running(
        self, job_id: str, tenant_id: str, *, created_by: str,
        claim_token: str, lease_seconds: int,
        authorize_claim: Callable[[AsyncSession], Awaitable[None]],
        idempotency_key: uuid.UUID,
        expected_revision: Optional[str] = None,
        authorize_source: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Acquire an exclusive, freshly authorized job claim and consume its request.

        Expired and legacy Running rows require explicit reconciliation: a
        partially executed chain must not restart from step zero silently.
        """
        if lease_seconds <= 0:
            raise ValueError("Job lease_seconds must be positive")
        if not callable(authorize_claim):
            raise PermissionError("job_claim_authorization_required")
        if not isinstance(idempotency_key, uuid.UUID) or idempotency_key.version not in (4, 5):
            raise ValueError("A UUIDv4 or UUIDv5 execution request key is required")
        if idempotency_key.version == 5 and not callable(authorize_source):
            raise PermissionError("scheduled_source_authorization_required")
        token = str(uuid.UUID(claim_token))
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            await authorize_claim(session)
            if authorize_source is not None:
                await authorize_source(session)
            await self._reject_consumed_execution_request(
                session, tenant_id=tenant_id, created_by=created_by,
                idempotency_key=idempotency_key, target_type="Job", target_id=job_id,
            )
            # Before resetting historical results or consuming an execution
            # request, lock and inspect the actual eligible definition. Both
            # scheduled and manual execution use this single admission fence.
            candidate = (await session.execute(text("""
                SELECT tasks, name, description, trigger, updated_at FROM public.automation_jobs
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status IN ('Pending', 'Success', 'Failed')
                FOR UPDATE
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
            })).mappings().one_or_none()
            if candidate is None:
                await self._reject_consumed_execution_request(
                    session, tenant_id=tenant_id, created_by=created_by,
                    idempotency_key=idempotency_key, target_type="Job", target_id=job_id,
                )
                return None
            if expected_revision is not None and compute_job_revision(candidate) != expected_revision:
                raise JobRevisionConflictError("Workflow changed. Reload before running.")
            steps = candidate["tasks"]
            if not isinstance(steps, list) or not steps or any(
                not isinstance(step, dict)
                or (
                    step.get("step_kind") == "capability"
                    and (
                        not isinstance(step.get("capability_id"), str)
                        or not step["capability_id"].strip()
                        or step["capability_id"] != step["capability_id"].strip()
                        or len(step["capability_id"]) > 128
                        or not isinstance(step.get("config"), dict)
                    )
                )
                or (
                    step.get("step_kind") != "capability"
                    and (
                        not isinstance(step.get("task_id"), str)
                        or not step["task_id"].strip()
                        or step["task_id"] != step["task_id"].strip()
                        or len(step["task_id"]) > 128
                    )
                )
                for step in steps
            ):
                raise JobReferenceRecoveryRequired(
                    "Sequence has unresolved saved task references; recover its definition before running"
                )
            result = await session.execute(text("""
                UPDATE public.automation_jobs
                SET status = 'Running',
                    claim_token = CAST(:claim_token AS uuid),
                    claim_expires_at = clock_timestamp() + make_interval(secs => :lease_seconds),
                    last_run_at = now(), last_error = NULL,
                    last_results = '[]'::jsonb, updated_at = now()
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status IN ('Pending', 'Success', 'Failed')
                RETURNING *
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
                "claim_token": token, "lease_seconds": lease_seconds,
            })
            row = result.mappings().one_or_none()
            if row is None:
                await self._reject_consumed_execution_request(
                    session, tenant_id=tenant_id, created_by=created_by,
                    idempotency_key=idempotency_key, target_type="Job", target_id=job_id,
                )
                return None
            if authorize_source is not None:
                await authorize_source(session)
            await self._consume_execution_request(
                session, tenant_id=tenant_id, created_by=created_by,
                idempotency_key=idempotency_key, target_type="Job", target_id=job_id,
                execution_id=token,
            )
            return _job_row(row)

    async def renew_job_claim(
        self, job_id: str, tenant_id: str, *, created_by: str,
        claim_token: str, lease_seconds: int,
        authorize_claim: Callable[[AsyncSession], Awaitable[None]],
    ) -> bool:
        """Revalidate authority and renew only a still-live owned claim."""
        if lease_seconds <= 0:
            raise ValueError("Job lease_seconds must be positive")
        if not callable(authorize_claim):
            raise PermissionError("job_claim_authorization_required")
        token = str(uuid.UUID(claim_token))
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            await authorize_claim(session)
            result = await session.execute(text("""
                UPDATE public.automation_jobs
                SET claim_expires_at = clock_timestamp() + make_interval(secs => :lease_seconds),
                    updated_at = now()
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token = CAST(:claim_token AS uuid)
                  AND claim_expires_at > clock_timestamp()
                RETURNING job_id
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
                "claim_token": token, "lease_seconds": lease_seconds,
            })
            return result.scalar_one_or_none() is not None

    @staticmethod
    def _job_reconciliation_revision(job_id: str, token: Any, updated_at: datetime) -> str:
        """Opaque optimistic concurrency revision, not an authorization token."""
        return hashlib.sha256(json.dumps(
            [job_id, str(token), updated_at.isoformat()], separators=(",", ":"),
        ).encode("utf-8")).hexdigest()

    async def abandon_interrupted_job(
        self, job_id: str, tenant_id: str, *, created_by: str,
        expected_revision: str, authorize_reconciliation: Callable[[AsyncSession], Awaitable[None]],
    ) -> Optional[Dict[str, Any]]:
        """Explicitly abandon a known expired attempt without retrying its effects."""
        if not callable(authorize_reconciliation):
            raise PermissionError("job_reconciliation_authorization_required")
        if not isinstance(expected_revision, str) or len(expected_revision) != 64:
            raise ValueError("Invalid reconciliation revision")
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            await authorize_reconciliation(session)
            params = {"job_id": job_id, "tenant_id": tenant_id, "created_by": created_by}
            row = (await session.execute(text("""
                SELECT claim_token, updated_at, claim_expires_at
                FROM public.automation_jobs
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token IS NOT NULL
                  AND claim_expires_at <= clock_timestamp()
                FOR UPDATE
            """), params)).mappings().one_or_none()
            if row is None:
                return None
            token = str(row["claim_token"])
            if self._job_reconciliation_revision(job_id, token, row["updated_at"]) != expected_revision:
                return None
            changed = (await session.execute(text("""
                UPDATE public.automation_jobs
                SET status = 'Abandoned', abandoned_execution_id = claim_token,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error = 'Owner abandoned interrupted attempt; effects unverified',
                    updated_at = clock_timestamp()
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token = CAST(:token AS uuid)
                  AND claim_expires_at <= clock_timestamp()
                RETURNING *
            """), {**params, "token": token})).mappings().one_or_none()
            if changed is None:
                return None
            await PostgresOutcomeStore.append_in_transaction(session, {
                "outcome_id": f"out_job_abandoned_{token.replace('-', '')}",
                "source": "runtime.execution",
                "trajectory_id": f"job:{job_id}",
                "execution_id": token,
                "tenant_id": tenant_id,
                "user_id": created_by,
                "recorded_at": changed["updated_at"],
                "metadata": {
                    "event_type": "automation.job.interruption_abandoned",
                    "receipt_version": "automation-job-reconciliation.v1",
                    "decision": "abandon",
                    "actor_id": created_by,
                    "prior_claim_expires_at": row["claim_expires_at"].isoformat(),
                    "external_effects_verified": False,
                    "restart_authorized": False,
                    "independently_verified": False,
                },
            })
            return _job_row(changed)

    async def get_job_interruption_evidence(
        self, job_id: str, tenant_id: str, *, created_by: str,
    ) -> Optional[Dict[str, Any]]:
        """Read only the current owned attempt; never infer missing history."""
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            return await self._read_job_step_evidence(
                session, job_id, tenant_id, created_by=created_by,
            )

    async def _read_job_step_evidence(
        self, session: AsyncSession, job_id: str, tenant_id: str, *, created_by: str,
    ) -> Optional[Dict[str, Any]]:
        rows = (await session.execute(text("""
            SELECT j.status, COALESCE(j.claim_token, j.abandoned_execution_id) AS claim_token,
                   j.claim_expires_at, j.updated_at,
                   statement_timestamp() AS observed_at,
                   jsonb_array_length(j.tasks) AS step_count, j.tasks AS job_tasks,
                   e.outcome_id, e.correlation_id, e.payload->'metadata' AS metadata
            FROM public.automation_jobs AS j
            LEFT JOIN public.outcome_records AS e
              ON e.tenant_id = j.tenant_id AND e.user_id = j.created_by
             AND e.trajectory_id = 'job:' || j.job_id
             AND e.source = 'runtime.execution'
             AND e.payload->>'execution_id' = CAST(COALESCE(j.claim_token, j.abandoned_execution_id) AS text)
             AND e.payload->'metadata'->>'receipt_version' = 'automation-job-step.v1'
             AND e.payload->'metadata'->>'event_type' IN (
                 'automation.job.step.dispatch', 'automation.job.step.observed'
             )
            WHERE j.job_id = :job_id
              AND j.tenant_id = CAST(:tenant_id AS uuid)
              AND j.created_by = CAST(:created_by AS uuid)
            ORDER BY e.outcome_id
        """), {
            "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
        })).mappings().all()
        if not rows:
            return None
        first = rows[0]
        status, token = first["status"], first["claim_token"]
        deadline, observed_at = first["claim_expires_at"], first["observed_at"]
        if status == "Abandoned":
            state = "abandoned"
        elif status != "Running":
            state = "not_running"
        elif token is None or deadline is None:
            state = "legacy_unreconciled"
        elif deadline <= observed_at:
            state = "expired_unreconciled"
        else:
            state = "lease_active"
        evidence: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            if row["outcome_id"] is None:
                continue
            metadata = row["metadata"]
            if not isinstance(metadata, dict):
                raise ValueError("Invalid persisted job step evidence")
            index = metadata.get("step_index")
            phase = metadata.get("event_type")
            if type(index) is not int or not 0 <= index < first["step_count"]:
                raise ValueError("Invalid persisted job step index")
            suffix = "dispatch" if phase == "automation.job.step.dispatch" else "observed"
            expected = f"out_job_step_{str(token).replace('-', '')}_{index}_{suffix}"
            if (
                row["outcome_id"] != expected
                or row["correlation_id"] != f"job:{token}:step:{index}"
                or metadata.get("independently_verified") is not False
            ):
                raise ValueError("Invalid persisted job step identity")
            item = evidence.setdefault(index, {})
            if suffix in item:
                raise ValueError("Duplicate persisted job step phase")
            task_definition_id = metadata.get("task_definition_id")
            step_row = first["job_tasks"][index]
            expected_step_ref = (
                step_row.get("capability_id")
                if isinstance(step_row, dict) and step_row.get("step_kind") == "capability"
                else (step_row.get("task_id") if isinstance(step_row, dict) else None)
            )
            expected_alternate_ref = (
                step_row.get("else_task_id")
                if isinstance(step_row, dict)
                and step_row.get("step_kind") != "capability"
                and step_row.get("when") is not None
                else None
            )
            if task_definition_id is not None and (
                not isinstance(task_definition_id, str) or not task_definition_id.strip()
                or task_definition_id not in (expected_step_ref, expected_alternate_ref)
            ):
                raise ValueError("Invalid persisted job task definition identity")
            if suffix == "observed":
                completed, runtime_status = metadata.get("runtime_completed"), metadata.get("runtime_status")
                if (
                    type(completed) is not bool
                    or runtime_status not in ("ok", "degraded", "error", "gate")
                    or (completed and runtime_status != "ok")
                ):
                    raise ValueError("Invalid persisted job step observation")
                raw_verification = metadata.get("machine_verification")
                verification = (
                    job_machine_verification_receipt(raw_verification)
                    if raw_verification is not None else None
                )
                if verification is not None and (task_definition_id is None or (
                    verification["status"] == "passed" and runtime_status != "ok"
                )):
                    raise ValueError("Invalid persisted job machine verification result")
                item[suffix] = {"runtime_completed": completed, "runtime_status": runtime_status,
                                "machine_verification": verification, "task_definition_id": task_definition_id}
            else:
                if (metadata.get("runtime_completed") is not None or metadata.get("runtime_status") is not None
                        or metadata.get("machine_verification") is not None):
                    raise ValueError("Invalid persisted job step dispatch")
                contract_hash = metadata.get("verification_contract_sha256")
                if contract_hash is not None and (
                    not isinstance(contract_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", contract_hash)
                ):
                    raise ValueError("Invalid persisted job verification contract identity")
                item[suffix] = {"verification_contract_sha256": contract_hash, "task_definition_id": task_definition_id}

        steps = []
        for index in range(first["step_count"]):
            item = evidence.get(index, {})
            observation = item.get("observed")
            if observation is not None and not item.get("dispatch"):
                raise ValueError("Observed job step lacks dispatch evidence")
            verification = observation["machine_verification"] if observation else None
            if verification is not None and (
                verification.get("contract_sha256") != item["dispatch"]["verification_contract_sha256"]
                or observation["task_definition_id"] != item["dispatch"]["task_definition_id"]
            ):
                raise ValueError("Persisted job verification contract mismatch")
            if item and index > 0 and not (
                evidence.get(index - 1, {}).get("observed", {}).get("runtime_completed") is True
            ):
                raise ValueError("Persisted job step chain is incomplete")
            previous_verification = evidence.get(index - 1, {}).get("observed", {}).get("machine_verification")
            if item and index > 0 and previous_verification is not None and previous_verification["status"] == "failed":
                raise ValueError("Persisted job step followed failed machine verification")
            step_state = (
                "runtime_completed" if observation and observation["runtime_completed"]
                else "runtime_unsuccessful" if observation
                else "dispatch_without_result" if item.get("dispatch")
                else "no_recorded_dispatch"
            )
            steps.append({
                "step_index": index, "state": step_state,
                "runtime_status": observation["runtime_status"] if observation else None,
                "machine_verification": verification,
                "task_definition_id": item.get("dispatch", {}).get("task_definition_id"),
                # Historical v1 observations without verification remain readable,
                # but cannot establish acceptance for a fresh completion.
                "step_accepted": (observation["runtime_completed"] and verification["status"] != "failed")
                if observation and verification is not None else None,
            })
        return {
            "job_id": job_id, "state": state,
            "observed_at": observed_at, "claim_expires_at": deadline,
            "coverage": (
                "abandoned_attempt" if state == "abandoned" and token is not None
                else "current_claim_only" if token is not None else "unavailable"
            ),
            "reconciliation_revision": (
                self._job_reconciliation_revision(job_id, token, first["updated_at"])
                if state == "expired_unreconciled" else None
            ),
            "steps": steps if token is not None else [],
            "independently_verified": False,
        }

    async def record_job_step(
        self, job_id: str, tenant_id: str, *, created_by: str,
        claim_token: str, step_index: int, phase: str,
        task_definition_id: str,
        runtime_status: Optional[str] = None, runtime_completed: Optional[bool] = None,
        verification_contract_sha256: Optional[str] = None,
        machine_verification: Optional[Dict[str, Any]] = None,
        input_bindings: Optional[List[Dict[str, Any]]] = None,
        authorize_start: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> bool:
        """Append redacted, attempt-scoped step evidence under the live job fence.

        Dispatch is not proof of execution. An absent result remains unknown.
        No prompts, answers, tool payloads or inferred goal success are retained.
        """
        if type(step_index) is not int or step_index < 0:
            raise ValueError("Invalid job step index")
        if not isinstance(task_definition_id, str) or not task_definition_id.strip():
            raise ValueError("Invalid job step task definition reference")
        if phase == "dispatch":
            if (not callable(authorize_start) or runtime_status is not None or runtime_completed is not None
                    or machine_verification is not None or input_bindings is not None
                    or (verification_contract_sha256 is not None and (
                        not isinstance(verification_contract_sha256, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", verification_contract_sha256)
                    ))):
                raise ValueError("Job step dispatch requires fresh authorization only")
        elif phase == "observed":
            if (
                authorize_start is not None or type(runtime_completed) is not bool
                or runtime_status not in ("ok", "degraded", "error", "gate")
                or (runtime_completed and runtime_status != "ok")
                or verification_contract_sha256 is not None
            ):
                raise ValueError("Invalid observed job runtime result")
            machine_verification = job_machine_verification_receipt(machine_verification)
            if machine_verification["status"] == "passed" and runtime_status != "ok":
                raise ValueError("Unhealthy runtime cannot pass machine verification")
        else:
            raise ValueError("Invalid job step evidence phase")
        token = str(uuid.UUID(claim_token))
        prefix = f"out_job_step_{token.replace('-', '')}_{step_index}"
        correlation_id = f"job:{token}:step:{step_index}"
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            # Same lock order as job admission and success publication.
            if authorize_start is not None:
                await authorize_start(session)
            locked = (await session.execute(text("""
                SELECT CASE
                           WHEN tasks->CAST(:step_index AS integer)->>'step_kind' = 'capability'
                           THEN tasks->CAST(:step_index AS integer)->>'capability_id'
                           ELSE tasks->CAST(:step_index AS integer)->>'task_id'
                       END AS task_definition_id,
                       CASE WHEN COALESCE(tasks->CAST(:step_index AS integer)->>'step_kind', 'task') = 'task'
                            AND tasks->CAST(:step_index AS integer)->'when' IS NOT NULL
                            AND tasks->CAST(:step_index AS integer)->'when' != 'null'::jsonb
                            THEN tasks->CAST(:step_index AS integer)->>'else_task_id'
                            ELSE NULL END AS alternate_task_id
                FROM public.automation_jobs
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token = CAST(:claim_token AS uuid)
                  AND claim_expires_at > clock_timestamp()
                  AND :step_index < jsonb_array_length(tasks)
                FOR UPDATE
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
                "claim_token": token, "step_index": step_index,
            })).mappings().one_or_none()
            if locked is None:
                return False
            if task_definition_id not in (locked["task_definition_id"], locked["alternate_task_id"]):
                raise ValueError("Job step task definition reference changed or is missing")

            async def step_evidence(outcome_id: str, required_phase: str, *, completed: bool = False) -> Any:
                return (await session.execute(text("""
                    SELECT payload->'metadata' FROM public.outcome_records
                    WHERE outcome_id = :outcome_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND user_id = CAST(:created_by AS uuid)
                      AND trajectory_id = :trajectory_id
                      AND source = 'runtime.execution'
                      AND payload->>'execution_id' = :execution_id
                      AND payload->'metadata'->>'receipt_version' = 'automation-job-step.v1'
                      AND payload->'metadata'->>'event_type' = :event_type
                      AND (NOT :completed OR (
                          payload->'metadata'->>'runtime_completed' = 'true'
                          AND payload->'metadata'->'machine_verification'->>'status' IN ('passed', 'not_configured')
                      ))
                """), {
                    "outcome_id": outcome_id, "tenant_id": tenant_id,
                    "created_by": created_by, "trajectory_id": f"job:{job_id}",
                    "execution_id": token, "event_type": f"automation.job.step.{required_phase}",
                    "completed": completed,
                })).scalar_one_or_none()

            if phase == "observed":
                dispatch = await step_evidence(f"{prefix}_dispatch", "dispatch")
                if dispatch is None:
                    raise ValueError("Job step has no durable dispatch evidence")
                if machine_verification.get("contract_sha256") != dispatch.get("verification_contract_sha256"):
                    raise ValueError("Job step verification does not match dispatched contract")
                if dispatch.get("task_definition_id") != task_definition_id:
                    raise ValueError("Job step task definition does not match dispatched reference")
            elif step_index > 0:
                previous = f"out_job_step_{token.replace('-', '')}_{step_index - 1}_observed"
                if not await step_evidence(previous, "observed", completed=True):
                    raise ValueError("Previous job step has no accepted runtime and verification evidence")

            await PostgresOutcomeStore.append_in_transaction(session, {
                "outcome_id": f"{prefix}_{phase}",
                "source": "runtime.execution",
                "trajectory_id": f"job:{job_id}",
                "correlation_id": correlation_id,
                "execution_id": token,
                "tenant_id": tenant_id,
                "user_id": created_by,
                "metadata": {
                    "event_type": f"automation.job.step.{phase}",
                    "receipt_version": "automation-job-step.v1",
                    "step_index": step_index,
                    "task_definition_id": task_definition_id,
                    "runtime_status": runtime_status,
                    "runtime_completed": runtime_completed,
                    "verification_contract_sha256": verification_contract_sha256,
                    "machine_verification": machine_verification,
                    "independently_verified": False,
                },
            })
            return True

    async def complete_job(
        self, job_id: str, tenant_id: str, *, created_by: str,
        claim_token: str, status: str,
        results: List[Dict[str, Any]], last_error: Optional[str],
        authorize_success: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Only the live claim may publish the observed job outcome."""
        if status not in {"Success", "Failed"}:
            raise ValueError("Invalid terminal job execution status")
        if status == "Success" and not callable(authorize_success):
            raise PermissionError("job_success_authorization_required")
        token = str(uuid.UUID(claim_token))
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            if status == "Success":
                assert authorize_success is not None
                await authorize_success(session)
            # Lock the job before reading the canonical step journal.
            locked = (await session.execute(text("""
                SELECT job_id FROM public.automation_jobs
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token = CAST(:claim_token AS uuid)
                  AND claim_expires_at > clock_timestamp()
                FOR UPDATE
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
                "claim_token": token,
            })).scalar_one_or_none()
            if locked is None:
                return None
            evidence = await self._read_job_step_evidence(
                session, job_id, tenant_id, created_by=created_by,
            )
            if evidence is None or evidence["state"] != "lease_active":
                return None
            steps = evidence["steps"]
            if any(step["state"] == "dispatch_without_result" for step in steps):
                return None
            observed = [step for step in steps if step["state"] in {
                "runtime_completed", "runtime_unsuccessful",
            }]
            if status == "Success" and (
                not steps or len(observed) != len(steps)
                or any(step["step_accepted"] is not True for step in steps)
            ):
                return None
            # A caller's terminal projection must agree with observed evidence.
            if len(results) != len(observed) or any(
                not isinstance(result, dict)
                or result.get("runtime_task_id") != f"job:{token}:step:{step['step_index']}"
                or result.get("status") != step["runtime_status"]
                or result.get("success") is not (step["state"] == "runtime_completed")
                or result.get("machine_verification") != step["machine_verification"]
                or result.get("accepted") is not step["step_accepted"]
                or (step["task_definition_id"] is not None and result.get("task_definition_id") != step["task_definition_id"])
                for result, step in zip(results, observed)
            ):
                return None
            if status == "Success" and last_error is not None:
                return None
            result = await session.execute(text("""
                UPDATE public.automation_jobs
                SET status = :status, last_results = CAST(:results AS jsonb),
                    last_error = :last_error, updated_at = now(),
                    claim_token = NULL, claim_expires_at = NULL
                WHERE job_id = :job_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND status = 'Running'
                  AND claim_token = CAST(:claim_token AS uuid)
                  AND claim_expires_at > clock_timestamp()
                RETURNING *
            """), {
                "job_id": job_id, "tenant_id": tenant_id, "created_by": created_by,
                "claim_token": token, "status": status,
                "results": json.dumps(results), "last_error": last_error,
            })
            row = result.mappings().one_or_none()
            if row is None:
                return None
            await PostgresOutcomeStore.append_in_transaction(session, {
                "outcome_id": f"out_job_terminal_{token.replace('-', '')}",
                "source": "runtime.execution",
                "trajectory_id": f"job:{job_id}",
                "execution_id": token,
                "tenant_id": tenant_id,
                "user_id": created_by,
                "recorded_at": row["updated_at"],
                "metadata": {
                    "event_type": "automation.job.execution_terminal",
                    "receipt_version": "automation-job-terminal.v1",
                    "status": status,
                    "step_count": len(steps),
                    "observed_step_count": len(observed),
                    "completed_step_count": sum(step["state"] == "runtime_completed" for step in steps),
                    "independently_verified": False,
                    "external_effects_verified": False,
                },
            })
            return _job_row(row)

    async def create_cron(
        self,
        *,
        tenant_id: str,
        created_by: str,
        record: Dict[str, Any],
        next_run_at: datetime,
    ) -> Dict[str, Any]:
        async with async_transaction_scope(tenant_id) as session:
            result = await session.execute(
                text(_CRON_INSERT_SQL + " RETURNING *"),
                _cron_insert_values(tenant_id, created_by, record, next_run_at),
            )
            return _cron_row(result.mappings().one())

    @staticmethod
    async def _insert_or_replay_task(
        session: Any,
        *,
        tenant_id: str,
        created_by: str,
        task_record: Dict[str, Any],
        allow_insert: bool = True,
    ) -> tuple[Dict[str, Any], bool]:
        """Share definition validation; consumed commitments are read-only."""
        raw_task = None
        if allow_insert:
            task_result = await session.execute(
                text(_TASK_INSERT_SQL + " ON CONFLICT DO NOTHING RETURNING *"),
                _task_insert_values(tenant_id, created_by, task_record),
            )
            raw_task = task_result.mappings().one_or_none()
        task_inserted = raw_task is not None
        if raw_task is None:
            raw_task = (
                await session.execute(
                    text("""
                        SELECT * FROM public.automation_tasks
                        WHERE task_id = :task_id
                          AND tenant_id = CAST(:tenant_id AS uuid)
                          AND created_by = CAST(:created_by AS uuid)
                    """),
                    {
                        "task_id": task_record["id"],
                        "tenant_id": tenant_id,
                        "created_by": created_by,
                    },
                )
            ).mappings().one_or_none()
        if raw_task is None:
            if not allow_insert:
                raise ValueError("Consumed task commitment is no longer available")
            raise ValueError("Task commitment ID has conflicting ownership")
        task = _task_row(raw_task)
        for key in (
            "name", "description", "primaryAgent",
            "primaryAgentInstructions", "taskType",
            "acceptanceCriteria", "verificationContract", "subAgents",
        ):
            expected = task_record.get(key)
            if key == "acceptanceCriteria":
                expected = expected or ""
            if key == "verificationContract":
                expected = expected or {}
            if key == "subAgents":
                expected = expected or []
            if task[key] != expected:
                raise ValueError("Task commitment ID conflicts with an existing definition")
        return task, task_inserted

    async def create_chat_task_definition(
        self,
        *,
        tenant_id: str,
        created_by: str,
        task_record: Dict[str, Any],
        authorize_write: Callable[[AsyncSession], Awaitable[None]],
    ) -> StandaloneTaskSaveResult:
        """Persist a standalone definition and its consumed identity atomically."""
        if not callable(authorize_write):
            raise PermissionError("standalone_task_write_guard_required")
        digest = hashlib.sha256(json.dumps(
            task_record, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        params = {
            "task_id": task_record["id"], "tenant_id": tenant_id,
            "created_by": created_by, "definition_digest": digest,
        }
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            await authorize_write(session)
            # The unique receipt serializes concurrent attempts. On conflict,
            # only read the existing owned task; never recreate a deleted row.
            marker = await session.execute(text("""
                INSERT INTO public.automation_standalone_commitment_receipts
                    (task_id, tenant_id, created_by, definition_digest)
                VALUES (:task_id, CAST(:tenant_id AS uuid),
                        CAST(:created_by AS uuid), :definition_digest)
                ON CONFLICT DO NOTHING RETURNING persisted_at
            """), params)
            persisted_at = marker.scalar_one_or_none()
            fresh = persisted_at is not None
            if not fresh:
                existing = await session.execute(text("""
                    SELECT definition_digest, persisted_at
                    FROM public.automation_standalone_commitment_receipts
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                """), {key: params[key] for key in ("task_id", "tenant_id", "created_by")})
                original = existing.mappings().one_or_none()
                if original is None or original["definition_digest"] != digest:
                    raise ValueError("Task commitment ID conflicts with an existing definition")
                persisted_at = original["persisted_at"]
            task, inserted = await self._insert_or_replay_task(
                session, tenant_id=tenant_id, created_by=created_by,
                task_record=task_record, allow_insert=fresh,
            )
            if fresh and not inserted:
                # Never adopt a row without its original atomic commitment.
                raise ValueError("Task commitment ID already exists without a receipt")
            if not isinstance(persisted_at, datetime) or persisted_at.utcoffset() is None:
                raise ValueError("Standalone commitment persistence time is invalid")
            save_receipt = validate_standalone_task_save_receipt({
                "task_id": task["id"],
                "task_name": task["name"],
                "agent": task["primaryAgent"],
                "persisted_at": persisted_at.isoformat(),
                "status": "saved",
                "replayed": not fresh,
            })
            if save_receipt is None:
                # Invalid evidence cannot be published or consume a fresh
                # identity. Roll back both writes inside the transaction.
                raise ValueError("Standalone task save receipt is invalid")
            # Recheck expiry, cancellation, proposal and the original grant
            # after possible insert/conflict waits, before releasing locks.
            await authorize_write(session)
            receipt: StandaloneTaskSaveResult = {
                "task": task, "replayed": not fresh, "save_receipt": save_receipt,
            }
        # The caller observes a receipt only after the transaction exits.
        return receipt

    async def create_chat_scheduled_task(
        self,
        *,
        tenant_id: str,
        created_by: str,
        task_record: Dict[str, Any],
        cron_record: Dict[str, Any],
        next_run_at: datetime,
    ) -> Dict[str, Any]:
        """Commit a task and its IANA-local cron trigger in a single transaction.

        IDs derive from authenticated tenant/user/conversation plus the
        canonical daily commitment (purpose, agent, local time, timezone).
        Transport request/response IDs are not stable across HTTP retries.
        An identical repeated commitment reuses a single schedule; distinct
        commitments receive distinct IDs. Both inserts roll back together.
        """
        if cron_record.get("targetId") != task_record.get("id"):
            raise ValueError("Scheduled target does not match task")
        if cron_record.get("type") != "Task" or cron_record.get("action") != "execute":
            raise ValueError("Unsupported scheduled task target or action")
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            task, task_inserted = await self._insert_or_replay_task(
                session, tenant_id=tenant_id, created_by=created_by,
                task_record=task_record,
            )

            cron_result = await session.execute(
                text(_CRON_INSERT_SQL + " ON CONFLICT DO NOTHING RETURNING *"),
                _cron_insert_values(
                    tenant_id, created_by, cron_record, next_run_at,
                ),
            )
            raw_cron = cron_result.mappings().one_or_none()
            cron_inserted = raw_cron is not None
            if raw_cron is None:
                raw_cron = (
                    await session.execute(
                        text("""
                            SELECT * FROM public.automation_cron_jobs
                            WHERE cron_id = :cron_id
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND created_by = CAST(:created_by AS uuid)
                        """),
                        {
                            "cron_id": cron_record["id"],
                            "tenant_id": tenant_id,
                            "created_by": created_by,
                        },
                    )
                ).mappings().one_or_none()
            if raw_cron is None:
                raise ValueError("Cron ID has conflicting ownership")
            cron = _cron_row(raw_cron)
            for key in ("taskName", "schedule", "timezone_id", "targetId", "type", "action", "enabled"):
                if cron[key] != cron_record[key]:
                    raise ValueError("Cron ID conflicts with an existing definition")
            expected_local_time = cron_record.get("local_time")
            expected_local_string = (
                expected_local_time.strftime("%H:%M:%S")
                if isinstance(expected_local_time, clock_time)
                else expected_local_time
            )
            if cron["local_time"] != expected_local_string:
                raise ValueError("Cron ID conflicts with an existing local wall time")
            return {
                "task": task,
                "cron": cron,
                "replayed": not task_inserted and not cron_inserted,
            }

    async def list_cron(self, tenant_id: str, *, created_by: str) -> List[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT * FROM public.automation_cron_jobs
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    ORDER BY created_at DESC
                    """
                ),
                {"tenant_id": tenant_id, "created_by": created_by},
            )
            return [_cron_row(row) for row in result.mappings().all()]

    async def get_cron(self, cron_id: str, tenant_id: str, *, created_by: str) -> Optional[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT * FROM public.automation_cron_jobs
                    WHERE cron_id = :cron_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    """
                ),
                {"cron_id": cron_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            row = result.mappings().one_or_none()
            return _cron_row(row) if row else None

    async def delete_cron(self, cron_id: str, tenant_id: str, *, created_by: str) -> bool:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM public.automation_cron_jobs
                    WHERE cron_id = :cron_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    RETURNING cron_id
                    """
                ),
                {"cron_id": cron_id, "tenant_id": tenant_id, "created_by": created_by},
            )
            return result.scalar_one_or_none() is not None

    async def toggle_cron(
        self,
        cron_id: str,
        tenant_id: str,
        *,
        created_by: str,
        next_run_at: Optional[datetime],
    ) -> Optional[Dict[str, Any]]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET enabled = NOT enabled,
                        next_run_at = CASE
                            WHEN enabled THEN next_run_at
                            ELSE :next_run_at
                        END,
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                    RETURNING *
                    """
                ),
                {
                    "cron_id": cron_id,
                    "tenant_id": tenant_id, "created_by": created_by,
                    "next_run_at": next_run_at or _utcnow(),
                },
            )
            row = result.mappings().one_or_none()
            return _cron_row(row) if row else None

    async def cron_summary(self, tenant_id: str, *, created_by: str) -> Dict[str, Any]:
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                        count(*) AS total_cron_jobs,
                        count(*) FILTER (WHERE enabled) AS enabled_cron_jobs,
                        min(next_run_at) FILTER (WHERE enabled) AS next_job_time
                    FROM public.automation_cron_jobs
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND created_by = CAST(:created_by AS uuid)
                    """
                ),
                {"tenant_id": tenant_id, "created_by": created_by},
            )
            summary = dict(result.mappings().one())
            next_name = None
            if summary.get("next_job_time"):
                name_result = await session.execute(
                    text(
                        """
                        SELECT task_name
                        FROM public.automation_cron_jobs
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND created_by = CAST(:created_by AS uuid)
                          AND enabled
                        ORDER BY next_run_at ASC
                        LIMIT 1
                        """
                    ),
                    {"tenant_id": tenant_id, "created_by": created_by},
                )
                next_name = name_result.scalar_one_or_none()
            return {
                "total_cron_jobs": int(summary["total_cron_jobs"] or 0),
                "enabled_cron_jobs": int(summary["enabled_cron_jobs"] or 0),
                "next_job": next_name,
                "next_job_time": (
                    summary["next_job_time"].isoformat()
                    if summary.get("next_job_time")
                    else None
                ),
            }

    @staticmethod
    async def lock_cron_dispatch_claim(
        session: AsyncSession, *, cron_id: str, claim_token: str,
        tenant_id: str, created_by: str, action: str = "execute",
    ) -> Optional[Dict[str, Any]]:
        """Lock a currently due source in its authorized dispatch transaction."""
        if action not in ("execute", "enqueue"):
            raise ValueError("Invalid cron dispatch action")
        row = (await session.execute(text("""
            SELECT job_type, target_id, next_run_at
            FROM public.automation_cron_jobs
            WHERE cron_id = :cron_id
              AND tenant_id = CAST(:tenant_id AS uuid)
              AND created_by = CAST(:created_by AS uuid)
              AND enabled AND action = :action
              AND next_run_at <= clock_timestamp()
              AND claim_token = CAST(:claim_token AS uuid)
              AND claim_expires_at > clock_timestamp()
            FOR UPDATE
        """), {
            "cron_id": cron_id, "claim_token": claim_token,
            "tenant_id": tenant_id, "created_by": created_by, "action": action,
        })).mappings().one_or_none()
        return dict(row) if row is not None else None

    async def claim_due_cron_jobs(
        self,
        worker_id: str,
        *,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        claim_token = uuid.uuid4()
        async with async_transaction_scope() as session:
            await session.execute(text("SELECT set_config('app.scheduler_worker', '1', true)"))
            result = await session.execute(
                text(
                    """
                    WITH due AS (
                        SELECT cron_id
                        FROM public.automation_cron_jobs
                        WHERE enabled
                          AND next_run_at <= now()
                          AND (claim_expires_at IS NULL OR claim_expires_at <= now())
                        ORDER BY next_run_at ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT :limit
                    )
                    UPDATE public.automation_cron_jobs AS jobs
                    SET claim_token = :claim_token,
                        claimed_by = :worker_id,
                        claimed_at = now(),
                        claim_expires_at = now() + make_interval(secs => :lease_seconds),
                        updated_at = now()
                    FROM due
                    WHERE jobs.cron_id = due.cron_id
                    RETURNING jobs.*
                    """
                ),
                {
                    "claim_token": claim_token,
                    "worker_id": worker_id,
                    "lease_seconds": _CRON_LEASE_SECONDS,
                    "limit": limit,
                },
            )
            return [_cron_row(row) for row in result.mappings().all()]

    async def renew_cron_claim(self, cron_id: str, claim_token: str) -> bool:
        """Extend a currently-owned cron claim without allowing expired reclaim."""
        async with async_transaction_scope() as session:
            await session.execute(text("SELECT set_config('app.scheduler_worker', '1', true)"))
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET claim_expires_at = now() + make_interval(secs => :lease_seconds),
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND claim_token = CAST(:claim_token AS uuid)
                      AND claim_expires_at > clock_timestamp()
                    RETURNING cron_id
                    """
                ),
                {
                    "cron_id": cron_id,
                    "claim_token": claim_token,
                    "lease_seconds": _CRON_LEASE_SECONDS,
                },
            )
            return result.scalar_one_or_none() is not None

    @staticmethod
    async def record_cron_enqueue_in_transaction(
        session: AsyncSession,
        *,
        cron_id: str,
        claim_token: str,
        tenant_id: str,
        created_by: str,
        correlation_id: str,
        enqueued_outcome: Dict[str, Any],
    ) -> None:
        """Persist enqueued occurrence identity atomically with queue insertion.

        If a worker already recorded a terminal outcome for this same
        occurrence (for example during crash recovery between enqueue and
        recurrence completion), that terminal outcome is preserved.
        """
        await session.execute(
            text(
                """
                UPDATE public.automation_cron_jobs
                SET last_scheduled_occurrence_at = now(),
                    last_outcome = CASE
                        WHEN last_outcome->>'correlation_id' = CAST(:correlation_id AS text)
                          AND last_outcome->>'status' IS DISTINCT FROM 'enqueued'
                        THEN last_outcome
                        ELSE CAST(:enqueued_outcome AS jsonb)
                    END,
                    last_error = CASE
                        WHEN last_outcome->>'correlation_id' = CAST(:correlation_id AS text)
                          AND last_outcome->>'status' IS DISTINCT FROM 'enqueued'
                        THEN last_error
                        ELSE NULL
                    END,
                    updated_at = now()
                WHERE cron_id = :cron_id
                  AND tenant_id = CAST(:tenant_id AS uuid)
                  AND created_by = CAST(:created_by AS uuid)
                  AND claim_token = CAST(:claim_token AS uuid)
                """
            ),
            {
                "cron_id": cron_id,
                "claim_token": claim_token,
                "tenant_id": tenant_id,
                "created_by": created_by,
                "correlation_id": correlation_id,
                "enqueued_outcome": json.dumps(enqueued_outcome),
            },
        )

    async def complete_cron_claim(
        self,
        cron_id: str,
        claim_token: str,
        *,
        next_run_at: datetime,
        last_error: Optional[str] = None,
        executed: bool = True,
        delivered: bool = False,
        execution_id: Optional[str] = None,
        last_outcome: Optional[Dict[str, Any]] = None,
    ) -> bool:
        normalized_execution_id = _normalized_uuid(execution_id) if executed else None
        outcome_json = json.dumps(last_outcome) if last_outcome is not None else None
        preserve_terminal = bool(
            isinstance(last_outcome, Mapping)
            and last_outcome.get("status") == "enqueued"
            and last_outcome.get("correlation_id")
        )
        outcome_correlation_id = (
            str(last_outcome.get("correlation_id")) if preserve_terminal else None
        )
        preserve_reviewed_execution = bool(
            executed
            and normalized_execution_id
            and isinstance(last_outcome, Mapping)
            and last_outcome.get("reason_code") == "deliverable_awaiting_review"
        )
        async with async_transaction_scope() as session:
            await session.execute(text("SELECT set_config('app.scheduler_worker', '1', true)"))
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET next_run_at = :next_run_at,
                        last_scheduled_occurrence_at = now(),
                        last_run_at = CASE WHEN CAST(:executed AS boolean) THEN now() ELSE last_run_at END,
                        last_execution_id = CASE
                            WHEN CAST(:executed AS boolean) THEN COALESCE(CAST(:execution_id AS uuid), last_execution_id)
                            ELSE last_execution_id
                        END,
                        last_successful_delivery_at = CASE
                            WHEN CAST(:delivered AS boolean) THEN now()
                            ELSE last_successful_delivery_at
                        END,
                        last_error = CASE
                            WHEN (
                                CAST(:preserve_terminal AS boolean)
                                AND last_outcome->>'correlation_id' = CAST(:outcome_correlation_id AS text)
                                AND last_outcome->>'status' IS DISTINCT FROM 'enqueued'
                            ) OR (
                                CAST(:preserve_reviewed_execution AS boolean)
                                AND last_execution_id = CAST(:execution_id AS uuid)
                                AND last_outcome->>'reason_code' IN (
                                    'deliverable_reviewed_and_approved',
                                    'deliverable_reviewed_and_rejected'
                                )
                            )
                            THEN last_error
                            ELSE CAST(:last_error AS text)
                        END,
                        last_outcome = CASE
                            WHEN (
                                CAST(:preserve_terminal AS boolean)
                                AND last_outcome->>'correlation_id' = CAST(:outcome_correlation_id AS text)
                                AND last_outcome->>'status' IS DISTINCT FROM 'enqueued'
                            ) OR (
                                CAST(:preserve_reviewed_execution AS boolean)
                                AND last_execution_id = CAST(:execution_id AS uuid)
                                AND last_outcome->>'reason_code' IN (
                                    'deliverable_reviewed_and_approved',
                                    'deliverable_reviewed_and_rejected'
                                )
                            )
                            THEN last_outcome
                            ELSE CAST(:last_outcome AS jsonb)
                        END,
                        claim_token = NULL,
                        claimed_by = NULL,
                        claimed_at = NULL,
                        claim_expires_at = NULL,
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND claim_token = CAST(:claim_token AS uuid)
                      AND claim_expires_at > clock_timestamp()
                    RETURNING cron_id
                    """
                ),
                {
                    "cron_id": cron_id,
                    "claim_token": claim_token,
                    "next_run_at": next_run_at,
                    "executed": bool(executed),
                    "delivered": bool(delivered),
                    "execution_id": normalized_execution_id,
                    "preserve_terminal": preserve_terminal,
                    "outcome_correlation_id": outcome_correlation_id,
                    "preserve_reviewed_execution": preserve_reviewed_execution,
                    "last_error": last_error,
                    "last_outcome": outcome_json,
                },
            )
            return result.scalar_one_or_none() is not None

    async def record_cron_claim_error(
        self,
        cron_id: str,
        claim_token: str,
        *,
        error: str,
        last_outcome: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Record a sanitized reason why a claimed occurrence could not be admitted.

        Informational only: the fenced lease is preserved so the occurrence
        can still be reclaimed after expiry for recovery. `last_run_at`,
        `last_execution_id`, and `last_successful_delivery_at` are left untouched.
        """
        outcome_json = json.dumps(last_outcome) if last_outcome is not None else None
        async with async_transaction_scope() as session:
            await session.execute(text("SELECT set_config('app.scheduler_worker', '1', true)"))
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET last_scheduled_occurrence_at = now(),
                        last_error = CAST(:error AS text),
                        last_outcome = COALESCE(CAST(:last_outcome AS jsonb), last_outcome),
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND claim_token = CAST(:claim_token AS uuid)
                    RETURNING cron_id
                    """
                ),
                {
                    "cron_id": cron_id,
                    "claim_token": claim_token,
                    "error": error,
                    "last_outcome": outcome_json,
                },
            )
            return result.scalar_one_or_none() is not None

    async def reconcile_queued_cron_outcome(
        self,
        cron_id: str,
        tenant_id: str,
        *,
        created_by: str,
        correlation_id: str,
        executed: bool,
        delivered: bool,
        execution_id: Optional[str] = None,
        last_outcome: Optional[Dict[str, Any]] = None,
        last_error: Optional[str] = None,
    ) -> bool:
        """Reconcile a queued occurrence's terminal outcome onto its cron schedule.

        Historical execution/delivery timestamps advance monotonically even when
        a newer occurrence was already enqueued while this worker ran, while
        `last_outcome` and `last_error` are strictly occurrence-bound via
        `correlation_id` so a late worker never clobbers a newer occurrence or
        regresses an already-committed review for the same execution.
        """
        normalized_execution_id = _normalized_uuid(execution_id) if executed else None
        outcome_json = json.dumps(last_outcome) if last_outcome is not None else None
        preserve_reviewed_execution = bool(
            executed
            and normalized_execution_id
            and isinstance(last_outcome, Mapping)
            and last_outcome.get("reason_code") == "deliverable_awaiting_review"
        )
        async with async_transaction_scope() as session:
            await session.execute(text("SELECT set_config('app.scheduler_worker', '1', true)"))
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET last_run_at = CASE
                            WHEN CAST(:executed AS boolean)
                            THEN GREATEST(COALESCE(last_run_at, '-infinity'::timestamptz), now())
                            ELSE last_run_at
                        END,
                        last_execution_id = CASE
                            WHEN CAST(:executed AS boolean)
                            THEN COALESCE(CAST(:execution_id AS uuid), last_execution_id)
                            ELSE last_execution_id
                        END,
                        last_successful_delivery_at = CASE
                            WHEN CAST(:delivered AS boolean)
                            THEN GREATEST(COALESCE(last_successful_delivery_at, '-infinity'::timestamptz), now())
                            ELSE last_successful_delivery_at
                        END,
                        last_outcome = CASE
                            WHEN CAST(:preserve_reviewed_execution AS boolean)
                              AND last_execution_id = CAST(:execution_id AS uuid)
                              AND last_outcome->>'reason_code' IN (
                                  'deliverable_reviewed_and_approved',
                                  'deliverable_reviewed_and_rejected'
                              )
                            THEN last_outcome
                            WHEN last_outcome->>'correlation_id' = CAST(:correlation_id AS text)
                            THEN COALESCE(CAST(:last_outcome AS jsonb), last_outcome)
                            ELSE last_outcome
                        END,
                        last_error = CASE
                            WHEN CAST(:preserve_reviewed_execution AS boolean)
                              AND last_execution_id = CAST(:execution_id AS uuid)
                              AND last_outcome->>'reason_code' IN (
                                  'deliverable_reviewed_and_approved',
                                  'deliverable_reviewed_and_rejected'
                              )
                            THEN last_error
                            WHEN last_outcome->>'correlation_id' = CAST(:correlation_id AS text)
                            THEN CAST(:last_error AS text)
                            ELSE last_error
                        END,
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                      AND (
                          CAST(:executed AS boolean)
                          OR CAST(:delivered AS boolean)
                          OR last_outcome->>'correlation_id' = CAST(:correlation_id AS text)
                      )
                    RETURNING cron_id
                    """
                ),
                {
                    "cron_id": cron_id,
                    "tenant_id": tenant_id,
                    "created_by": created_by,
                    "correlation_id": correlation_id,
                    "executed": bool(executed),
                    "delivered": bool(delivered),
                    "execution_id": normalized_execution_id,
                    "preserve_reviewed_execution": preserve_reviewed_execution,
                    "last_outcome": outcome_json,
                    "last_error": last_error,
                },
            )
            return result.scalar_one_or_none() is not None

    async def sync_cron_after_task_review(
        self,
        task_id: str,
        tenant_id: str,
        *,
        created_by: str,
        cron_id: str,
        execution_id: str,
        decision: str,
    ) -> int:
        """Reflect an owner's committed task review strictly on the originating schedule.

        Provenance is verified either via `last_execution_id` on the schedule row
        or directly against the durable `automation_tasks` row when the review
        commits before `complete_cron_claim` or queued reconciliation finishes.
        """
        if decision not in {"approve", "reject"}:
            raise ValueError("Invalid task review decision")
        normalized_execution_id = _normalized_uuid(execution_id)
        if not normalized_execution_id or not str(cron_id or "").strip():
            return 0
        approved = decision == "approve"
        outcome = build_cron_outcome(
            "deliverable_reviewed_and_approved" if approved else "deliverable_reviewed_and_rejected",
            target_status="Success" if approved else "Rejected",
        )
        outcome_json = json.dumps(outcome)
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.automation_cron_jobs
                    SET last_run_at = COALESCE(last_run_at, now()),
                        last_execution_id = CAST(:execution_id AS uuid),
                        last_successful_delivery_at = CASE
                            WHEN CAST(:approved AS boolean) THEN now()
                            ELSE last_successful_delivery_at
                        END,
                        last_outcome = CASE
                            WHEN last_execution_id IS DISTINCT FROM CAST(:execution_id AS uuid)
                              OR last_outcome IS NULL
                              OR last_outcome->>'status' = 'enqueued'
                              OR last_outcome->>'reason_code' IN ('blocked_awaiting_review', 'deliverable_awaiting_review')
                              OR last_error LIKE 'blocked: awaiting review%'
                              OR last_error LIKE 'blocked_awaiting_review%'
                            THEN CAST(:reviewed_outcome AS jsonb)
                            ELSE last_outcome
                        END,
                        last_error = CASE
                            WHEN last_execution_id IS DISTINCT FROM CAST(:execution_id AS uuid)
                              OR last_outcome IS NULL
                              OR last_outcome->>'status' = 'enqueued'
                              OR last_outcome->>'reason_code' IN ('blocked_awaiting_review', 'deliverable_awaiting_review')
                              OR last_error LIKE 'blocked: awaiting review%'
                              OR last_error LIKE 'blocked_awaiting_review%'
                            THEN NULL
                            ELSE last_error
                        END,
                        updated_at = now()
                    WHERE cron_id = :cron_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                      AND job_type = 'Task'
                      AND target_id = :task_id
                      AND (
                          last_execution_id = CAST(:execution_id AS uuid)
                          OR EXISTS (
                              SELECT 1 FROM public.automation_tasks AS t
                              WHERE t.task_id = :task_id
                                AND t.tenant_id = CAST(:tenant_id AS uuid)
                                AND t.created_by = CAST(:created_by AS uuid)
                                AND t.execution_id = CAST(:execution_id AS uuid)
                                AND t.result_receipt->>'scheduled_cron_id' = :cron_id
                          )
                      )
                    RETURNING cron_id
                    """
                ),
                {
                    "cron_id": cron_id,
                    "tenant_id": tenant_id,
                    "created_by": created_by,
                    "task_id": task_id,
                    "execution_id": normalized_execution_id,
                    "approved": approved,
                    "reviewed_outcome": outcome_json,
                },
            )
            return len(result.fetchall())

    async def find_equivalent_cron(
        self,
        tenant_id: str,
        *,
        created_by: str,
        job_type: str,
        target_id: str,
        action: str,
        schedule: str,
        timezone_id: str,
    ) -> Optional[str]:
        """Return the id of an equivalent ACTIVE schedule, if any."""
        async with async_transaction_scope(tenant_id, user_id=created_by) as session:
            result = await session.execute(
                text(
                    """
                    SELECT cron_id FROM public.automation_cron_jobs
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND created_by = CAST(:created_by AS uuid)
                      AND enabled
                      AND job_type = :job_type
                      AND target_id = :target_id
                      AND action = :action
                      AND schedule = :schedule
                      AND timezone_id = :timezone_id
                    LIMIT 1
                    """
                ),
                {
                    "tenant_id": tenant_id, "created_by": created_by,
                    "job_type": job_type, "target_id": target_id,
                    "action": action, "schedule": schedule,
                    "timezone_id": timezone_id,
                },
            )
            row = result.scalar_one_or_none()
            return str(row) if row else None


_automation_repository: Optional[SqlAutomationRepository] = None


def get_automation_repository() -> SqlAutomationRepository:
    global _automation_repository
    if _automation_repository is None:
        _automation_repository = SqlAutomationRepository()
    return _automation_repository


__all__ = ["SqlAutomationRepository", "get_automation_repository"]
