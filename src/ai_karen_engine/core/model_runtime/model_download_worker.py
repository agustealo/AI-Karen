"""Long-lived durable model-download worker owned by application lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from typing import Any, Optional

from ai_karen_engine.config.model_download import ModelDownloadWorkerSettings
from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.model_runtime.model_download_publication_recovery import (
    ModelDownloadPublicationRecoveryRequired,
)
from ai_karen_engine.core.runtime.resilience.connection_health_manager import (
    RetryConfig,
    is_transient_database_error as is_transient_error,
    retry_delay_seconds,
)

logger = get_logger(__name__)


class ModelDownloadWorker:
    """Poll durable job truth and execute only database-issued claims.

    Local tasks are operational handles for shutdown only. They are never used
    to decide queue eligibility or installation-wide concurrency.
    """

    def __init__(self, service: Any, settings: ModelDownloadWorkerSettings):
        self._service = service
        self._settings = settings.validate()
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{id(self):x}"
        self._stop = asyncio.Event()
        self._runner: Optional[asyncio.Task[None]] = None
        self._executions: set[asyncio.Task[None]] = set()

    @property
    def running(self) -> bool:
        return self._runner is not None and not self._runner.done()

    async def start(self) -> None:
        if not self._settings.enabled or self.running:
            return
        self._stop.clear()
        self._runner = asyncio.create_task(
            self._run(),
            name="model-download-worker",
        )
        logger.info("model_download_worker_started worker_id=%s", self.worker_id)

    async def stop(self) -> None:
        self._stop.set()
        runner = self._runner
        if runner is not None:
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner
            self._runner = None

        pending = list(self._executions)
        if pending:
            done, still_pending = await asyncio.wait(
                pending,
                timeout=float(self._settings.shutdown_grace_seconds),
            )
            del done
            for task in still_pending:
                task.cancel()
            if still_pending:
                await asyncio.gather(*still_pending, return_exceptions=True)
        self._prune_finished()
        logger.info("model_download_worker_stopped worker_id=%s", self.worker_id)

    async def _run(self) -> None:
        retry_config = RetryConfig()
        consecutive_failures = 0
        while not self._stop.is_set():
            try:
                self._prune_finished()
                local_limit = max(1, await self._service.get_global_concurrency_limit())
                while len(self._executions) < local_limit and not self._stop.is_set():
                    recovery = await self._service.claim_publication_recovery(self.worker_id)
                    if recovery is not None:
                        task = asyncio.create_task(
                            self._execute_recovery_claim(recovery),
                            name=f"model-download-recovery:{recovery['job_id']}",
                        )
                        self._executions.add(task)
                        continue

                    claim = await self._service.claim_next_job(self.worker_id)
                    if claim is None:
                        break
                    task = asyncio.create_task(
                        self._execute_claim(claim),
                        name=f"model-download:{claim['job_id']}",
                    )
                    self._executions.add(task)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                consecutive_failures += 1
                # A database outage must degrade queue throughput, not kill the
                # application-owned worker or flood the log once per poll. Only
                # outages a healthy database heals on its own are quieted; a
                # programming, schema, or authentication defect keeps its full
                # traceback so it is never mistaken for a transient blip.
                if is_transient_error(exc):
                    logger.warning(
                        "model_download_worker_paused reason=transient_db_error "
                        "error_type=%s consecutive_failures=%s",
                        type(exc).__name__,
                        consecutive_failures,
                    )
                    logger.debug(
                        "model_download_worker_poll_failure_detail worker_id=%s",
                        self.worker_id,
                        exc_info=exc,
                    )
                    if await self._wait_for_shutdown(
                        retry_delay_seconds(
                            retry_config,
                            consecutive_failures,
                            minimum=self._settings.poll_interval_seconds,
                        )
                    ):
                        break
                    continue
                logger.exception(
                    "model_download_worker_poll_failed worker_id=%s",
                    self.worker_id,
                )

            if consecutive_failures:
                logger.info(
                    "model_download_worker_resumed after_db_outage consecutive_failures=%s",
                    consecutive_failures,
                )
                consecutive_failures = 0

            if await self._wait_for_shutdown(self._settings.poll_interval_seconds):
                break

    async def _wait_for_shutdown(self, timeout: float) -> bool:
        """Sleep for ``timeout`` seconds unless shutdown is requested first."""
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=timeout)
        except TimeoutError:
            return False
        return True

    def _prune_finished(self) -> None:
        finished = {task for task in self._executions if task.done()}
        self._executions.difference_update(finished)
        for task in finished:
            with contextlib.suppress(asyncio.CancelledError):
                exc = task.exception()
                if exc is not None:
                    logger.error("model_download_execution_failed", exc_info=exc)

    async def _execute_claim(self, claim: dict[str, Any]) -> None:
        job_id = str(claim["job_id"])
        lease_token = str(claim["lease_token"])
        heartbeat = asyncio.create_task(
            self._heartbeat(job_id, lease_token),
            name=f"model-download-heartbeat:{job_id}",
        )
        try:
            await self._service.execute_claimed_job(claim)
        except asyncio.CancelledError:
            await self._release_cancelled_claim(job_id, lease_token)
            raise
        except ModelDownloadPublicationRecoveryRequired:
            # The runtime already preserved ``promoting`` and made the lease
            # recoverable. Generic fail/retry would discard the reconciliation
            # boundary and could let a new download overwrite live side effects.
            logger.exception("model_download_publication_recovery_required job_id=%s", job_id)
        except Exception as exc:
            if await self._durable_job_is_promoting(job_id):
                # Any exception that escapes after PostgreSQL reserved
                # ``promoting`` is publication uncertainty unless the runtime
                # already proved compensation and moved the row out of that
                # state. Fail closed and let the recovery lease path reconcile.
                logger.exception(
                    "model_download_unresolved_promotion_preserved job_id=%s",
                    job_id,
                )
            else:
                logger.exception("model_download_claim_execution_error job_id=%s", job_id)
                await self._service.fail_claim(job_id, lease_token, exc)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _execute_recovery_claim(self, claim: dict[str, Any]) -> None:
        job_id = str(claim["job_id"])
        lease_token = str(claim["lease_token"])
        heartbeat = asyncio.create_task(
            self._heartbeat(job_id, lease_token),
            name=f"model-download-recovery-heartbeat:{job_id}",
        )
        try:
            await self._service.recover_interrupted_publication(claim)
        except asyncio.CancelledError:
            await self._release_cancelled_claim(job_id, lease_token)
            raise
        except Exception as exc:
            # Recovery failures stay ``promoting`` but must not hold the global
            # execution slot until lease expiry. PostgreSQL preserves the
            # original receipt identity, clears only this recovery lease, and
            # schedules a bounded retry. If that release fails, the live lease
            # naturally expires and the same durable recovery lane remains safe.
            logger.exception("model_download_publication_recovery_failed job_id=%s", job_id)
            try:
                await self._service.defer_publication_recovery_retry(
                    job_id,
                    lease_token,
                    exc,
                )
            except Exception:
                logger.exception(
                    "model_download_publication_recovery_defer_failed job_id=%s",
                    job_id,
                )
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _durable_job_is_promoting(self, job_id: str) -> bool:
        try:
            job = await asyncio.shield(self._service.get_job(job_id))
        except Exception:
            # Unknown durable state is not permission to destroy publication
            # intent. The active lease will naturally expire and be recovered.
            logger.exception(
                "model_download_failure_state_unavailable job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )
            return True
        return bool(job is not None and job.get("status") == "promoting")

    async def _release_cancelled_claim(self, job_id: str, lease_token: str) -> None:
        """Release only work that has not entered final filesystem promotion.

        ``asyncio.to_thread`` cannot stop an already-running rename operation.
        If cancellation lands after the repository reserved ``promoting``, the
        safest ownership rule is to keep the lease fenced and let it expire.
        A subsequent worker then claims recovery before any ordinary retry.
        """
        try:
            job = await asyncio.shield(self._service.get_job(job_id))
        except Exception:
            logger.exception(
                "model_download_cancel_state_unavailable job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )
            return

        if job is not None and job.get("status") == "promoting":
            logger.warning(
                "model_download_promotion_cancel_deferred job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )
            return

        try:
            await asyncio.shield(
                self._service.release_claim_for_shutdown(job_id, lease_token)
            )
        except Exception:
            logger.exception(
                "model_download_cancel_release_failed job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )

    async def _heartbeat(self, job_id: str, lease_token: str) -> None:
        try:
            # Shutdown stops new claims first, but executions are allowed to run
            # through the configured grace period. Their lease must remain live
            # for that entire period or another worker could reclaim the same
            # durable job while the original execution is still active. The
            # execution owner cancels this heartbeat in ``_execute_claim`` once
            # the execution completes or is cancelled after the grace timeout.
            while True:
                await asyncio.sleep(self._settings.heartbeat_seconds)
                renewed = await self._service.heartbeat_claim(job_id, lease_token)
                if not renewed:
                    logger.warning(
                        "model_download_lease_lost job_id=%s worker_id=%s",
                        job_id,
                        self.worker_id,
                    )
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            # A failed heartbeat is not equivalent to a lost lease. Stop
            # renewing and let the lease expire naturally; promotion remains
            # transaction-fenced by the repository.
            logger.exception(
                "model_download_heartbeat_failed job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )


__all__ = ["ModelDownloadWorker"]
