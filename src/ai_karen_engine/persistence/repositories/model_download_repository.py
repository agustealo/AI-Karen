"""PostgreSQL lifecycle authority for model-download jobs."""

from __future__ import annotations

import copy
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Optional, Sequence

from sqlalchemy import text

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope

# One transaction-scoped advisory lock serializes reclaim/count/claim so every
# worker process observes one installation-wide concurrency ceiling.
_MODEL_DOWNLOAD_CLAIM_LOCK = 0x4B4152454E4D444C
_MODEL_DOWNLOAD_IMPORT_LOCK = 0x4B4152454E4D494D
# Different targets share one installation ledger. Serialize only the final
# governed publication/recovery window, not downloads or staging.
_MODEL_DOWNLOAD_PUBLICATION_LOCK = 0x4B4152454E4D5055

# The owned-job API may disclose a bounded retry category, never the stored
# worker exception: it can contain filesystem paths, credential fragments, or
# model-source URLs. Keep both owned queries on this same SQL projection.
_OWNED_FAILURE_CATEGORY_SQL = """
    CASE
        WHEN status = 'cancelled' THEN 'cancelled'
        WHEN status != 'failed' THEN NULL
        WHEN error ILIKE ANY (ARRAY[
            '%401%', '%403%', '%gated%', '%access denied%',
            '%permission denied%', '%unauthorized%', '%licen%'
        ]) THEN 'source_access'
        WHEN error ILIKE ANY (ARRAY[
            '%network%', '%offline%', '%connection%', '%timed out%',
            '%timeout%', '%dns%', '%ssl%', '%tls%', '%proxy%',
            '%rate limit%', '%429%', '%http 5__%'
        ]) THEN 'network'
        WHEN error ILIKE ANY (ARRAY[
            '%no space%', '%disk full%', '%storage%', '%quota exceeded%'
        ]) THEN 'storage'
        WHEN error ILIKE ANY (ARRAY[
            '%checksum%', '%digest%', '%revision%', '%integrity%',
            '%hash mismatch%', '%corrupt%'
        ]) THEN 'integrity'
        ELSE 'unknown'
    END AS failure_category
"""


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, separators=(",", ":"), default=str)


def _legacy_timestamp(value: Any, *, fallback: datetime) -> datetime:
    """Normalize historical JSON timestamps for the asyncpg timestamptz codec.

    Legacy naive values are UTC, consistent with the former UTC timestamp
    producer. Missing values retain the import-time default; malformed values
    abort the import rather than silently rewrite historical evidence.
    """
    if value is None or value == "":
        return fallback
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Invalid legacy model download timestamp") from None
    else:
        raise ValueError("Invalid legacy model download timestamp")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _mapping(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    return dict(row)


async def _lock_publication_registry(session: Any) -> None:
    """Serialize governed mutations of the shared installation registry."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": _MODEL_DOWNLOAD_PUBLICATION_LOCK},
    )


async def _lock_install_target(session: Any, install_path: Optional[str]) -> None:
    """Serialize durable mutations for one canonical installation target."""
    if not install_path:
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:install_path, 0))"),
        {"install_path": install_path},
    )


async def _has_removal_intent(
    session: Any, *, model_id: str, install_path: Optional[str],
) -> bool:
    """All prepared receipts survive transaction release and process restart."""
    result = await session.execute(
        text("""
            SELECT 1 FROM public.model_removal_operations
            WHERE model_id = :model_id OR install_path = :install_path
               OR starts_with(install_path, CAST(:install_path AS text) || '/')
               OR starts_with(CAST(:install_path AS text), install_path || '/')
            LIMIT 1
        """),
        {"model_id": model_id, "install_path": install_path},
    )
    return result.first() is not None


async def _has_installation_reference(
    session: Any, *, model_id: str, install_path: Optional[str],
) -> bool:
    result = await session.execute(
        text("""
            SELECT 1 FROM public.model_installation_references
            WHERE model_id = :model_id OR install_path = :install_path
               OR starts_with(install_path, CAST(:install_path AS text) || '/')
               OR starts_with(CAST(:install_path AS text), install_path || '/')
            LIMIT 1
        """),
        {"model_id": model_id, "install_path": install_path},
    )
    return result.first() is not None


async def _has_outstanding_download(
    session: Any, *, model_id: str, install_path: str,
) -> bool:
    result = await session.execute(
        text("""
            SELECT 1 FROM public.model_download_jobs
            WHERE status IN (
                'queued', 'running', 'promoting', 'paused', 'pause_requested'
            )
            AND (
                model_id = :model_id OR install_path = :install_path
                OR starts_with(install_path, :install_path || '/')
                OR starts_with(:install_path, install_path || '/')
            )
            LIMIT 1
        """),
        {"model_id": model_id, "install_path": install_path},
    )
    return result.first() is not None


async def _global_capacity_available(session: Any) -> bool:
    limit_result = await session.execute(
        text(
            """
            SELECT max_concurrent_downloads
            FROM public.model_download_runtime_settings
            WHERE singleton = true
            FOR UPDATE
            """
        )
    )
    global_concurrency = limit_result.scalar_one_or_none()
    if global_concurrency is None:
        raise RuntimeError("model download runtime settings are not initialized")

    active_result = await session.execute(
        text(
            """
            SELECT count(*)
            FROM public.model_download_jobs
            WHERE status IN ('running', 'promoting', 'pause_requested')
              AND lease_token IS NOT NULL
              AND lease_expires_at > clock_timestamp()
            """
        )
    )
    return int(active_result.scalar_one()) < int(global_concurrency)


async def _fail_or_retry_in_session(
    session: Any,
    *,
    job_id: str,
    lease_token: str,
    error: str,
    retry_base_seconds: int,
) -> Optional[dict[str, Any]]:
    result = await session.execute(
        text(
            """
            UPDATE public.model_download_jobs
            SET status = CASE
                    WHEN cancel_requested THEN 'cancelled'
                    WHEN pause_requested THEN 'paused'
                    WHEN attempt_count >= max_attempts THEN 'failed'
                    ELSE 'queued'
                END,
                message = CASE
                    WHEN cancel_requested THEN 'Cancelled after active download stopped'
                    WHEN pause_requested THEN 'Paused after active download stopped'
                    WHEN attempt_count >= max_attempts
                        THEN 'Download failed after maximum retry attempts'
                    ELSE 'Download failed; queued for retry'
                END,
                error = CASE
                    WHEN cancel_requested OR pause_requested THEN error
                    ELSE :error
                END,
                available_at = CASE
                    WHEN cancel_requested OR pause_requested OR attempt_count >= max_attempts
                        THEN available_at
                    ELSE now() + (:retry_base_seconds * GREATEST(attempt_count, 1)) * interval '1 second'
                END,
                dead_lettered_at = CASE
                    WHEN cancel_requested OR pause_requested THEN NULL
                    WHEN attempt_count >= max_attempts THEN now()
                    ELSE NULL
                END,
                completed_at = CASE
                    WHEN cancel_requested THEN now()
                    WHEN pause_requested THEN NULL
                    WHEN attempt_count >= max_attempts THEN now()
                    ELSE NULL
                END,
                publication_source_lease_token = NULL,
                lease_owner = NULL,
                lease_token = NULL,
                lease_expires_at = NULL,
                heartbeat_at = NULL
            WHERE job_id = :job_id
              AND status IN ('running', 'promoting', 'pause_requested')
              AND lease_token = CAST(:lease_token AS uuid)
            RETURNING *
            """
        ),
        {
            "job_id": job_id,
            "lease_token": lease_token,
            "error": error,
            "retry_base_seconds": retry_base_seconds,
        },
    )
    return _mapping(result.mappings().first())


class _ModelRemovalRecovery:
    """Transaction-bound recovery owner; no release or purge transition."""

    def __init__(self, session: Any, operation: Mapping[str, Any]) -> None:
        self._session = session
        self._operation = copy.deepcopy(dict(operation))
        self._active = True

    @property
    def operation(self) -> dict[str, Any]:
        return copy.deepcopy(self._operation)

    def close(self) -> None:
        self._active = False

    async def advance(self, state: str) -> dict[str, Any]:
        expected = {
            "prepared": "quarantined",
            "quarantined": "restore_requested",
            "restore_requested": "restored",
        }
        if not self._active or expected.get(self._operation["state"]) != state:
            raise ValueError("Invalid removal recovery transition")
        result = await self._session.execute(
            text("""
                UPDATE public.model_removal_operations SET state = :state
                WHERE operation_id = :operation_id AND state = :previous
                RETURNING *
            """),
            {"state": state, "operation_id": self._operation["operation_id"],
             "previous": self._operation["state"]},
        )
        row = result.mappings().first()
        if row is None:
            raise RuntimeError("Removal recovery authority changed")
        self._operation = dict(row)
        self._active = False
        return copy.deepcopy(self._operation)


class _ModelDownloadPublication:
    """Finalize one promotion while its durable row and target locks stay held."""

    def __init__(
        self,
        *,
        session: Any,
        job_id: str,
        lease_token: str,
        install_path: str,
    ) -> None:
        self._session = session
        self._job_id = job_id
        self._lease_token = lease_token
        self._install_path = install_path
        self._finished = False

    async def complete(self, result_payload: Mapping[str, Any]) -> dict[str, Any]:
        if self._finished:
            raise RuntimeError(f"Model download publication already finalized: {self._job_id}")

        result = await self._session.execute(
            text(
                """
                UPDATE public.model_download_jobs
                SET status = 'completed', progress = 1.0,
                    message = 'Download completed', error = NULL,
                    result = CAST(:result_payload AS jsonb), install_path = :install_path,
                    completed_at = now(), publication_source_lease_token = NULL,
                    lease_owner = NULL, lease_token = NULL,
                    lease_expires_at = NULL, heartbeat_at = NULL
                WHERE job_id = :job_id
                  AND status = 'promoting'
                  AND cancel_requested = false
                  AND pause_requested = false
                  AND lease_token = CAST(:lease_token AS uuid)
                RETURNING *
                """
            ),
            {
                "job_id": self._job_id,
                "lease_token": self._lease_token,
                "result_payload": _json(dict(result_payload)),
                "install_path": self._install_path,
            },
        )
        completed = _mapping(result.mappings().first())
        if completed is None:
            raise RuntimeError(
                f"Model download publication ownership changed while locked: {self._job_id}"
            )

        await self._session.execute(
            text(
                """
                UPDATE public.model_download_jobs
                SET status = 'cancelled',
                    cancel_requested = true,
                    pause_requested = false,
                    message = 'Superseded by completed canonical job for the same install target',
                    completed_at = now(),
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL
                WHERE job_id <> :job_id
                  AND install_path = :install_path
                  AND status IN ('queued', 'paused')
                  AND lease_token IS NULL
                """
            ),
            {"job_id": self._job_id, "install_path": self._install_path},
        )
        await self._session.execute(
            text(
                """
                UPDATE public.model_download_jobs
                SET cancel_requested = true,
                    message = 'Cancellation requested because the install target completed elsewhere'
                WHERE job_id <> :job_id
                  AND install_path = :install_path
                  AND status IN ('running', 'pause_requested')
                  AND lease_token IS NOT NULL
                  AND lease_expires_at > now()
                """
            ),
            {"job_id": self._job_id, "install_path": self._install_path},
        )
        self._finished = True
        return completed

    async def abort_for_retry(
        self,
        *,
        error: str,
        retry_base_seconds: int,
    ) -> dict[str, Any]:
        if self._finished:
            raise RuntimeError(f"Model download publication already finalized: {self._job_id}")
        row = await _fail_or_retry_in_session(
            self._session,
            job_id=self._job_id,
            lease_token=self._lease_token,
            error=error,
            retry_base_seconds=retry_base_seconds,
        )
        if row is None:
            raise RuntimeError(
                f"Model download publication ownership changed while aborting: {self._job_id}"
            )
        self._finished = True
        return row


class ModelDownloadRepository:
    """Own durable job state, runtime cap, target exclusivity, and lease fencing."""

    async def initialize_global_concurrency_limit(self, default_limit: int) -> int:
        async with async_transaction_scope() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO public.model_download_runtime_settings (
                        singleton, max_concurrent_downloads
                    ) VALUES (true, :default_limit)
                    ON CONFLICT (singleton) DO NOTHING
                    """
                ),
                {"default_limit": default_limit},
            )
            result = await session.execute(
                text(
                    """
                    SELECT max_concurrent_downloads
                    FROM public.model_download_runtime_settings
                    WHERE singleton = true
                    """
                )
            )
            return int(result.scalar_one())

    async def get_global_concurrency_limit(self) -> int:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    SELECT max_concurrent_downloads
                    FROM public.model_download_runtime_settings
                    WHERE singleton = true
                    """
                )
            )
            value = result.scalar_one_or_none()
            if value is None:
                raise RuntimeError("model download runtime settings are not initialized")
            return int(value)

    async def set_global_concurrency_limit(self, value: int) -> int:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_runtime_settings
                    SET max_concurrent_downloads = :value
                    WHERE singleton = true
                    RETURNING max_concurrent_downloads
                    """
                ),
                {"value": value},
            )
            updated = result.scalar_one_or_none()
            if updated is None:
                raise RuntimeError("model download runtime settings are not initialized")
            return int(updated)

    async def create_job(
        self, payload: Mapping[str, Any], *, max_attempts: int,
        validate_target: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """Create one durable job per canonical install target.

        Concurrent requests for a target already owned by nonterminal durable
        work reuse that job instead of creating a second filesystem mutator.
        The target-scoped advisory lock makes the check/insert atomic across
        API processes without introducing process-local authority.
        """
        statement = text(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, revision, channel_id, storage_key, status,
                progress, message, error, result, requested_by, tenant_id, trust_remote_code,
                license_accepted, include_patterns, exclude_patterns, pin,
                force_redownload, download_method, pause_requested, cancel_requested, warnings,
                detected_runtime, detected_modality, install_path, max_attempts
            ) VALUES (
                :job_id, :model_id, :revision, :channel_id, :storage_key, 'queued',
                :progress, :message, :error, CAST(:result AS jsonb), :requested_by,
                :tenant_id, :trust_remote_code, :license_accepted,
                CAST(:include_patterns AS jsonb), CAST(:exclude_patterns AS jsonb),
                :pin, :force_redownload, :download_method, false, false, CAST(:warnings AS jsonb),
                :detected_runtime, :detected_modality, :install_path, :max_attempts
            )
            RETURNING *
            """
        )
        params = {
            "job_id": payload["job_id"],
            "tenant_id": payload.get("tenant_id"),
            "model_id": payload["model_id"],
            "revision": payload.get("revision"),
            "channel_id": payload["channel_id"],
            "storage_key": payload.get("storage_key"),
            "progress": float(payload.get("progress") or 0.0),
            "message": str(payload.get("message") or "Queued for download"),
            "error": payload.get("error"),
            "result": _json(payload.get("result")),
            "requested_by": payload.get("requested_by"),
            "trust_remote_code": bool(payload.get("trust_remote_code", False)),
            "license_accepted": bool(payload.get("license_accepted", False)),
            "include_patterns": _json(payload.get("include_patterns")),
            "exclude_patterns": _json(payload.get("exclude_patterns")),
            "pin": bool(payload.get("pin", False)),
            "force_redownload": bool(payload.get("force_redownload", False)),
            "download_method": str(payload.get("download_method") or "hf_hub"),
            "warnings": _json(list(payload.get("warnings") or [])),
            "detected_runtime": payload.get("detected_runtime"),
            "detected_modality": payload.get("detected_modality"),
            "install_path": payload.get("install_path"),
            "max_attempts": max_attempts,
        }
        async with async_transaction_scope() as session:
            install_path = str(params["install_path"] or "").strip() or None
            # Removal checks both model identity and overlapping path ranges.
            # A target-only lock cannot prevent a new alias/child target from
            # appearing after that check. Serialize admission with removal.
            await _lock_publication_registry(session)
            await _lock_install_target(session, install_path)
            if validate_target is not None:
                validate_target()
            if (
                await _has_removal_intent(
                    session, model_id=params["model_id"], install_path=install_path,
                )
                or await _has_installation_reference(
                    session, model_id=params["model_id"], install_path=install_path,
                )
            ):
                raise PermissionError("model_download_target_unavailable")
            if install_path is not None:
                existing_result = await session.execute(
                    text(
                        """
                        SELECT *
                        FROM public.model_download_jobs
                        WHERE install_path = :install_path
                          AND status IN (
                              'queued', 'running', 'promoting', 'paused', 'pause_requested'
                          )
                        ORDER BY
                            CASE
                                WHEN lease_token IS NOT NULL
                                 AND lease_expires_at > now() THEN 0
                                WHEN status = 'queued' THEN 1
                                WHEN status = 'paused' THEN 2
                                ELSE 3
                            END,
                            created_at ASC,
                            job_id ASC
                        FOR UPDATE
                        LIMIT 1
                        """
                    ),
                    {"install_path": install_path},
                )
                existing = _mapping(existing_result.mappings().first())
                if existing is not None:
                    # Shared install targets are exclusive across tenants and owners.
                    if (
                        not params["tenant_id"]
                        or not existing.get("tenant_id")
                        or existing["tenant_id"] != params["tenant_id"]
                        or existing.get("requested_by") != params["requested_by"]
                    ):
                        raise PermissionError("model_download_target_unavailable")
                    existing["_target_reused"] = True
                    existing["_requested_job_id"] = str(payload["job_id"])
                    return existing

            result = await session.execute(statement, params)
            created = dict(result.mappings().one())
            created["_target_reused"] = False
            return created

    async def list_jobs(self, *, status: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM public.model_download_jobs"
        params: dict[str, Any] = {"limit": limit}
        if status:
            sql += " WHERE status = :status"
            params["status"] = status
        sql += " ORDER BY created_at DESC LIMIT :limit"
        async with async_transaction_scope() as session:
            result = await session.execute(text(sql), params)
            return [dict(row) for row in result.mappings().all()]

    async def list_completed_model_installations(
        self, *, tenant_id: str, model_id: str, revision: str,
        channel_id: str, limit: int = 128,
    ) -> list[dict[str, Any]]:
        """SQL-scoped model eligibility evidence for authorized plugin inference.

        Never scan or return unowned legacy jobs (tenant_id IS NULL / '').
        Migration 42 explicitly reserves them for administrator reconciliation,
        not consumer model execution. Filter before pagination so unrelated
        tenants cannot exhaust the eligible result window.
        """
        if not tenant_id or tenant_id == "default" or not all(
            (model_id, revision, channel_id)
        ):
            raise PermissionError("model_installation_tenant_scope_required")
        if not 1 <= limit <= 128:
            raise ValueError("installation result limit out of bounds")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text("""
                    SELECT job_id, model_id, revision, channel_id, status,
                           download_method, tenant_id, license_accepted, trust_remote_code,
                           install_path
                    FROM public.model_download_jobs
                    WHERE tenant_id = :tenant_id
                      AND model_id = :model_id
                      AND revision = :revision
                      AND channel_id = :channel_id
                      AND status = 'completed'
                      AND license_accepted IS TRUE
                      AND trust_remote_code IS NOT TRUE
                    ORDER BY created_at DESC LIMIT :limit
                """),
                {
                    "tenant_id": tenant_id,
                    "model_id": model_id,
                    "revision": revision,
                    "channel_id": channel_id,
                    "limit": limit,
                },
            )
            return [dict(row) for row in result.mappings().all()]

    async def list_owned_jobs(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Scope ownership inside SQL before pagination, never in the UI."""
        if not tenant_id or not user_id or tenant_id == "default":
            raise PermissionError("verified_model_download_owner_required")
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(f"""
                    SELECT job_id, model_id, revision, channel_id, status,
                           download_method, progress, created_at, updated_at,
                           {_OWNED_FAILURE_CATEGORY_SQL}
                    FROM public.model_download_jobs
                    WHERE tenant_id = :tenant_id AND requested_by = :user_id
                    ORDER BY created_at DESC LIMIT :limit
                """),
                {"tenant_id": tenant_id, "user_id": user_id, "limit": limit},
            )
            return [dict(row) for row in result.mappings().all()]

    async def get_owned_job(
        self, *, job_id: str, tenant_id: str, user_id: str
    ) -> Optional[dict[str, Any]]:
        """Resolve a single job with ownership enforced by PostgreSQL."""
        if not job_id or not tenant_id or tenant_id == "default" or not user_id:
            raise PermissionError("verified_model_download_owner_required")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(f"""
                    SELECT job_id, model_id, revision, channel_id, status,
                           download_method, progress, created_at, updated_at,
                           {_OWNED_FAILURE_CATEGORY_SQL}
                    FROM public.model_download_jobs
                    WHERE job_id = :job_id AND tenant_id = :tenant_id
                      AND requested_by = :user_id
                """),
                {"job_id": job_id, "tenant_id": tenant_id, "user_id": user_id},
            )
            return _mapping(result.mappings().first())

    async def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text("SELECT * FROM public.model_download_jobs WHERE job_id = :job_id"),
                {"job_id": job_id},
            )
            return _mapping(result.mappings().first())

    async def record_license_acceptance(
        self, *, tenant_id: str, model_id: str,
        revision: Optional[str], channel_id: Optional[str],
        accepted_by: str,
    ) -> list[dict[str, Any]]:
        """Fail-closed tenant-scoped license acceptance for completed installs.

        KPERSONAL-02/Pocket: models whose files completed through a flow
        that did not persist license acceptance could never satisfy the
        governed local-synthesis snapshot gate, and the UI's acceptance
        control had no way to record anything after installation. Records
        acceptance on every completed, tenant-owned job of the model (the
        terms are per model, not per revision); the audit payload carries
        the actual actor and time — never a backdated claim.
        """
        statement = text(
            """
            UPDATE public.model_download_jobs
            SET license_accepted = TRUE,
                result = jsonb_set(
                    COALESCE(result, '{}'::jsonb),
                    '{license_acceptance}',
                    CAST(:acceptance AS jsonb),
                    TRUE
                )
            WHERE tenant_id = :tenant_id
              AND status = 'completed'
              AND model_id = :model_id
              AND (CAST(:revision AS TEXT) IS NULL OR revision = :revision)
              AND (CAST(:channel_id AS TEXT) IS NULL OR channel_id = :channel_id)
            RETURNING job_id, model_id, revision, channel_id, tenant_id
            """
        )
        params = {
            "tenant_id": tenant_id,
            "model_id": model_id,
            "revision": revision,
            "channel_id": channel_id,
            "acceptance": _json({
                "accepted": True,
                "accepted_by": accepted_by,
                "accepted_at": datetime.now(timezone.utc).isoformat(),
            }),
        }
        async with async_transaction_scope() as session:
            result = await session.execute(statement, params)
            return [_mapping(row) for row in result.mappings().all()]

    async def cancel_job(self, job_id: str, *, tenant_id: Optional[str] = None, user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Request cancellation without releasing a live execution lease.

        Blocking downloads run in ``asyncio.to_thread`` and cannot be stopped by
        cancelling the asyncio task. A leased job therefore keeps its lease and
        remains counted as active until the real I/O returns, fails, or its
        lease expires. Unclaimed work can be cancelled immediately.
        """
        if (tenant_id is None) != (user_id is None):
            raise PermissionError("model_download_owner_scope_incomplete")
        if tenant_id is not None and (not tenant_id or tenant_id == "default" or not user_id):
            raise PermissionError("verified_model_download_owner_required")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET cancel_requested = true,
                        status = CASE
                            WHEN lease_token IS NOT NULL THEN status
                            ELSE 'cancelled'
                        END,
                        message = CASE
                            WHEN lease_token IS NOT NULL
                                THEN 'Cancellation requested; active staging will not be promoted'
                            ELSE 'Cancelled by user'
                        END,
                        lease_owner = CASE WHEN lease_token IS NOT NULL THEN lease_owner ELSE NULL END,
                        lease_token = CASE WHEN lease_token IS NOT NULL THEN lease_token ELSE NULL END,
                        lease_expires_at = CASE WHEN lease_token IS NOT NULL THEN lease_expires_at ELSE NULL END,
                        heartbeat_at = CASE WHEN lease_token IS NOT NULL THEN heartbeat_at ELSE NULL END,
                        completed_at = CASE WHEN lease_token IS NOT NULL THEN completed_at ELSE now() END
                    WHERE job_id = :job_id
                      AND (CAST(:tenant_id AS TEXT) IS NULL OR (tenant_id = :tenant_id AND requested_by = :user_id))
                      AND status NOT IN ('promoting', 'completed', 'failed', 'cancelled')
                    RETURNING *
                    """
                ),
                {"job_id": job_id, "tenant_id": tenant_id, "user_id": user_id},
            )
            return _mapping(result.mappings().first())

    async def pause_job(self, job_id: str, *, tenant_id: Optional[str] = None, user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Pause queued work immediately or fence active work after its I/O ends."""
        if (tenant_id is None) != (user_id is None):
            raise PermissionError("model_download_owner_scope_incomplete")
        if tenant_id is not None and (not tenant_id or tenant_id == "default" or not user_id):
            raise PermissionError("verified_model_download_owner_required")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET pause_requested = true,
                        status = CASE WHEN lease_token IS NOT NULL THEN 'pause_requested' ELSE 'paused' END,
                        message = CASE WHEN lease_token IS NOT NULL
                            THEN 'Pause requested; active staging will not be promoted'
                            ELSE 'Paused before execution' END
                    WHERE job_id = :job_id
                      AND (CAST(:tenant_id AS TEXT) IS NULL OR (tenant_id = :tenant_id AND requested_by = :user_id))
                      AND status IN ('queued', 'running')
                      AND cancel_requested = false
                    RETURNING *
                    """
                ),
                {"job_id": job_id, "tenant_id": tenant_id, "user_id": user_id},
            )
            return _mapping(result.mappings().first())

    async def resume_job(self, job_id: str, *, tenant_id: Optional[str] = None, user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Resume only fully paused work, never a still-leased pause request."""
        if (tenant_id is None) != (user_id is None):
            raise PermissionError("model_download_owner_scope_incomplete")
        if tenant_id is not None and (not tenant_id or tenant_id == "default" or not user_id):
            raise PermissionError("verified_model_download_owner_required")
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET pause_requested = false,
                        status = 'queued',
                        message = 'Resumed and waiting for execution slot',
                        available_at = now(),
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL
                    WHERE job_id = :job_id
                      AND (CAST(:tenant_id AS TEXT) IS NULL OR (tenant_id = :tenant_id AND requested_by = :user_id))
                      AND status = 'paused'
                      AND lease_token IS NULL
                    RETURNING *
                    """
                ),
                {"job_id": job_id, "tenant_id": tenant_id, "user_id": user_id},
            )
            return _mapping(result.mappings().first())

    async def claim_expired_promotion_for_recovery(
        self,
        *,
        worker_id: str,
        lease_seconds: int,
    ) -> Optional[dict[str, Any]]:
        """Claim one interrupted promotion without losing receipt identity.

        ``publication_source_lease_token`` is evidence identity only. Recovery
        execution authority rotates through ``lease_token`` and can be released
        independently without changing which staging receipt must be reconciled.
        """
        recovery_token = str(uuid.uuid4())
        async with async_transaction_scope() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": _MODEL_DOWNLOAD_CLAIM_LOCK},
            )
            if not await _global_capacity_available(session):
                return None
            result = await session.execute(
                text(
                    """
                    WITH candidate AS (
                        SELECT
                            job_id,
                            COALESCE(publication_source_lease_token, lease_token) AS source_lease_token
                        FROM public.model_download_jobs
                        WHERE status = 'promoting'
                          AND (
                              (
                                  publication_source_lease_token IS NULL
                                  AND lease_token IS NOT NULL
                                  AND lease_expires_at <= clock_timestamp()
                              )
                              OR (
                                  publication_source_lease_token IS NOT NULL
                                  AND available_at <= clock_timestamp()
                                  AND (
                                      lease_token IS NULL
                                      OR lease_expires_at <= clock_timestamp()
                                  )
                              )
                          )
                        ORDER BY updated_at ASC, job_id ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE public.model_download_jobs AS jobs
                    SET publication_source_lease_token = candidate.source_lease_token,
                        lease_owner = :worker_id,
                        lease_token = CAST(:recovery_token AS uuid),
                        lease_expires_at = clock_timestamp() + :lease_seconds * interval '1 second',
                        heartbeat_at = clock_timestamp(),
                        message = 'Recovering interrupted publication'
                    FROM candidate
                    WHERE jobs.job_id = candidate.job_id
                    RETURNING jobs.*, jobs.publication_source_lease_token::text AS interrupted_lease_token
                    """
                ),
                {
                    "worker_id": worker_id,
                    "recovery_token": recovery_token,
                    "lease_seconds": lease_seconds,
                },
            )
            return _mapping(result.mappings().first())

    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: int,
        retry_base_seconds: int,
    ) -> Optional[dict[str, Any]]:
        lease_token = str(uuid.uuid4())
        async with async_transaction_scope() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": _MODEL_DOWNLOAD_CLAIM_LOCK},
            )
            # ``promoting`` is intentionally excluded. An expired promotion may
            # already have filesystem/registry side effects and must be claimed
            # by the recovery lane before durable state can return to the queue.
            await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET status = CASE
                            WHEN cancel_requested THEN 'cancelled'
                            WHEN pause_requested THEN 'paused'
                            WHEN attempt_count >= max_attempts THEN 'failed'
                            ELSE 'queued'
                        END,
                        message = CASE
                            WHEN cancel_requested THEN 'Cancelled after worker lease expired'
                            WHEN pause_requested THEN 'Paused after worker lease expired'
                            WHEN attempt_count >= max_attempts
                                THEN 'Download failed after maximum retry attempts'
                            ELSE 'Lease expired; queued for retry'
                        END,
                        error = CASE
                            WHEN cancel_requested OR pause_requested THEN error
                            ELSE COALESCE(error, 'Worker lease expired')
                        END,
                        available_at = CASE
                            WHEN cancel_requested OR pause_requested OR attempt_count >= max_attempts
                                THEN available_at
                            ELSE now() + (:retry_base_seconds * GREATEST(attempt_count, 1)) * interval '1 second'
                        END,
                        dead_lettered_at = CASE
                            WHEN cancel_requested OR pause_requested THEN NULL
                            WHEN attempt_count >= max_attempts THEN now()
                            ELSE dead_lettered_at
                        END,
                        completed_at = CASE
                            WHEN cancel_requested THEN now()
                            WHEN pause_requested THEN NULL
                            WHEN attempt_count >= max_attempts THEN now()
                            ELSE NULL
                        END,
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL
                    WHERE status IN ('running', 'pause_requested')
                      AND lease_token IS NOT NULL
                      AND lease_expires_at <= clock_timestamp()
                    """
                ),
                {"retry_base_seconds": retry_base_seconds},
            )
            if not await _global_capacity_available(session):
                return None

            result = await session.execute(
                text(
                    """
                    WITH candidate AS (
                        SELECT jobs.job_id, jobs.install_path
                        FROM public.model_download_jobs AS jobs
                        WHERE jobs.status = 'queued'
                          AND jobs.cancel_requested = false
                          AND jobs.pause_requested = false
                          AND jobs.available_at <= now()
                          AND (
                              jobs.install_path IS NULL
                              OR NOT EXISTS (
                                  SELECT 1
                                  FROM public.model_download_jobs AS blocker
                                  WHERE blocker.job_id <> jobs.job_id
                                    AND blocker.install_path = jobs.install_path
                                    AND (
                                        blocker.status = 'promoting'
                                        OR (
                                            blocker.status IN ('running', 'pause_requested')
                                            AND blocker.lease_token IS NOT NULL
                                            AND blocker.lease_expires_at > clock_timestamp()
                                        )
                                        OR (
                                            blocker.status IN ('queued', 'paused')
                                            AND blocker.lease_token IS NULL
                                            AND (
                                                blocker.created_at < jobs.created_at
                                                OR (
                                                    blocker.created_at = jobs.created_at
                                                    AND blocker.job_id < jobs.job_id
                                                )
                                            )
                                        )
                                    )
                              )
                          )
                        ORDER BY jobs.created_at ASC, jobs.job_id ASC
                        FOR UPDATE OF jobs SKIP LOCKED
                        LIMIT 1
                    ),
                    superseded AS (
                        UPDATE public.model_download_jobs AS duplicate
                        SET status = 'cancelled',
                            cancel_requested = true,
                            pause_requested = false,
                            message = 'Superseded by canonical job for the same install target',
                            completed_at = now(),
                            lease_owner = NULL,
                            lease_token = NULL,
                            lease_expires_at = NULL,
                            heartbeat_at = NULL
                        FROM candidate
                        WHERE candidate.install_path IS NOT NULL
                          AND duplicate.install_path = candidate.install_path
                          AND duplicate.job_id <> candidate.job_id
                          AND duplicate.status IN ('queued', 'paused')
                          AND duplicate.lease_token IS NULL
                        RETURNING duplicate.job_id
                    )
                    UPDATE public.model_download_jobs AS jobs
                    SET status = 'running',
                        message = 'Downloading',
                        attempt_count = jobs.attempt_count + 1,
                        lease_owner = :worker_id,
                        lease_token = CAST(:lease_token AS uuid),
                        lease_expires_at = now() + :lease_seconds * interval '1 second',
                        heartbeat_at = now(),
                        started_at = now(),
                        error = NULL
                    FROM candidate
                    WHERE jobs.job_id = candidate.job_id
                    RETURNING jobs.*
                    """
                ),
                {
                    "worker_id": worker_id,
                    "lease_token": lease_token,
                    "lease_seconds": lease_seconds,
                },
            )
            return _mapping(result.mappings().first())

    async def heartbeat(self, *, job_id: str, lease_token: str, lease_seconds: int) -> bool:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET heartbeat_at = now(),
                        lease_expires_at = now() + :lease_seconds * interval '1 second'
                    WHERE job_id = :job_id
                      AND status IN ('running', 'promoting', 'pause_requested')
                      AND lease_token = CAST(:lease_token AS uuid)
                      AND lease_expires_at > now()
                    RETURNING job_id
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token, "lease_seconds": lease_seconds},
            )
            return result.first() is not None

    async def lease_is_valid(self, *, job_id: str, lease_token: str) -> bool:
        """Finalize requested states or atomically reserve one target for promotion.

        The target-scoped advisory lock is the final filesystem-mutation fence.
        Even if legacy data already contains two valid leases for one target,
        exactly one holder can transition to ``promoting``. A later holder is
        durably cancelled before shared artifacts or registry state are touched.
        """
        async with async_transaction_scope() as session:
            requested = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET status = CASE WHEN cancel_requested THEN 'cancelled' ELSE 'paused' END,
                        message = CASE WHEN cancel_requested
                            THEN 'Cancelled after active staging stopped'
                            ELSE 'Paused after active staging stopped' END,
                        completed_at = CASE WHEN cancel_requested THEN now() ELSE NULL END,
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL
                    WHERE job_id = :job_id
                      AND status IN ('running', 'pause_requested')
                      AND (cancel_requested = true OR pause_requested = true)
                      AND lease_token = CAST(:lease_token AS uuid)
                      AND lease_expires_at > now()
                    RETURNING status
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token},
            )
            if requested.first() is not None:
                return False

            current_result = await session.execute(
                text(
                    """
                    SELECT install_path, created_at
                    FROM public.model_download_jobs
                    WHERE job_id = :job_id
                      AND status = 'running'
                      AND cancel_requested = false
                      AND pause_requested = false
                      AND lease_token = CAST(:lease_token AS uuid)
                      AND lease_expires_at > now()
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token},
            )
            current = current_result.mappings().first()
            if current is None:
                return False

            install_path = str(current.get("install_path") or "").strip() or None
            await _lock_install_target(session, install_path)
            if install_path is not None:
                fenced = await session.execute(
                    text(
                        """
                        UPDATE public.model_download_jobs AS jobs
                        SET status = 'cancelled',
                            cancel_requested = true,
                            message = 'Superseded before promotion by canonical install-target owner',
                            completed_at = now(),
                            lease_owner = NULL,
                            lease_token = NULL,
                            lease_expires_at = NULL,
                            heartbeat_at = NULL
                        WHERE jobs.job_id = :job_id
                          AND jobs.status = 'running'
                          AND jobs.cancel_requested = false
                          AND jobs.pause_requested = false
                          AND jobs.lease_token = CAST(:lease_token AS uuid)
                          AND jobs.lease_expires_at > now()
                          AND EXISTS (
                              SELECT 1
                              FROM public.model_download_jobs AS sibling
                              WHERE sibling.job_id <> jobs.job_id
                                AND sibling.install_path = jobs.install_path
                                AND (
                                    (
                                        sibling.status = 'promoting'
                                        AND sibling.lease_token IS NOT NULL
                                        AND sibling.lease_expires_at > now()
                                    )
                                    OR (
                                        sibling.status = 'completed'
                                        AND sibling.completed_at IS NOT NULL
                                        AND sibling.completed_at >= jobs.created_at
                                    )
                                )
                          )
                        RETURNING jobs.job_id
                        """
                    ),
                    {"job_id": job_id, "lease_token": lease_token},
                )
                if fenced.first() is not None:
                    return False

            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET status = 'promoting',
                        message = 'Promoting staged artifacts',
                        heartbeat_at = now()
                    WHERE job_id = :job_id
                      AND status = 'running'
                      AND cancel_requested = false
                      AND pause_requested = false
                      AND lease_token = CAST(:lease_token AS uuid)
                      AND lease_expires_at > now()
                    RETURNING job_id
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token},
            )
            return result.first() is not None

    @asynccontextmanager
    async def publication_guard(
        self,
        *,
        job_id: str,
        lease_token: str,
        install_path: str,
    ) -> AsyncIterator[Optional[_ModelDownloadPublication]]:
        """Hold durable ownership across final filesystem and registry publication.

        Publication authority must still have a live lease after this transaction
        wins the shared ledger, target and job-row locks. That wall-clock check happens only after
        the row is held so time spent waiting for either lock cannot resurrect an
        expired worker. Once validated, the short irreversible publication window
        remains owned by this transaction even if the lease later reaches its
        deadline; reclaim stays blocked until terminal durable state commits.
        """
        async with async_transaction_scope() as session:
            # Different targets mutate the same installation registry. Hold the
            # shared publication fence through commit or compensation. Lease
            # revalidation below remains after every lock acquisition.
            await _lock_publication_registry(session)
            await _lock_install_target(session, install_path)
            result = await session.execute(
                text(
                    """
                    SELECT job_id, model_id
                    FROM public.model_download_jobs
                    WHERE job_id = :job_id
                      AND install_path = :install_path
                      AND status = 'promoting'
                      AND cancel_requested = false
                      AND pause_requested = false
                      AND lease_token = CAST(:lease_token AS uuid)
                    FOR UPDATE
                    """
                ),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "install_path": install_path,
                },
            )
            job = result.mappings().first()
            if (
                job is None
                or await _has_removal_intent(
                    session, model_id=job["model_id"], install_path=install_path,
                )
                or await _has_installation_reference(
                    session, model_id=job["model_id"], install_path=install_path,
                )
            ):
                yield None
                return

            lease_live_result = await session.execute(
                text(
                    """
                    SELECT lease_expires_at > clock_timestamp()
                    FROM public.model_download_jobs
                    WHERE job_id = :job_id
                      AND lease_token = CAST(:lease_token AS uuid)
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token},
            )
            if lease_live_result.scalar_one_or_none() is not True:
                yield None
                return

            yield _ModelDownloadPublication(
                session=session,
                job_id=job_id,
                lease_token=lease_token,
                install_path=install_path,
            )

    @asynccontextmanager
    async def library_configuration_guard(self) -> AsyncIterator[bool]:
        """Fence library configuration changes against all governed owners.

        This is not another configuration store. Hold the existing registry
        fence through the caller's settings write and local state projection.
        Never nest a lifecycle transaction inside this context.
        """
        async with async_transaction_scope() as session:
            await _lock_publication_registry(session)
            result = await session.execute(
                text("""
                    SELECT NOT (
                        EXISTS (
                            SELECT 1 FROM public.model_download_jobs
                            WHERE status IN ('queued', 'running', 'promoting',
                                             'paused', 'pause_requested')
                        )
                        OR EXISTS (SELECT 1 FROM public.model_removal_operations)
                        OR EXISTS (SELECT 1 FROM public.model_installation_references)
                    )
                """),
            )
            yield result.scalar_one() is True

    @asynccontextmanager
    async def removal_guard(
        self, *, model_id: str, install_path: str,
    ) -> AsyncIterator[bool]:
        """Fence administrative removal against governed publication and recovery.

        This is coordination, not authorization or a durable removal receipt.
        Do not hold it for an operation that has not passed target validation.
        """
        if not model_id or not install_path:
            raise ValueError("Removal target identity required")
        async with async_transaction_scope() as session:
            await _lock_publication_registry(session)
            await _lock_install_target(session, install_path)
            yield not (
                await _has_removal_intent(
                    session, model_id=model_id, install_path=install_path,
                )
                or await _has_installation_reference(
                    session, model_id=model_id, install_path=install_path,
                )
                or await _has_outstanding_download(
                    session, model_id=model_id, install_path=install_path,
                )
            )

    async def reserve_installation_reference(
        self, *, reference_id: str, runtime_owner_id: str,
        model_id: str, install_path: str, installation_receipt: Mapping[str, Any],
        read_current_receipt: Callable[[], Awaitable[Optional[Mapping[str, Any]]]],
    ) -> dict[str, Any]:
        """Reserve a retained installation identity before trusted runtime loading.

        The trusted service supplies a current-registry reader, invoked within
        this transaction after acquiring the shared lifecycle/target locks.
        A caller cannot use an earlier snapshot alone as admission evidence.
        This contract is not authorization, a loader grant, or a lease.
        Never nest another lifecycle transaction in the receipt reader.
        """
        try:
            reference = uuid.UUID(reference_id)
            owner = uuid.UUID(runtime_owner_id)
            if not reference.int or not owner.int:
                raise ValueError("Missing runtime reference identity")
            if (
                not isinstance(model_id, str) or not model_id.strip()
                or not isinstance(install_path, str) or not install_path.startswith("/")
                or any(part in ("", ".", "..") for part in install_path[1:].split("/"))
                or installation_receipt.get("install_path") != install_path
                or installation_receipt.get("model_id", model_id) != model_id
            ):
                raise ValueError("Invalid installation identity")
            receipt = json.dumps(dict(installation_receipt), allow_nan=False)
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid installation reference identity or evidence") from None
        params = {
            "reference_id": reference, "runtime_owner_id": owner,
            "model_id": model_id, "install_path": install_path, "receipt": receipt,
        }
        async with async_transaction_scope() as session:
            await _lock_publication_registry(session)
            await _lock_install_target(session, install_path)
            if (
                await _has_removal_intent(
                    session, model_id=model_id, install_path=install_path,
                )
                or await _has_outstanding_download(
                    session, model_id=model_id, install_path=install_path,
                )
            ):
                raise PermissionError("model_installation_reference_unavailable")
            current = await read_current_receipt()
            if current is None:
                raise PermissionError("model_installation_reference_unavailable")
            try:
                current_receipt = json.dumps(dict(current), allow_nan=False)
            except (ValueError, TypeError):
                raise PermissionError("model_installation_reference_unavailable") from None
            # JSONB equality preserves the database's exact evidence semantics
            # (in particular booleans are not numbers). Verify on every replay.
            observed = await session.execute(
                text("SELECT CAST(:current AS jsonb) = CAST(:expected AS jsonb)"),
                {"current": current_receipt, "expected": receipt},
            )
            if observed.scalar_one() is not True:
                raise PermissionError("model_installation_reference_unavailable")
            result = await session.execute(
                text("""
                    SELECT *, installation_receipt = CAST(:receipt AS jsonb) AS receipt_matches
                    FROM public.model_installation_references
                    WHERE reference_id = :reference_id
                """),
                params,
            )
            existing = result.mappings().first()
            if existing is not None:
                if (
                    str(existing["runtime_owner_id"]) != str(owner)
                    or existing["model_id"] != model_id
                    or existing["install_path"] != install_path
                    or existing["receipt_matches"] is not True
                ):
                    raise PermissionError("model_installation_reference_unavailable")
                return {key: value for key, value in existing.items() if key != "receipt_matches"}
            conflict = await session.execute(
                text("""
                    SELECT 1 FROM public.model_installation_references
                    WHERE (
                        model_id = :model_id OR install_path = :install_path
                        OR starts_with(install_path, :install_path || '/')
                        OR starts_with(:install_path, install_path || '/')
                    ) AND NOT (
                        model_id = :model_id AND install_path = :install_path
                        AND installation_receipt = CAST(:receipt AS jsonb)
                    )
                    LIMIT 1
                """),
                params,
            )
            if conflict.first() is not None:
                raise PermissionError("model_installation_reference_unavailable")
            inserted = await session.execute(
                text("""
                    INSERT INTO public.model_installation_references (
                        reference_id, runtime_owner_id, model_id, install_path, installation_receipt
                    ) VALUES (
                        :reference_id, :runtime_owner_id, :model_id, :install_path, CAST(:receipt AS jsonb)
                    )
                    RETURNING *
                """),
                params,
            )
            return dict(inserted.mappings().one())

    async def prepare_removal_intent(
        self, *, operation_id: str, actor_id: str, tenant_id: str,
        model_id: str, install_path: str, delete_files: bool,
        prior_registry_entry: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist a reservation from the trusted, authorized lifecycle owner.

        This repository binds identity and evidence; it does not authenticate
        the actor, validate the filesystem namespace or authorize execution.
        The API must not call this until reference admission and recovery are
        wired. The prepared reservation has no expiry or generic clear path.
        """
        try:
            operation = uuid.UUID(operation_id)
            actor = uuid.UUID(actor_id)
            tenant = uuid.UUID(tenant_id)
            if not all(item.int for item in (operation, actor, tenant)):
                raise ValueError("Missing removal identity")
            if (
                not isinstance(model_id, str) or not model_id.strip()
                or not isinstance(install_path, str) or not install_path.strip()
                or type(delete_files) is not bool
                or prior_registry_entry.get("install_path") != install_path
                or prior_registry_entry.get("model_id", model_id) != model_id
                or prior_registry_entry.get("pinned")
            ):
                raise ValueError("Invalid removal evidence")
            receipt = json.dumps(dict(prior_registry_entry), allow_nan=False)
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid removal intent identity or evidence") from None

        async with async_transaction_scope() as session:
            await _lock_publication_registry(session)
            await _lock_install_target(session, install_path)
            result = await session.execute(
                text("""
                    SELECT *,
                           prior_registry_entry = CAST(:receipt AS jsonb) AS receipt_matches
                    FROM public.model_removal_operations
                    WHERE operation_id = :operation_id
                """),
                {"operation_id": operation, "receipt": receipt},
            )
            # The shared registry fence serializes preparation. Immutable
            # receipts require only SELECT/INSERT, not a writable row lock.
            existing = result.mappings().first()
            if existing is not None:
                if (
                    str(existing["actor_id"]) != str(actor)
                    or str(existing["tenant_id"]) != str(tenant)
                    or existing["model_id"] != model_id
                    or existing["install_path"] != install_path
                    or existing["delete_files"] is not delete_files
                    or existing["receipt_matches"] is not True
                ):
                    raise PermissionError("model_removal_intent_unavailable")
                return {key: value for key, value in existing.items() if key != "receipt_matches"}
            if (
                await _has_removal_intent(
                    session, model_id=model_id, install_path=install_path,
                )
                or await _has_installation_reference(
                    session, model_id=model_id, install_path=install_path,
                )
                or await _has_outstanding_download(
                    session, model_id=model_id, install_path=install_path,
                )
            ):
                raise PermissionError("model_removal_target_unavailable")
            inserted = await session.execute(
                text("""
                    INSERT INTO public.model_removal_operations (
                        operation_id, actor_id, tenant_id, model_id, install_path,
                        delete_files, prior_registry_entry
                    ) VALUES (
                        :operation_id, :actor_id, :tenant_id, :model_id, :install_path,
                        :delete_files, CAST(:receipt AS jsonb)
                    )
                    RETURNING *
                """),
                {
                    "operation_id": operation, "actor_id": actor, "tenant_id": tenant,
                    "model_id": model_id, "install_path": install_path,
                    "delete_files": delete_files, "receipt": receipt,
                },
            )
            return dict(inserted.mappings().one())

    @asynccontextmanager
    async def removal_recovery_guard(
        self, *, operation_id: str, actor_id: str, tenant_id: str,
    ) -> AsyncIterator[Optional[_ModelRemovalRecovery]]:
        """Trusted recovery coordination, bound to committed original identity."""
        try:
            operation, actor, tenant = (uuid.UUID(value) for value in (
                operation_id, actor_id, tenant_id,
            ))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid removal recovery identity") from None
        async with async_transaction_scope() as session:
            await _lock_publication_registry(session)
            result = await session.execute(
                text("""
                    SELECT * FROM public.model_removal_operations
                    WHERE operation_id = :operation_id
                      AND actor_id = :actor_id AND tenant_id = :tenant_id
                """),
                {"operation_id": operation, "actor_id": actor, "tenant_id": tenant},
            )
            row = result.mappings().first()
            if row is None:
                yield None
                return
            await _lock_install_target(session, row["install_path"])
            if (
                await _has_outstanding_download(
                    session, model_id=row["model_id"], install_path=row["install_path"],
                )
                or await _has_installation_reference(
                    session, model_id=row["model_id"], install_path=row["install_path"],
                )
            ):
                yield None
                return
            recovery = _ModelRemovalRecovery(session, row)
            try:
                yield recovery
            finally:
                recovery.close()

    async def complete_job(
        self,
        *,
        job_id: str,
        lease_token: str,
        result_payload: Mapping[str, Any],
        install_path: str,
    ) -> Optional[dict[str, Any]]:
        """Compatibility completion path using the same publication transaction."""
        async with self.publication_guard(
            job_id=job_id,
            lease_token=lease_token,
            install_path=install_path,
        ) as publication:
            if publication is None:
                return None
            return await publication.complete(result_payload)

    async def release_publication_for_recovery(
        self,
        *,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> bool:
        """Separate receipt identity from execution authority after uncertainty."""
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET publication_source_lease_token = COALESCE(
                            publication_source_lease_token,
                            lease_token
                        ),
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL,
                        available_at = clock_timestamp(),
                        message = 'Publication interrupted; awaiting recovery',
                        error = :error
                    WHERE job_id = :job_id
                      AND status = 'promoting'
                      AND lease_token = CAST(:lease_token AS uuid)
                    RETURNING job_id
                    """
                ),
                {"job_id": job_id, "lease_token": lease_token, "error": error},
            )
            return result.first() is not None

    async def defer_publication_recovery_retry(
        self,
        *,
        job_id: str,
        lease_token: str,
        error: str,
        retry_base_seconds: int,
    ) -> bool:
        """Release one failed recovery lease while preserving receipt identity."""
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL,
                        available_at = clock_timestamp()
                            + GREATEST(:retry_base_seconds, 1) * interval '1 second',
                        message = 'Publication recovery deferred; retry scheduled',
                        error = :error
                    WHERE job_id = :job_id
                      AND status = 'promoting'
                      AND publication_source_lease_token IS NOT NULL
                      AND lease_token = CAST(:lease_token AS uuid)
                    RETURNING job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "error": error,
                    "retry_base_seconds": retry_base_seconds,
                },
            )
            return result.first() is not None

    async def fail_or_retry(
        self,
        *,
        job_id: str,
        lease_token: str,
        error: str,
        retry_base_seconds: int,
    ) -> Optional[dict[str, Any]]:
        async with async_transaction_scope() as session:
            return await _fail_or_retry_in_session(
                session,
                job_id=job_id,
                lease_token=lease_token,
                error=error,
                retry_base_seconds=retry_base_seconds,
            )

    async def release_for_shutdown(
        self,
        *,
        job_id: str,
        lease_token: str,
        retry_delay_seconds: int = 0,
    ) -> bool:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE public.model_download_jobs
                    SET status = CASE
                            WHEN cancel_requested THEN 'cancelled'
                            WHEN pause_requested THEN 'paused'
                            ELSE 'queued'
                        END,
                        message = CASE
                            WHEN cancel_requested THEN 'Cancelled while worker stopped'
                            WHEN pause_requested THEN 'Paused while worker stopped'
                            ELSE 'Worker stopped; queued for retry'
                        END,
                        available_at = CASE
                            WHEN cancel_requested OR pause_requested THEN available_at
                            ELSE now() + :retry_delay_seconds * interval '1 second'
                        END,
                        completed_at = CASE WHEN cancel_requested THEN now() ELSE completed_at END,
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL
                    WHERE job_id = :job_id
                      AND status IN ('running', 'pause_requested')
                      AND lease_token = CAST(:lease_token AS uuid)
                    RETURNING job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "retry_delay_seconds": retry_delay_seconds,
                },
            )
            return result.first() is not None

    async def cleanup_finished_jobs(self, *, max_age_seconds: int) -> int:
        async with async_transaction_scope() as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM public.model_download_jobs
                    WHERE status IN ('completed', 'failed', 'cancelled')
                      AND updated_at < now() - :max_age_seconds * interval '1 second'
                    RETURNING job_id
                    """
                ),
                {"max_age_seconds": max_age_seconds},
            )
            return len(result.all())

    async def import_legacy_jobs(
        self,
        jobs: Sequence[Mapping[str, Any]],
        *,
        max_attempts: int,
    ) -> int:
        if not jobs:
            return 0
        inserted = 0
        async with async_transaction_scope() as session:
            # Legacy import can also introduce nonterminal jobs. Participate
            # in the same admission fence before the import-specific lock.
            await _lock_publication_registry(session)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": _MODEL_DOWNLOAD_IMPORT_LOCK},
            )
            for source in jobs:
                old_status = str(source.get("status") or "queued")
                if old_status == "running":
                    status = "queued"
                    message = "Recovered from legacy running job; queued after restart"
                elif old_status == "pause_requested":
                    status = "paused"
                    message = "Recovered from legacy pause request"
                elif old_status in {"queued", "paused", "completed", "failed", "cancelled"}:
                    status = old_status
                    message = str(source.get("message") or "Imported from legacy state")
                else:
                    status = "queued"
                    message = "Recovered from unknown legacy state; queued"
                if status not in ("completed", "failed", "cancelled") and (
                    await _has_removal_intent(
                        session, model_id=source["model_id"], install_path=source.get("install_path"),
                    )
                    or await _has_installation_reference(
                        session, model_id=source["model_id"], install_path=source.get("install_path"),
                    )
                ):
                    raise PermissionError("model_download_target_unavailable")
                imported_at = datetime.now(timezone.utc)
                created_at = _legacy_timestamp(source.get("created_at"), fallback=imported_at)
                updated_at = _legacy_timestamp(source.get("updated_at"), fallback=imported_at)
                result = await session.execute(
                    text(
                        """
                        INSERT INTO public.model_download_jobs (
                            job_id, model_id, revision, channel_id, storage_key, status,
                            progress, message, error, result, created_at, updated_at,
                            requested_by, trust_remote_code, license_accepted,
                            include_patterns, exclude_patterns, pin, force_redownload,
                            pause_requested, cancel_requested, warnings, detected_runtime,
                            detected_modality, install_path, max_attempts, legacy_imported_at,
                            completed_at
                        ) VALUES (
                            :job_id, :model_id, :revision, :channel_id, :storage_key, :status,
                            :progress, :message, :error, CAST(:result_payload AS jsonb),
                            CAST(:created_at AS timestamptz), CAST(:updated_at AS timestamptz),
                            :requested_by, :trust_remote_code, :license_accepted,
                            CAST(:include_patterns AS jsonb), CAST(:exclude_patterns AS jsonb),
                            :pin, :force_redownload, :pause_requested, :cancel_requested,
                            CAST(:warnings AS jsonb), :detected_runtime, :detected_modality,
                            :install_path, :max_attempts, now(),
                            CASE WHEN :status IN ('completed', 'failed', 'cancelled')
                                THEN CAST(:updated_at AS timestamptz) ELSE NULL END
                        )
                        ON CONFLICT (job_id) DO NOTHING
                        RETURNING job_id
                        """
                    ),
                    {
                        "job_id": source["job_id"],
                        "model_id": source["model_id"],
                        "revision": source.get("revision"),
                        "channel_id": source.get("channel_id") or "core_runtime_transformers",
                        "storage_key": source.get("storage_key") or source.get("library_override"),
                        "status": status,
                        "progress": float(source.get("progress") or 0.0),
                        "message": message,
                        "error": source.get("error"),
                        "result_payload": _json(source.get("result")),
                        "created_at": created_at,
                        "updated_at": updated_at,
                        "requested_by": source.get("requested_by"),
                        "trust_remote_code": bool(source.get("trust_remote_code", False)),
                        "license_accepted": bool(source.get("license_accepted", False)),
                        "include_patterns": _json(source.get("include_patterns")),
                        "exclude_patterns": _json(source.get("exclude_patterns")),
                        "pin": bool(source.get("pin", False)),
                        "force_redownload": bool(source.get("force_redownload", False)),
                        "pause_requested": status == "paused" or bool(source.get("pause_requested", False)),
                        "cancel_requested": bool(source.get("cancel_requested", False)),
                        "warnings": _json(list(source.get("warnings") or [])),
                        "detected_runtime": source.get("detected_runtime"),
                        "detected_modality": source.get("detected_modality"),
                        "install_path": source.get("install_path"),
                        "max_attempts": max_attempts,
                    },
                )
                if result.first() is not None:
                    inserted += 1
        return inserted


__all__ = ["ModelDownloadRepository"]
