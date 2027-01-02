"""Database-outage recovery contract for long-lived poll loops.

A Postgres restart used to produce a full SQLAlchemy/asyncpg traceback on every
poll (every 1 s for the model-download worker). These tests pin the replacement:
transient outages are backed off and logged once per attempt as a WARNING, while
permanent defects keep their full diagnostics.
"""

from __future__ import annotations

import asyncio

import pytest

from ai_karen_engine.config.model_download import ModelDownloadWorkerSettings
from ai_karen_engine.core.model_runtime.model_download_worker import ModelDownloadWorker
from ai_karen_engine.core.runtime.resilience.connection_health_manager import (
    RetryConfig,
    is_transient_database_error,
    retry_delay_seconds,
)


class _CannotConnectNowError(Exception):
    """Stands in for asyncpg.exceptions.CannotConnectNowError by name."""


_CannotConnectNowError.__name__ = "CannotConnectNowError"


class _InvalidPasswordError(Exception):
    pass


_InvalidPasswordError.__name__ = "InvalidPasswordError"


class _ProgrammingError(Exception):
    pass


_ProgrammingError.__name__ = "ProgrammingError"


def test_transient_database_errors_are_recognised() -> None:
    assert is_transient_database_error(_CannotConnectNowError("the database system is shutting down"))
    assert is_transient_database_error(ConnectionResetError("Connection reset by peer"))
    assert is_transient_database_error(RuntimeError("server closed the connection unexpectedly"))
    assert is_transient_database_error(RuntimeError("terminating connection due to administrator command"))


@pytest.mark.parametrize(
    "error",
    [
        _InvalidPasswordError("password authentication failed for user postgres"),
        _ProgrammingError('column "nope" does not exist'),
        RuntimeError("relation model_download_jobs does not exist"),
    ],
)
def test_permanent_database_errors_are_not_transient(error: Exception) -> None:
    assert not is_transient_database_error(error)


def test_backoff_is_bounded_and_floored() -> None:
    policy = RetryConfig(base_delay=1.0, max_delay=8.0, exponential_base=2.0, jitter=False)
    delays = [retry_delay_seconds(policy, failures, minimum=0.5) for failures in range(1, 12)]

    assert delays[0] == pytest.approx(1.0)
    assert delays[1] > delays[0]
    assert max(delays) == pytest.approx(8.0), "backoff must cap at max_delay"
    assert all(delay >= 0.5 for delay in delays)


def test_backoff_applies_jitter_within_bounds() -> None:
    policy = RetryConfig(base_delay=4.0, max_delay=4.0, jitter=True)
    samples = {retry_delay_seconds(policy, 3, minimum=0.1) for _ in range(20)}

    assert len(samples) > 1, "jitter must vary the delay"
    assert all(2.0 <= sample <= 4.0 for sample in samples)


class _OutageService:
    """Control-plane stand-in whose claim path fails while the database is down."""

    def __init__(self, failures: int, error: Exception) -> None:
        self.calls = 0
        self._failures = failures
        self._error = error

    async def get_global_concurrency_limit(self) -> int:
        self.calls += 1
        if self.calls <= self._failures:
            raise self._error
        return 1

    async def claim_publication_recovery(self, worker_id: str):
        return None

    async def claim_next_job(self, worker_id: str):
        return None


async def test_worker_survives_a_database_outage_and_resumes(caplog: pytest.LogCaptureFixture) -> None:
    service = _OutageService(failures=2, error=_CannotConnectNowError("the database system is shutting down"))
    settings = ModelDownloadWorkerSettings(
        poll_interval_seconds=0.01,
        shutdown_grace_seconds=1,
    )
    worker = ModelDownloadWorker(service, settings)

    caplog.set_level("DEBUG")
    with caplog.at_level("DEBUG"):
        await worker.start()
        # Backoff floors at RetryConfig.base_delay (1 s), so allow it to elapse.
        for _ in range(300):
            if service.calls > 2 and not worker._executions:  # noqa: SLF001
                break
            await asyncio.sleep(0.05)
        # Let the post-recovery log line land before shutdown.
        await asyncio.sleep(0.1)
        await worker.stop()

    assert service.calls > 2, "the worker must keep polling after a failed poll"
    assert not worker.running

    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    errors = [
        record
        for record in caplog.records
        if record.levelname == "ERROR" and "poll_failed" in record.getMessage()
    ]
    assert warnings, "a transient outage must be reported"
    assert any("model_download_worker_paused" in record.getMessage() for record in warnings)
    assert not errors, "a transient outage must not use full ERROR diagnostics"
    assert any("model_download_worker_resumed" in record.getMessage() for record in caplog.records)
