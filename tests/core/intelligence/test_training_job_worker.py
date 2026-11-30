from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.ml.training.contracts import (
    TrainingJob,
)
from ai_karen_engine.core.intelligence.ml.training.job_ledger import TrainingJobLedger
from ai_karen_engine.core.intelligence.ml.training.job_worker import TrainingJobWorker


class WorkbenchStub:
    def preflight(self, **configuration):
        return {"ready": True, "checks": []}


class PipelineStub:
    def __init__(self, success=True):
        self.success = success
        self.calls = 0

    async def run(self, result, on_state=None, authorize_publication=None):
        self.calls += 1
        if on_state is not None:
            result.job.status = 'RUNNING'
            await on_state('RUNNING', result.job)
            result.job.status = 'EVALUATING'
            await on_state('EVALUATING', result.job)
        if authorize_publication is not None and not authorize_publication():
            result.error = 'Expired training lease'
            result.job.status = 'FAILED'
            return result
        if self.success:
            result.job.status = "SUCCEEDED"
            result.registered = True
        else:
            result.job.status = "FAILED"
            result.error = "Synthetic failure"
        return result


def enqueue(store):
    job = TrainingJob(
        job_id="candidate-1", task="affect",
        base_model="sklearn", dataset_version="test-v1",
        metadata={
            "tenant_id": "tenant-a",
            "advanced_config": {
                "engine": "sklearn", "task": "affect",
                "dataset_version": "test-v1",
            },
        },
    )
    store.submit(job, tenant_id="tenant-a", user_id="operator")


@pytest.mark.asyncio
async def test_worker_claims_and_finishes_persisted_job(tmp_path):
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    enqueue(store)
    pipeline = PipelineStub()
    worker = TrainingJobWorker(ledger=store, pipeline=pipeline, workbench=WorkbenchStub())
    result = await worker.run_claimed("candidate-1", tenant_id="tenant-a")
    assert result["status"] == "SUCCEEDED"
    assert pipeline.calls == 1
    with pytest.raises(ValueError, match="already claimed"):
        await worker.run_claimed("candidate-1", tenant_id="tenant-a")


@pytest.mark.asyncio
async def test_worker_marks_failure_and_preserves_evidence(tmp_path):
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    enqueue(store)
    worker = TrainingJobWorker(
        ledger=store, pipeline=PipelineStub(False), workbench=WorkbenchStub(),
    )
    with pytest.raises(RuntimeError, match="Synthetic failure"):
        await worker.run_claimed("candidate-1", tenant_id="tenant-a")
    record = store.get("candidate-1", tenant_id="tenant-a")
    assert record["status"] == "FAILED"
    assert "Synthetic failure" in record["job"]["error_message"]


@pytest.mark.asyncio
async def test_worker_never_claims_another_tenants_job(tmp_path):
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    enqueue(store)
    worker = TrainingJobWorker(
        ledger=store, pipeline=PipelineStub(), workbench=WorkbenchStub(),
    )
    with pytest.raises(ValueError, match="already claimed"):
        await worker.run_claimed("candidate-1", tenant_id="tenant-b")
    assert store.get("candidate-1", tenant_id="tenant-a")["status"] == "QUEUED"


@pytest.mark.asyncio
async def test_worker_rejects_dataset_scope_not_in_approved_configuration(tmp_path):
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    job = TrainingJob(
        job_id="scope-mismatch", task="affect", base_model="sklearn",
        dataset_version="test-v1",
        metadata={
            "tenant_id": "tenant-a",
            "dataset_scope": "tenant",
            "advanced_config": {
                "engine": "sklearn", "task": "affect",
                "dataset_version": "test-v1",
                "dataset_scope": "legacy",
            },
        },
    )
    store.submit(job, tenant_id="tenant-a", user_id="operator")
    pipeline = PipelineStub()
    worker = TrainingJobWorker(ledger=store, pipeline=pipeline, workbench=WorkbenchStub())
    with pytest.raises(ValueError, match="dataset scope"):
        await worker.run_claimed("scope-mismatch", tenant_id="tenant-a")
    assert pipeline.calls == 0
    assert store.get("scope-mismatch", tenant_id="tenant-a")["status"] == "FAILED"


@pytest.mark.asyncio
async def test_worker_rejects_unknown_dataset_scope(tmp_path):
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    job = TrainingJob(
        job_id="scope-unknown", task="affect", base_model="sklearn",
        dataset_version="test-v1",
        metadata={
            "tenant_id": "tenant-a",
            "dataset_scope": "unapproved",
            "advanced_config": {
                "engine": "sklearn", "task": "affect",
                "dataset_version": "test-v1",
                "dataset_scope": "unapproved",
            },
        },
    )
    store.submit(job, tenant_id="tenant-a", user_id="operator")
    pipeline = PipelineStub()
    worker = TrainingJobWorker(ledger=store, pipeline=pipeline, workbench=WorkbenchStub())
    with pytest.raises(ValueError, match="Unknown training dataset scope"):
        await worker.run_claimed("scope-unknown", tenant_id="tenant-a")
    assert pipeline.calls == 0


@pytest.mark.asyncio
async def test_held_worker_cannot_construct_or_claim_queued_job(tmp_path, monkeypatch):
    from ai_karen_engine.config.database import DatabaseRecoveryHold

    monkeypatch.setenv("KAREN_DATABASE_RECOVERY_MODE", "normal")
    store = TrainingJobLedger(tmp_path / "jobs.sqlite3")
    enqueue(store)
    pipeline = PipelineStub()
    worker = TrainingJobWorker(ledger=store, pipeline=pipeline, workbench=WorkbenchStub())
    monkeypatch.setenv("KAREN_DATABASE_RECOVERY_MODE", "hold")
    with pytest.raises(DatabaseRecoveryHold):
        TrainingJobWorker(ledger=store, pipeline=pipeline, workbench=WorkbenchStub())
    with pytest.raises(DatabaseRecoveryHold):
        await worker.run_claimed("candidate-1", tenant_id="tenant-a")
    with pytest.raises(DatabaseRecoveryHold):
        store.claim("candidate-1", tenant_id="tenant-a")
    assert store.get("candidate-1", tenant_id="tenant-a")["status"] == "QUEUED"
    assert pipeline.calls == 0
    assert store.next_queued(tenant_id="tenant-a") == "candidate-1"


@pytest.mark.asyncio
async def test_held_standalone_worker_denies_before_ledger_or_dependency_probes(monkeypatch):
    from unittest.mock import Mock
    from ai_karen_engine.config.database import DatabaseRecoveryHold
    from ai_karen_engine.core.intelligence.ml.training import worker_service

    ledger = Mock()
    worker = Mock()
    monkeypatch.setattr(worker_service, "TrainingJobLedger", ledger)
    monkeypatch.setattr(worker_service, "TrainingJobWorker", worker)
    monkeypatch.setenv("KAREN_DATABASE_RECOVERY_MODE", "hold")
    with pytest.raises(DatabaseRecoveryHold):
        await worker_service.serve(tenant_id="tenant-a")
    ledger.assert_not_called()
    worker.assert_not_called()


@pytest.mark.asyncio
async def test_standalone_worker_does_not_retry_recovery_denial(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from ai_karen_engine.config.database import DatabaseRecoveryHold
    from ai_karen_engine.core.intelligence.ml.training import worker_service

    monkeypatch.setenv("KAREN_DATABASE_RECOVERY_MODE", "normal")
    ledger = Mock()
    ledger.next_queued.return_value = "candidate-1"
    worker = Mock()
    worker.run_claimed = AsyncMock(side_effect=DatabaseRecoveryHold("held"))
    monkeypatch.setattr(worker_service, "TrainingJobLedger", lambda: ledger)
    monkeypatch.setattr(worker_service, "TrainingJobWorker", lambda **kwargs: worker)
    # No GPU or optional backend dependency is necessary for dispatch testing.
    def missing(name):
        raise ImportError(name)
    monkeypatch.setattr(worker_service.importlib, "import_module", missing)
    with pytest.raises(DatabaseRecoveryHold):
        await worker_service.serve(tenant_id="tenant-a")
    worker.run_claimed.assert_awaited_once_with("candidate-1", tenant_id="tenant-a")
    ledger.next_queued.assert_called_once_with(tenant_id="tenant-a")
    ledger.worker_unregister.assert_called_once()
