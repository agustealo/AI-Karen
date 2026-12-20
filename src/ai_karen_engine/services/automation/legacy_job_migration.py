"""One-time migration of legacy file-backed automation jobs.

Legacy jobs predate tenant and owner identity, so they cannot be imported safely
by whichever user happens to hit the API first. The migration requires an
explicit durable tenant/user binding, preserves job IDs, verifies PostgreSQL
state, and only then removes the obsolete JSON source.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from ai_karen_engine.auth.auth_service import get_auth_service
from ai_karen_engine.persistence.repositories.automation_repository import (
    SqlAutomationRepository,
    get_automation_repository,
)
from ai_karen_engine.services.auth.auth_service import AuthService, UserStatus
from ai_karen_engine.services.auth.fresh_user_lookup import get_fresh_user_by_id

_LEGACY_PATH_ENV = "KAREN_LEGACY_AUTOMATION_JOBS_PATH"
_DEFAULT_LEGACY_PATH = Path("data/automation_jobs.json")
_PLACEHOLDER_AGENT_VALUES = frozenset({
    "",
    "configured agent",
    "default agent",
    "unknown",
    "none",
    "null",
})
_LEGACY_JOB_STATUSES = frozenset({"Pending", "Success", "Failed", "Abandoned"})
_MAX_LEGACY_STEPS = 100
_MAX_LEGACY_RESULTS = 100

AgentResolver = Callable[[str], bool | Awaitable[bool]]


class LegacyAutomationMigrationRequired(RuntimeError):
    """Legacy jobs exist but do not yet have durable tenant/owner identity."""


class LegacyAutomationMigrationError(RuntimeError):
    """Legacy job migration could not be completed safely."""


@dataclass(frozen=True)
class LegacyAutomationMigrationResult:
    source: str
    source_sha256: str
    imported: int
    already_present: int
    removed_source: bool


@dataclass(frozen=True)
class _LegacyJobBundle:
    job: Dict[str, Any]
    task_records: tuple[Dict[str, Any], ...]


def get_legacy_job_path(path: Optional[Path] = None) -> Path:
    if path is not None:
        return path
    return Path(os.getenv(_LEGACY_PATH_ENV, str(_DEFAULT_LEGACY_PATH))).expanduser()


def _read_legacy_jobs(path: Path) -> tuple[Dict[str, Dict[str, Any]], str]:
    if not path.exists():
        return {}, ""
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if not raw.strip():
        return {}, digest
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LegacyAutomationMigrationError(
            f"Legacy automation job store is malformed: {path}"
        ) from exc
    if not isinstance(payload, dict):
        raise LegacyAutomationMigrationError(
            "Legacy automation job store must contain an object keyed by job ID"
        )

    jobs: Dict[str, Dict[str, Any]] = {}
    for raw_job_id, value in payload.items():
        job_id = str(raw_job_id or "").strip()
        if not job_id or not isinstance(value, dict):
            raise LegacyAutomationMigrationError(
                "Legacy automation job store contains an invalid job record"
            )
        jobs[job_id] = dict(value)
    return jobs, digest


def legacy_job_cutover_required(path: Optional[Path] = None) -> bool:
    jobs, _ = _read_legacy_jobs(get_legacy_job_path(path))
    return bool(jobs)


def assert_legacy_job_cutover_complete(path: Optional[Path] = None) -> None:
    source = get_legacy_job_path(path)
    if legacy_job_cutover_required(source):
        raise LegacyAutomationMigrationRequired(
            "Legacy automation jobs require explicit tenant/owner migration before "
            "durable job operations can continue"
        )


def _parse_datetime(
    value: Any, *, job_id: str = "", field: str = "",
) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            if job_id and field:
                raise LegacyAutomationMigrationError(
                    f"Legacy job {job_id} has an invalid {field} timestamp"
                ) from exc
            return None
    if parsed.tzinfo is None:
        # Legacy JSON had no timezone contract. The persisted automation
        # schema is UTC-oriented, so make the policy explicit before write.
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _normalize_agent_mapping(
    agent_mapping: Optional[Mapping[str, str]],
) -> Dict[str, str]:
    if agent_mapping is None:
        return {}
    if not isinstance(agent_mapping, Mapping):
        raise LegacyAutomationMigrationError("Agent mapping must be a JSON object")

    normalized: Dict[str, str] = {}
    for raw_source, raw_target in agent_mapping.items():
        source = str(raw_source or "").strip()
        target = str(raw_target or "").strip()
        if not source or not target or target.casefold() in _PLACEHOLDER_AGENT_VALUES:
            raise LegacyAutomationMigrationError(
                "Agent mappings require non-empty legacy and registered agent IDs"
            )
        normalized[source] = target
        normalized[source.casefold()] = target
    return normalized


def _resolve_legacy_agent(
    raw_agent: Any,
    *,
    job_id: str,
    step_index: int,
    agent_mapping: Mapping[str, str],
) -> str:
    source = str(raw_agent or "").strip()
    target = agent_mapping.get(source) or agent_mapping.get(source.casefold()) or source
    if not source or source.casefold() in _PLACEHOLDER_AGENT_VALUES:
        if not target or target == source:
            raise LegacyAutomationMigrationError(
                f"Legacy job {job_id} step {step_index + 1} has no explicit registered "
                "agent mapping"
            )
    if not target or target.casefold() in _PLACEHOLDER_AGENT_VALUES:
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} step {step_index + 1} has an invalid agent mapping"
        )
    return target


def _legacy_task_id(tenant_id: str, job_id: str, step_index: int) -> str:
    """Return a stable, owner-scoped task ID for idempotent migration retries."""
    identity = f"ai-karen:legacy-job-task:{tenant_id}:{job_id}:{step_index}"
    return f"task_{uuid.uuid5(uuid.NAMESPACE_URL, identity).hex}"


def _assert_legacy_attempt_migratable(job_id: str, raw: Mapping[str, Any]) -> str:
    status = str(raw.get("status") or "Pending").strip()
    if status in {"Running", "Interrupted", "Unreconciled", "InProgress", "In Progress"}:
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} has an active or unreconciled execution attempt"
        )
    if status not in _LEGACY_JOB_STATUSES:
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} has unsupported status {status!r}"
        )

    claim_token = raw.get("claim_token")
    claim_expires_at = raw.get("claim_expires_at")
    abandoned_execution_id = raw.get("abandoned_execution_id")
    if status == "Abandoned":
        token = abandoned_execution_id or claim_token
        if not token:
            raise LegacyAutomationMigrationError(
                f"Legacy abandoned job {job_id} is missing its attempt identity"
            )
        try:
            uuid.UUID(str(token))
        except ValueError as exc:
            raise LegacyAutomationMigrationError(
                f"Legacy abandoned job {job_id} has an invalid attempt identity"
            ) from exc
        if claim_expires_at not in (None, ""):
            raise LegacyAutomationMigrationError(
                f"Legacy job {job_id} retains live lease evidence and requires reconciliation"
            )
    elif any(value not in (None, "") for value in (claim_token, claim_expires_at, abandoned_execution_id)):
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} contains lease evidence without a reconciled terminal state"
        )
    return status


def _normalize_legacy_job(
    job_id: str,
    raw: Dict[str, Any],
    *,
    tenant_id: str,
    agent_mapping: Mapping[str, str],
) -> _LegacyJobBundle:
    name = str(raw.get("name") or "").strip()
    description = str(raw.get("description") or "").strip()
    tasks = raw.get("tasks") or []
    if not job_id or len(job_id) > 128 or not name or not description or not isinstance(tasks, list):
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} is missing a valid name, description, or task list"
        )
    if not tasks or len(tasks) > _MAX_LEGACY_STEPS:
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} must contain between 1 and {_MAX_LEGACY_STEPS} task steps"
        )

    status = _assert_legacy_attempt_migratable(job_id, raw)
    last_results = raw.get("last_results") or []
    if not isinstance(last_results, list) or len(last_results) > _MAX_LEGACY_RESULTS:
        raise LegacyAutomationMigrationError(
            f"Legacy job {job_id} has an invalid or oversized result history"
        )

    task_records: list[Dict[str, Any]] = []
    job_tasks: list[Dict[str, str]] = []
    for step_index, raw_task in enumerate(tasks):
        if not isinstance(raw_task, Mapping):
            raise LegacyAutomationMigrationError(
                f"Legacy job {job_id} step {step_index + 1} is not an object"
            )
        step_name = str(raw_task.get("name") or "").strip()
        instructions = str(raw_task.get("instructions") or "").strip()
        if not step_name or not instructions:
            raise LegacyAutomationMigrationError(
                f"Legacy job {job_id} step {step_index + 1} is missing its name or instructions"
            )
        if len(step_name) > 240 or len(instructions) > 4000:
            raise LegacyAutomationMigrationError(
                f"Legacy job {job_id} step {step_index + 1} exceeds field limits"
            )
        primary_agent = _resolve_legacy_agent(
            raw_task.get("agent", raw_task.get("primaryAgent")),
            job_id=job_id,
            step_index=step_index,
            agent_mapping=agent_mapping,
        )
        task_id = _legacy_task_id(tenant_id, job_id, step_index)
        task_records.append({
            "id": task_id,
            "name": step_name,
            "description": instructions,
            "acceptanceCriteria": "",
            "verificationContract": {},
            "primaryAgent": primary_agent,
            "primaryAgentInstructions": instructions,
            "taskType": "legacy_job_step",
            "subAgents": [],
        })
        # The old inline instructions become the saved definition itself. The
        # Job stores only the reference and never a second task copy.
        job_tasks.append({"task_id": task_id})

    abandoned_execution_id = None
    if status == "Abandoned":
        abandoned_execution_id = str(
            raw.get("abandoned_execution_id") or raw.get("claim_token")
        )

    job = {
        "id": job_id,
        "name": name,
        "description": description,
        "tasks": job_tasks,
        "trigger": str(raw.get("trigger") or "Manual Run"),
        "status": status,
        "last_results": last_results,
        "last_run": _parse_datetime(
            raw.get("last_run"), job_id=job_id, field="last_run",
        ),
        "last_error": raw.get("error") or raw.get("last_error"),
        "created_at": _parse_datetime(
            raw.get("created_at"), job_id=job_id, field="created_at",
        ),
        "updated_at": _parse_datetime(
            raw.get("updated_at"), job_id=job_id, field="updated_at",
        ),
        "abandoned_execution_id": abandoned_execution_id,
    }
    return _LegacyJobBundle(job=job, task_records=tuple(task_records))


async def _default_agent_resolver(agent_id: str) -> bool:
    from ai_karen_engine.agent_medusa.registry import get_medusa_registry

    registry = get_medusa_registry()
    await registry.initialize()
    registration = await registry.get_agent(agent_id)
    return registration is not None and getattr(registration, "lifecycle_state", None) == "active"


async def _agent_is_registered(resolver: AgentResolver, agent_id: str) -> bool:
    result = resolver(agent_id)
    if inspect.isawaitable(result):
        result = await result
    return result is True


async def _verify_migrated_bundle(
    repo: SqlAutomationRepository,
    bundle: _LegacyJobBundle,
    *,
    tenant_id: str,
    user_id: str,
) -> None:
    verified_job = await repo.get_job(bundle.job["id"], tenant_id, created_by=user_id)
    if verified_job is None:
        raise LegacyAutomationMigrationError(
            f"Durable verification failed for legacy job {bundle.job['id']}"
        )
    expected_steps = bundle.job["tasks"]
    if verified_job.get("tasks") != expected_steps:
        raise LegacyAutomationMigrationError(
            f"Durable verification found an unexpected step reference set for legacy job "
            f"{bundle.job['id']}"
        )
    for field in (
        "name", "description", "trigger", "status", "last_results",
        "last_run", "last_error",
    ):
        if verified_job.get(field) != bundle.job.get(field):
            raise LegacyAutomationMigrationError(
                f"Durable verification found an unexpected {field} for legacy job "
                f"{bundle.job['id']}"
            )
    for field in ("created_at", "updated_at"):
        expected_timestamp = bundle.job.get(field)
        if expected_timestamp is not None and verified_job.get(field) != expected_timestamp:
            raise LegacyAutomationMigrationError(
                f"Durable verification found an unexpected {field} for legacy job "
                f"{bundle.job['id']}"
            )
    for task_record in bundle.task_records:
        task = await repo.get_task(task_record["id"], tenant_id, created_by=user_id)
        if task is None or any(
            task.get(field) != task_record.get(field)
            for field in (
                "name", "description", "primaryAgent", "primaryAgentInstructions",
                "taskType", "acceptanceCriteria", "verificationContract", "subAgents",
            )
        ):
            raise LegacyAutomationMigrationError(
                f"Durable verification failed for migrated task {task_record['id']}"
            )


async def migrate_legacy_jobs(
    *,
    tenant_id: str,
    user_id: str,
    source_path: Optional[Path] = None,
    repository: Optional[SqlAutomationRepository] = None,
    auth_service: Optional[AuthService] = None,
    agent_mapping: Optional[Mapping[str, str]] = None,
    agent_resolver: Optional[AgentResolver] = None,
    remove_source: bool = True,
) -> LegacyAutomationMigrationResult:
    """Import legacy jobs as saved Task Definitions under one explicit owner.

    The source is retained until every job and referenced task has been read
    back from PostgreSQL. Legacy active/unreconciled attempts are refused, and
    each job's task-definition inserts plus reference update are committed as a
    single repository transaction.
    """
    try:
        uuid.UUID(str(tenant_id))
        uuid.UUID(str(user_id))
    except ValueError as exc:
        raise LegacyAutomationMigrationError(
            "tenant_id and user_id must be durable UUID identifiers"
        ) from exc

    source = get_legacy_job_path(source_path)
    jobs, digest = _read_legacy_jobs(source)
    if not jobs:
        return LegacyAutomationMigrationResult(
            source=str(source),
            source_sha256=digest,
            imported=0,
            already_present=0,
            removed_source=False,
        )

    normalized_mapping = _normalize_agent_mapping(agent_mapping)
    resolver = agent_resolver or _default_agent_resolver
    bundles = [
        _normalize_legacy_job(
            job_id,
            raw,
            tenant_id=str(tenant_id),
            agent_mapping=normalized_mapping,
        )
        for job_id, raw in jobs.items()
    ]
    for bundle in bundles:
        for task_record in bundle.task_records:
            if not await _agent_is_registered(resolver, task_record["primaryAgent"]):
                raise LegacyAutomationMigrationError(
                    f"Legacy job {bundle.job['id']} references unavailable agent "
                    f"{task_record['primaryAgent']!r}; provide an explicit --agent-map"
                )

    auth = auth_service or await get_auth_service()
    owner = await get_fresh_user_by_id(
        auth,
        user_id=str(user_id),
        tenant_id=str(tenant_id),
    )
    if owner is None or owner.status != UserStatus.ACTIVE:
        raise LegacyAutomationMigrationError(
            "Migration owner must be an active user in the destination tenant"
        )

    repo = repository or get_automation_repository()
    imported = 0
    already_present = 0
    for bundle in bundles:
        migrate_bundle = getattr(repo, "create_legacy_job_bundle", None)
        if not callable(migrate_bundle):
            raise LegacyAutomationMigrationError(
                "Automation repository does not provide atomic legacy job migration"
            )
        try:
            result = await migrate_bundle(
                tenant_id=str(tenant_id),
                created_by=str(user_id),
                task_records=list(bundle.task_records),
                job_record=bundle.job,
            )
        except LegacyAutomationMigrationError:
            raise
        except Exception as exc:
            raise LegacyAutomationMigrationError(
                f"Durable migration failed for legacy job {bundle.job['id']}; "
                "the source was retained"
            ) from exc
        if result.get("already_present") is True:
            already_present += 1
        else:
            imported += 1
        await _verify_migrated_bundle(
            repo,
            bundle,
            tenant_id=str(tenant_id),
            user_id=str(user_id),
        )

    removed_source = False
    if remove_source:
        try:
            current_digest = hashlib.sha256(source.read_bytes()).hexdigest()
        except OSError as exc:
            raise LegacyAutomationMigrationError(
                "Legacy automation source changed or disappeared before removal"
            ) from exc
        if current_digest != digest:
            raise LegacyAutomationMigrationError(
                "Legacy automation source changed during migration; source retained"
            )
        try:
            source.unlink()
        except OSError as exc:
            raise LegacyAutomationMigrationError(
                "Legacy automation source could not be removed after verification"
            ) from exc
        removed_source = True

    return LegacyAutomationMigrationResult(
        source=str(source),
        source_sha256=digest,
        imported=imported,
        already_present=already_present,
        removed_source=removed_source,
    )


__all__ = [
    "LegacyAutomationMigrationError",
    "LegacyAutomationMigrationRequired",
    "LegacyAutomationMigrationResult",
    "assert_legacy_job_cutover_complete",
    "get_legacy_job_path",
    "legacy_job_cutover_required",
    "migrate_legacy_jobs",
]


async def recover_postgres_job_references(
    *, tenant_id: str, user_id: str, job_id: str,
    step_mapping: Mapping[str, Any],
    expected_revision: Optional[str] = None,
    confirm_quiesced_and_backed_up: bool = False,
    repository: Optional[SqlAutomationRepository] = None,
) -> Dict[str, Any]:
    """Offline, explicitly mapped recovery of an existing durable job.

    No inference, task creation, implicit agent selection or schedule mutation.
    """
    import re

    from sqlalchemy.exc import SQLAlchemyError

    from ai_karen_engine.services.automation.definitions import _require_task_creation
    from ai_karen_engine.services.automation.execution import resolve_scheduled_principal
    from ai_karen_engine.services.job_service import JobService, JobExecutionError

    try:
        tenant_id, user_id = str(uuid.UUID(tenant_id)), str(uuid.UUID(user_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise LegacyAutomationMigrationError("Explicit tenant and owner UUIDs are required") from exc
    if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 128:
        raise LegacyAutomationMigrationError("A valid durable job ID is required")
    if not isinstance(step_mapping, Mapping) or not 1 <= len(step_mapping) <= _MAX_LEGACY_STEPS:
        raise LegacyAutomationMigrationError("Explicit inline step mappings are required")
    normalized: Dict[str, Dict[str, Any]] = {}
    for index, decision in step_mapping.items():
        if (
            not isinstance(index, str) or not re.fullmatch(r"(0|[1-9][0-9]?)", index)
            or not isinstance(decision, dict) or set(decision) != {"task_id", "keep_instructions"}
            or not isinstance(decision["task_id"], str)
            or not 1 <= len(decision["task_id"]) <= 128
            or decision["task_id"] != decision["task_id"].strip()
            or type(decision["keep_instructions"]) is not bool
        ):
            raise LegacyAutomationMigrationError(
                "Each zero-based step index requires a task_id and boolean keep_instructions"
            )
        normalized[index] = dict(decision)
    if expected_revision is not None and (
        not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision)
        or confirm_quiesced_and_backed_up is not True
    ):
        raise LegacyAutomationMigrationError(
            "Apply requires the exact plan revision and confirmed quiescence/backup"
        )

    async def authorize(session):
        principal = await resolve_scheduled_principal(
            user_id=user_id, tenant_id=tenant_id, db_session=session,
        )
        if principal.is_verified is not True:
            raise PermissionError("Verified owner required for reference recovery")
        _require_task_creation(principal)

    try:
        return await (repository or get_automation_repository()).recover_legacy_job_references(
            job_id, tenant_id, created_by=user_id, mapping=normalized,
            expected_revision=expected_revision, authorize_recovery=authorize,
            validate_task=JobService._validate_unattended_step,
        )
    except (ValueError, PermissionError, JobExecutionError) as exc:
        raise LegacyAutomationMigrationError(str(exc)) from exc
    except SQLAlchemyError:
        # Driver constraint details can contain whole rows including prompts.
        # Do not expose them through the maintenance CLI, including on an
        # ambiguous commit; inspect the durable state before retrying.
        raise LegacyAutomationMigrationError(
            "Database recovery operation failed; verify persisted state before retrying"
        ) from None
