from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Optional, Sequence
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.config.model_download import ModelDownloadWorkerSettings
from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import (
    DownloadResult,
    E_DISK,
    ModelInfo,
    ModelOrchestratorError,
    ModelOrchestratorService,
)
from ai_karen_engine.core.model_runtime.model_download_control_service import (
    ModelDownloadControlService,
)


class _FakePublication:
    def __init__(
        self,
        repository: "FakeModelDownloadRepository",
        *,
        job_id: str,
        lease_token: str,
        install_path: str,
    ) -> None:
        self.repository = repository
        self.job_id = job_id
        self.lease_token = lease_token
        self.install_path = install_path

    async def complete(self, result_payload: Mapping[str, Any]) -> dict[str, Any]:
        completed = await self.repository.complete_job(
            job_id=self.job_id,
            lease_token=self.lease_token,
            result_payload=result_payload,
            install_path=self.install_path,
        )
        if completed is None:
            raise RuntimeError("fake publication ownership changed")
        return completed

    async def abort_for_retry(
        self,
        *,
        error: str,
        retry_base_seconds: int,
    ) -> dict[str, Any]:
        aborted = await self.repository.fail_or_retry(
            job_id=self.job_id,
            lease_token=self.lease_token,
            error=error,
            retry_base_seconds=retry_base_seconds,
        )
        if aborted is None:
            raise RuntimeError("fake publication ownership changed during abort")
        return aborted


class FakeModelDownloadRepository:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.valid_leases: set[tuple[str, str]] = set()
        self.import_calls = 0
        self.complete_calls = 0
        self.abort_calls = 0
        self.promotion_reservations = 0
        self.publication_guards = 0
        self.global_concurrency_limit: Optional[int] = None

    @staticmethod
    def _stamp(payload: Mapping[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        result = dict(payload)
        result.setdefault("created_at", now)
        result["updated_at"] = now
        return result

    async def initialize_global_concurrency_limit(self, default_limit: int) -> int:
        if self.global_concurrency_limit is None:
            self.global_concurrency_limit = default_limit
        return self.global_concurrency_limit

    async def get_global_concurrency_limit(self) -> int:
        if self.global_concurrency_limit is None:
            raise RuntimeError("not initialized")
        return self.global_concurrency_limit

    async def set_global_concurrency_limit(self, value: int) -> int:
        self.global_concurrency_limit = value
        return value

    async def create_job(self, payload: Mapping[str, Any], *, max_attempts: int, validate_target=None) -> dict[str, Any]:
        if validate_target is not None:
            validate_target()
        job = self._stamp(payload)
        job["max_attempts"] = max_attempts
        self.jobs[str(job["job_id"])] = job
        return dict(job)

    @asynccontextmanager
    async def library_configuration_guard(self):
        yield not any(row.get("status") in {
            "queued", "running", "promoting", "paused", "pause_requested",
        } for row in self.jobs.values())

    async def list_jobs(self, *, status: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        rows = list(self.jobs.values())
        if status:
            rows = [row for row in rows if row.get("status") == status]
        return [dict(row) for row in rows[:limit]]

    async def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        row = self.jobs.get(job_id)
        return dict(row) if row else None

    async def cancel_job(self, job_id: str) -> Optional[dict[str, Any]]:
        row = self.jobs.get(job_id)
        if row is None or row.get("status") in {"promoting", "completed", "failed", "cancelled"}:
            return None
        row.update(status="cancelled", cancel_requested=True, message="Cancelled by user")
        return self._stamp(row)

    async def pause_job(self, job_id: str) -> Optional[dict[str, Any]]:
        row = self.jobs.get(job_id)
        if row is None or row.get("status") in {
            "promoting",
            "completed",
            "failed",
            "cancelled",
            "paused",
            "pause_requested",
        }:
            return None
        row.update(
            status="pause_requested" if row.get("status") == "running" else "paused",
            pause_requested=True,
        )
        return self._stamp(row)

    async def resume_job(self, job_id: str) -> Optional[dict[str, Any]]:
        row = self.jobs.get(job_id)
        if row is None or row.get("status") not in {"paused", "pause_requested"}:
            return None
        row.update(status="queued", pause_requested=False)
        return self._stamp(row)

    async def claim_expired_promotion_for_recovery(self, **_: Any) -> Optional[dict[str, Any]]:
        return None

    async def claim_next(self, **_: Any) -> Optional[dict[str, Any]]:
        return None

    async def heartbeat(self, **_: Any) -> bool:
        return True

    async def lease_is_valid(self, *, job_id: str, lease_token: str) -> bool:
        if (job_id, lease_token) not in self.valid_leases:
            return False
        row = self.jobs.get(job_id)
        if row is None or row.get("status") != "running":
            return False
        row.update(status="promoting", message="Promoting staged artifacts")
        self.promotion_reservations += 1
        return True

    @asynccontextmanager
    async def publication_guard(
        self,
        *,
        job_id: str,
        lease_token: str,
        install_path: str,
    ) -> AsyncIterator[Optional[_FakePublication]]:
        self.publication_guards += 1
        row = self.jobs.get(job_id)
        if (
            (job_id, lease_token) not in self.valid_leases
            or row is None
            or row.get("status") != "promoting"
        ):
            yield None
            return
        yield _FakePublication(
            self,
            job_id=job_id,
            lease_token=lease_token,
            install_path=install_path,
        )

    async def complete_job(
        self,
        *,
        job_id: str,
        lease_token: str,
        result_payload: Mapping[str, Any],
        install_path: str,
    ) -> Optional[dict[str, Any]]:
        self.complete_calls += 1
        row = self.jobs.get(job_id)
        if (
            (job_id, lease_token) not in self.valid_leases
            or row is None
            or row.get("status") != "promoting"
        ):
            return None
        row.update(
            status="completed",
            progress=1.0,
            result=dict(result_payload),
            install_path=install_path,
        )
        self.valid_leases.discard((job_id, lease_token))
        return self._stamp(row)

    async def release_publication_for_recovery(self, **_: Any) -> bool:
        return True

    async def fail_or_retry(
        self,
        *,
        job_id: str,
        lease_token: str,
        error: str,
        retry_base_seconds: int,
    ) -> Optional[dict[str, Any]]:
        del retry_base_seconds
        self.abort_calls += 1
        row = self.jobs.get(job_id)
        if (
            (job_id, lease_token) not in self.valid_leases
            or row is None
            or row.get("status") not in {"running", "promoting", "pause_requested"}
        ):
            return None
        row.update(
            status="queued",
            error=error,
            message="Download failed; queued for retry",
        )
        self.valid_leases.discard((job_id, lease_token))
        return self._stamp(row)

    async def release_for_shutdown(self, **_: Any) -> bool:
        return True

    async def cleanup_finished_jobs(self, *, max_age_seconds: int) -> int:
        del max_age_seconds
        return 0

    async def import_legacy_jobs(
        self,
        jobs: Sequence[Mapping[str, Any]],
        *,
        max_attempts: int,
    ) -> int:
        self.import_calls += 1
        inserted = 0
        for source in jobs:
            job_id = str(source["job_id"])
            if job_id in self.jobs:
                continue
            row = dict(source)
            if row.get("status") == "running":
                row["status"] = "queued"
            elif row.get("status") == "pause_requested":
                row["status"] = "paused"
            row["max_attempts"] = max_attempts
            self.jobs[job_id] = self._stamp(row)
            inserted += 1
        return inserted


def _settings() -> ModelDownloadWorkerSettings:
    return ModelDownloadWorkerSettings(
        lease_seconds=30,
        heartbeat_seconds=5,
        poll_interval_seconds=0.01,
        max_attempts=3,
        retry_base_seconds=0,
        shutdown_grace_seconds=0,
    ).validate()


def _service(tmp_path: Path, repository: FakeModelDownloadRepository) -> ModelDownloadControlService:
    return ModelDownloadControlService(
        {
            "models_root": str(tmp_path / "models"),
            "runtime_registry_root": str(tmp_path / "runtime-registry"),
            "registry_path": str(tmp_path / "models" / "llm_registry.json"),
            "max_concurrent_downloads": 1,
        },
        repository=repository,
        worker_settings=_settings(),
    )


@pytest.mark.asyncio
async def test_jobs_are_repository_backed_without_process_local_lifecycle_authority(tmp_path: Path) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    # The lifecycle test is intentionally offline. Supply verified, ungated
    # repository metadata rather than bypassing the production consent gate.
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner",
            repository="test-model",
            storage_key="transformers",
            license=None,
            gated=False,
            revision="test-resolved-sha",
        )
    )

    job = await service.start_download(
        {
            "model_id": "test-owner/test-model",
            "channel_id": "core_runtime_transformers",
        },
        {"user_id": "test-user", "tenant_id": "test-tenant"},
    )

    assert "_jobs" not in service.__dict__
    assert "_tasks" not in service.__dict__
    assert repository.jobs[job["job_id"]]["status"] == "queued"
    listed = await service.list_jobs()
    fetched = await service.get_job(job["job_id"])
    assert [item["job_id"] for item in listed] == [job["job_id"]]
    assert fetched is not None and fetched["job_id"] == job["job_id"]


@pytest.mark.asyncio
async def test_global_concurrency_policy_is_repository_backed(tmp_path: Path) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)

    await service.initialize()
    assert await service.get_global_concurrency_limit() == 1

    updated = await service.update_policy({"max_concurrent_downloads": 2})

    assert updated["max_concurrent_downloads"] == 2
    assert repository.global_concurrency_limit == 2
    assert await service.get_policy() == updated


@pytest.mark.asyncio
async def test_legacy_json_cutover_is_imported_then_archived(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime-registry"
    runtime_root.mkdir(parents=True)
    legacy_path = runtime_root / "model_download_control.json"
    legacy_path.write_text(
        json.dumps(
            {
                "policy": {"max_concurrent_downloads": 1},
                "jobs": [
                    {
                        "job_id": "mdl-legacy",
                        "model_id": "test-owner/legacy-model",
                        "channel_id": "core_runtime_transformers",
                        "status": "running",
                        "progress": 0.5,
                        "message": "Downloading",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)

    await service.initialize()
    await service.initialize()

    assert repository.import_calls == 1
    assert repository.jobs["mdl-legacy"]["status"] == "queued"
    assert legacy_path.exists() is False
    assert service.legacy_archive_path.exists() is True
    assert service.policy_path.exists() is True


async def _fake_staged_download(
    orchestrator: ModelOrchestratorService,
    request: Any,
) -> DownloadResult:
    owner, repo = request.model_id.split("/", 1)
    path = (
        orchestrator.models_root
        / (request.storage_key or "transformers")
        / f"{owner}--{repo}"
        / (request.revision or "main")
    )
    path.mkdir(parents=True, exist_ok=True)
    (path / "weights.bin").write_bytes(b"durable-model")
    await orchestrator.replace_registry_entry(
        request.model_id,
        {
            "model_id": request.model_id,
            "owner": owner,
            "repository": repo,
            "storage_key": request.storage_key or "transformers",
            "revision": request.revision or "main",
            "install_path": str(path),
            "files": [{"path": "weights.bin", "size": 13}],
            "total_size": 13,
            "pinned": bool(request.pin),
            "last_modified": datetime.now(timezone.utc).isoformat(),
            "downloads": 0,
            "likes": None,
            "tags": [],
            "license": None,
            "description": None,
        },
    )
    return DownloadResult(
        model_id=request.model_id,
        install_path=str(path),
        total_size=13,
        files_downloaded=1,
        duration_seconds=0.01,
        status="success",
        error_message=None,
    )


@pytest.mark.asyncio
async def test_stale_lease_cannot_promote_staged_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    monkeypatch.setattr(ModelOrchestratorService, "download_model", _fake_staged_download)
    final_path = tmp_path / "models" / "transformers" / "test-owner--test-model" / "main"

    await service.execute_claimed_job(
        {
            "job_id": "mdl-stale",
            "lease_token": "00000000-0000-0000-0000-000000000001",
            "model_id": "test-owner/test-model",
            "revision": None,
            "channel_id": "core_runtime_transformers",
            "storage_key": "transformers",
            "install_path": str(final_path),
        }
    )

    assert final_path.exists() is False
    assert repository.promotion_reservations == 0
    assert repository.publication_guards == 0
    assert repository.complete_calls == 0


@pytest.mark.asyncio
async def test_promotion_reservation_fences_cancel_and_pause(tmp_path: Path) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    job_id = "mdl-promoting"
    token = "00000000-0000-0000-0000-000000000009"
    repository.jobs[job_id] = {
        "job_id": job_id,
        "model_id": "test-owner/test-model",
        "channel_id": "core_runtime_transformers",
        "status": "running",
    }
    repository.valid_leases.add((job_id, token))

    assert await repository.lease_is_valid(job_id=job_id, lease_token=token) is True
    assert repository.jobs[job_id]["status"] == "promoting"

    with pytest.raises(ModelOrchestratorError, match="cannot be cancelled"):
        await service.cancel_job(job_id)
    with pytest.raises(ModelOrchestratorError, match="cannot be paused"):
        await service.pause_job(job_id)

    assert repository.jobs[job_id]["status"] == "promoting"
    assert repository.jobs[job_id].get("cancel_requested") is not True
    assert repository.jobs[job_id].get("pause_requested") is not True


@pytest.mark.asyncio
async def test_registry_failure_restores_previous_install_and_requeues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    monkeypatch.setattr(ModelOrchestratorService, "download_model", _fake_staged_download)
    job_id = "mdl-registry-fail"
    token = "00000000-0000-0000-0000-000000000007"
    repository.valid_leases.add((job_id, token))
    repository.jobs[job_id] = {
        "job_id": job_id,
        "model_id": "test-owner/test-model",
        "status": "running",
    }
    final_path = tmp_path / "models" / "transformers" / "test-owner--test-model" / "main"
    final_path.mkdir(parents=True)
    (final_path / "weights.bin").write_bytes(b"previous-model")
    previous_entry = {
        "model_id": "test-owner/test-model",
        "install_path": str(final_path),
        "revision": "previous",
    }
    await service._orchestrator.replace_registry_entry("test-owner/test-model", previous_entry)

    async def fail_registry(model_id: str, entry: Optional[Mapping[str, Any]]) -> None:
        del model_id, entry
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(service._orchestrator, "replace_registry_entry", fail_registry)

    await service.execute_claimed_job(
        {
            "job_id": job_id,
            "lease_token": token,
            "model_id": "test-owner/test-model",
            "revision": None,
            "channel_id": "core_runtime_transformers",
            "storage_key": "transformers",
            "install_path": str(final_path),
        }
    )

    assert (final_path / "weights.bin").read_bytes() == b"previous-model"
    assert not list(final_path.parent.glob("main.previous-*"))
    assert repository.promotion_reservations == 1
    assert repository.publication_guards == 1
    assert repository.complete_calls == 0
    assert repository.abort_calls == 1
    assert repository.jobs[job_id]["status"] == "queued"


@pytest.mark.asyncio
async def test_valid_lease_publishes_and_completes_inside_repository_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    monkeypatch.setattr(ModelOrchestratorService, "download_model", _fake_staged_download)
    job_id = "mdl-valid"
    token = "00000000-0000-0000-0000-000000000002"
    repository.valid_leases.add((job_id, token))
    repository.jobs[job_id] = {
        "job_id": job_id,
        "model_id": "test-owner/test-model",
        "status": "running",
    }
    final_path = tmp_path / "models" / "transformers" / "test-owner--test-model" / "main"

    await service.execute_claimed_job(
        {
            "job_id": job_id,
            "lease_token": token,
            "model_id": "test-owner/test-model",
            "revision": None,
            "channel_id": "core_runtime_transformers",
            "storage_key": "transformers",
            "install_path": str(final_path),
        }
    )

    assert (final_path / "weights.bin").read_bytes() == b"durable-model"
    assert not (final_path / ".karen-publication.json").exists()
    assert not list(final_path.parent.glob("main.previous-*"))
    assert repository.promotion_reservations == 1
    assert repository.publication_guards == 1
    assert repository.complete_calls == 1
    assert repository.jobs[job_id]["status"] == "completed"


@pytest.mark.asyncio
async def test_validation_fails_closed_when_access_metadata_is_unavailable(
    tmp_path: Path,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    await service.update_policy({"require_license_acceptance": True})
    service._orchestrator.get_model_info = AsyncMock(
        side_effect=RuntimeError("metadata unavailable")
    )

    validation = await service.validate_download(
        model_id="test-owner/test-model",
        channel_id="core_runtime_transformers",
    )

    assert validation.allowed is False
    assert validation.license_required is False
    assert any(
        "could not be verified" in reason
        for reason in validation.blocking_reasons
    )


@pytest.mark.asyncio
async def test_start_download_pins_reviewed_sha_and_separates_install_slot(
    tmp_path: Path,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner",
            repository="test-model",
            storage_key="transformers",
            license=None,
            gated=False,
            revision="resolved-sha-123",
        )
    )

    job = await service.start_download(
        {
            "model_id": "test-owner/test-model",
            "revision": None,
            "validated_revision": "resolved-sha-123",
            "channel_id": "core_runtime_transformers",
        },
        {"user_id": "test-user", "tenant_id": "test-tenant"},
    )

    assert job["revision"] == "resolved-sha-123"
    assert Path(job["install_path"]).name == "resolved-sha-123"
    assert Path(job["install_path"]).name != "main"
    service._orchestrator.get_model_info.assert_awaited_once()
    call = service._orchestrator.get_model_info.await_args
    assert call.args[1] == "resolved-sha-123"
    assert call.kwargs["refresh_remote"] is True


@pytest.mark.asyncio
async def test_distinct_reviewed_revisions_never_share_publication_destination(
    tmp_path: Path,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelInfo

    async def verified_revision(_model_id, revision, **_kwargs):
        return ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner", repository="test-model",
            storage_key="transformers", license=None,
            gated=False, revision=revision,
        )

    service._orchestrator.get_model_info = AsyncMock(side_effect=verified_revision)
    user = {"user_id": "test-user", "tenant_id": "test-tenant"}
    requests = [
        {"model_id": "test-owner/test-model", "validated_revision": revision,
         "channel_id": "core_runtime_transformers"}
        for revision in ("approved-sha-a", "approved-sha-b")
    ]
    jobs = [await service.start_download(request, user) for request in requests]

    assert [job["revision"] for job in jobs] == [
        "approved-sha-a", "approved-sha-b",
    ]
    assert [Path(job["install_path"]).name for job in jobs] == [
        "approved-sha-a", "approved-sha-b",
    ]
    assert jobs[0]["install_path"] != jobs[1]["install_path"]
    assert Path(jobs[0]["install_path"]).parent == Path(jobs[1]["install_path"]).parent


@pytest.mark.asyncio
async def test_reviewed_sha_overrides_mutable_main_install_alias(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner", repository="test-model",
            storage_key="transformers", license=None, gated=False,
            revision="verified-sha",
        )
    )

    job = await service.start_download(
        {
            "model_id": "test-owner/test-model",
            "revision": "main",
            "validated_revision": "verified-sha",
            "channel_id": "core_runtime_transformers",
        },
        {"user_id": "test-user", "tenant_id": "test-tenant"},
    )

    assert job["revision"] == "verified-sha"
    assert Path(job["install_path"]).name == "verified-sha"


@pytest.mark.asyncio
async def test_model_publication_paths_reject_traversal_and_cross_model_symlinks(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    await service.initialize()
    channel = service._channels["core_runtime_transformers"]
    for model_id in (
        "owner/../../foreign", "owner/../foreign", "../repo",
        "owner/..", "owner/", "owner/repo/more",
    ):
        with pytest.raises(ModelOrchestratorError, match="Unsafe model identifier"):
            service._build_install_path(channel, model_id, "main")
    for revision in (
        "../foreign", "../../foreign", "/tmp/foreign", "main/../../other",
        r"main\\..\\other", "refs//escape", ".", "..",
    ):
        with pytest.raises(ModelOrchestratorError, match="Unsafe model revision"):
            service._build_install_path(channel, "owner/repo", revision)

    # Legitimate multi-part remote refs stay within this exact model's slot.
    safe = service._build_install_path(channel, "owner/repo", "refs/pr/8")
    assert safe.is_relative_to(tmp_path / "models")
    assert safe.parts[-3:] == ("refs", "pr", "8")

    base = tmp_path / "models" / channel.storage_key / "owner--repo"
    base.mkdir(parents=True)
    external = tmp_path / "foreign"
    external.mkdir()
    (base / "unsafe-link").symlink_to(external, target_is_directory=True)
    with pytest.raises(ModelOrchestratorError, match="escapes root"):
        service._build_install_path(
            channel, "owner/repo", "unsafe-link/model",
        )


@pytest.mark.asyncio
async def test_start_download_rejects_changed_reviewed_revision(
    tmp_path: Path,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner",
            repository="test-model",
            storage_key="transformers",
            license=None,
            gated=False,
            revision="different-sha",
        )
    )

    with pytest.raises(ModelOrchestratorError, match="revision changed"):
        await service.start_download(
            {
                "model_id": "test-owner/test-model",
                "validated_revision": "reviewed-sha",
                "channel_id": "core_runtime_transformers",
            },
            {"user_id": "test-user", "tenant_id": "test-tenant"},
        )


@pytest.mark.asyncio
async def test_reported_license_requires_acknowledgment_even_when_ungated(
    tmp_path: Path,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="test-owner/test-model",
            owner="test-owner",
            repository="test-model",
            storage_key="transformers",
            license="Apache-2.0",
            gated=False,
            revision="license-sha",
        )
    )

    blocked = await service.validate_download(
        model_id="test-owner/test-model",
        channel_id="core_runtime_transformers",
        accept_license=False,
    )
    allowed = await service.validate_download(
        model_id="test-owner/test-model",
        channel_id="core_runtime_transformers",
        accept_license=True,
    )

    assert blocked.license_required is True
    assert blocked.allowed is False
    assert "License acceptance is required" in blocked.blocking_reasons[0]
    assert allowed.license_required is True
    assert allowed.allowed is True


@pytest.mark.asyncio
async def test_recommendation_verification_failure_does_not_promote_curated_license(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    service._orchestrator.snapshot_registry_entry = AsyncMock(return_value=None)
    service._orchestrator.get_model_info = AsyncMock(
        side_effect=RuntimeError("metadata endpoint offline")
    )
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.model_download_control_service.load_model_download_recommendations",
        lambda: {"recommendations": [{
            "id": "spacy-english-core",
            "model_id": "spacy/en_core_web_sm",
            "label": "spaCy English Core",
            "tier": "essential",
            "channel_id": "core_spacy",
            "license": "MIT",
        }]},
    )

    result = await service.get_recommendations()
    item = result["recommendations"][0]
    assert item["license"] == "MIT"
    assert item["metadata_verified"] is False
    assert item["verification_state"] == "unavailable"
    assert item["resolved_revision"] is None
    assert "connectivity" in item["verification_error"]
    assert result["essential_ready"] is False


@pytest.mark.asyncio
async def test_recommendation_verified_metadata_overrides_curated_license(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    service._orchestrator.snapshot_registry_entry = AsyncMock(return_value=None)
    service._orchestrator.get_model_info = AsyncMock(return_value=ModelInfo(
        model_id="spacy/en_core_web_sm",
        owner="spacy",
        repository="en_core_web_sm",
        storage_key="spacy",
        license="MIT",
        gated=False,
        revision="0123456789abcdef0123456789abcdef01234567",
    ))
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.model_download_control_service.load_model_download_recommendations",
        lambda: {"recommendations": [{
            "id": "spacy-english-core",
            "model_id": "spacy/en_core_web_sm",
            "label": "spaCy English Core",
            "tier": "essential",
            "channel_id": "core_spacy",
            "license": "unknown",
        }]},
    )

    item = (await service.get_recommendations())["recommendations"][0]
    assert item["metadata_verified"] is True
    assert item["verification_state"] == "verified"
    assert item["verification_error"] is None
    assert item["license"] == "MIT"
    assert item["resolved_revision"] == "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.asyncio
async def test_spacy_download_validation_identifies_linguistic_runtime(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    service._orchestrator.get_model_info = AsyncMock(return_value=ModelInfo(
        model_id="spacy/en_core_web_sm",
        owner="spacy",
        repository="en_core_web_sm",
        storage_key="spacy",
        license="MIT",
        gated=False,
        revision="0123456789abcdef0123456789abcdef01234567",
    ))
    validation = await service.validate_download(
        model_id="spacy/en_core_web_sm",
        channel_id="core_spacy",
        accept_license=True,
    )
    assert validation.allowed is True
    assert validation.detected_runtime == "spacy"
    assert validation.storage_key == "spacy"
    assert Path(validation.install_path).parts[-2:] == ("spacy", "en_core_web_sm")
    service._orchestrator.get_model_info.assert_awaited_once()

def test_spacy_snapshot_rejects_missing_pipeline(tmp_path: Path) -> None:
    model_path = tmp_path / "downloaded"
    model_path.mkdir()
    (model_path / "README.md").write_text("not a model", encoding="utf-8")
    with pytest.raises(ModelOrchestratorError, match="loadable pipeline"):
        ModelOrchestratorService._verify_spacy_pipeline(model_path)


def test_spacy_snapshot_accepts_valid_nested_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock
    import sys
    model_path = tmp_path / "downloaded"
    nested = model_path / "package" / "model-version"
    nested.mkdir(parents=True)
    (nested / "config.cfg").write_text("[nlp]", encoding="utf-8")
    (nested / "meta.json").write_text("{}", encoding="utf-8")
    loader = Mock(return_value=Mock(pipe_names=["tok2vec", "ner"]))
    monkeypatch.setitem(sys.modules, "spacy", Mock(load=loader))
    ModelOrchestratorService._verify_spacy_pipeline(model_path)
    assert loader.call_count == 2
    assert loader.call_args_list[0].args == (nested,)
    assert loader.call_args_list[1].args == (model_path,)
    assert (model_path / "config.cfg").is_file()
    assert (model_path / "meta.json").is_file()


def test_spacy_snapshot_rejects_empty_component_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock
    import sys
    model_path = tmp_path / "downloaded"
    model_path.mkdir()
    (model_path / "config.cfg").write_text("[nlp]", encoding="utf-8")
    (model_path / "meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "spacy", Mock(load=Mock(return_value=Mock(pipe_names=[]))))
    with pytest.raises(ModelOrchestratorError, match="loadable pipeline"):
        ModelOrchestratorService._verify_spacy_pipeline(model_path)


def test_hf_cache_only_is_not_a_downloaded_model(tmp_path: Path) -> None:
    cache = tmp_path / ".cache" / "huggingface"
    cache.mkdir(parents=True)
    (cache / "download-state.json").write_text('{"cached":true}', encoding="utf-8")
    files, total = ModelOrchestratorService._walk_files(tmp_path)
    assert files == []
    assert total == 0
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    files, total = ModelOrchestratorService._walk_files(tmp_path)
    assert [file["path"] for file in files] == ["config.json"]
    assert total == 2


def test_spacy_nested_pipeline_replaces_packaging_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock
    import sys

    root = tmp_path / "snapshot"
    pipeline = root / "package" / "version"
    pipeline.mkdir(parents=True)
    (root / "meta.json").write_text('{"name":"packaging"}', encoding="utf-8")
    (pipeline / "meta.json").write_text('{"name":"pipeline"}', encoding="utf-8")
    (pipeline / "config.cfg").write_text("[nlp]", encoding="utf-8")
    (pipeline / "ner").mkdir()
    loader = Mock(return_value=Mock(pipe_names=["ner"]))
    monkeypatch.setitem(sys.modules, "spacy", Mock(load=loader))

    ModelOrchestratorService._verify_spacy_pipeline(root)

    assert (root / "meta.json").read_text(encoding="utf-8") == '{"name":"pipeline"}'
    assert (root / "config.cfg").is_file()
    assert (root / "ner").is_dir()
    assert loader.call_args_list[-1].args == (root,)


def test_downloaded_snapshot_rejects_symlink_file_before_publication(tmp_path: Path) -> None:
    root = tmp_path / "snapshot"
    root.mkdir()
    target = root / "config.cfg"
    target.write_text("[nlp]", encoding="utf-8")
    (root / "linked.cfg").symlink_to(target)
    with pytest.raises(ModelOrchestratorError, match="contains a symlink"):
        ModelOrchestratorService._reject_snapshot_symlinks(root)


def test_downloaded_snapshot_rejects_symlink_directory_before_publication(tmp_path: Path) -> None:
    root = tmp_path / "snapshot"
    root.mkdir()
    real = root / "components"
    real.mkdir()
    (root / "component-link").symlink_to(real, target_is_directory=True)
    with pytest.raises(ModelOrchestratorError, match="contains a symlink"):
        ModelOrchestratorService._reject_snapshot_symlinks(root)


def test_downloaded_snapshot_accepts_regular_artifacts(tmp_path: Path) -> None:
    root = tmp_path / "snapshot"
    root.mkdir()
    (root / "config.cfg").write_text("[nlp]", encoding="utf-8")
    ModelOrchestratorService._reject_snapshot_symlinks(root)


def test_downloaded_snapshot_rejects_unreadable_subtrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    root = tmp_path / "snapshot"
    root.mkdir()

    def broken_walk(path: Path, *, followlinks: bool, onerror: Any):
        assert followlinks is False
        onerror(PermissionError("unreadable component directory"))
        yield str(path), [], []

    monkeypatch.setattr(os, "walk", broken_walk)
    with pytest.raises(ModelOrchestratorError, match="could not be fully inspected"):
        ModelOrchestratorService._reject_snapshot_symlinks(root)

def test_downloaded_snapshot_rejects_symlink_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "config.cfg").write_text("[nlp]", encoding="utf-8")
    root = tmp_path / "snapshot"
    root.symlink_to(real, target_is_directory=True)
    with pytest.raises(ModelOrchestratorError, match="root is a symlink"):
        ModelOrchestratorService._reject_snapshot_symlinks(root)


@pytest.mark.asyncio
async def test_every_curated_recommended_model_queues_with_verified_license_and_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config.config_asset_loaders import load_model_download_recommendations

    configured = load_model_download_recommendations()["recommendations"]
    ids = {item["id"] for item in configured}
    assert {
        "spacy-english-core",
        "distilbert-semantic-encoder",
        "qwen3-lightweight-chat",
        "pocket-tts-english-18m-refl",
    } <= ids
    assert len(ids) == len(configured), "Curated model IDs must be unique"
    pocket = next(item for item in configured if item["id"] == "pocket-tts-english-18m-refl")
    spec = json.loads(
        Path("src/ai_karen_engine/extensions/plugins/pocket-tts/model_spec.json").read_text(
            encoding="utf-8"
        )
    )
    assert pocket["revision"] == spec["revision"]
    assert pocket["channel_id"] == spec["channel_id"] == "plugin_audio"
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    revision = "0123456789abcdef0123456789abcdef01234567"
    info_by_id = {
        item["model_id"]: ModelInfo(
            model_id=item["model_id"],
            owner=item["model_id"].split("/")[0],
            repository=item["model_id"].split("/")[1],
            storage_key="spacy" if item["channel_id"] == "core_spacy" else "transformers",
            license=item["license"],
            gated=False,
            revision=item.get("revision") or revision,
        )
        for item in configured
    }

    async def get_info(model_id: str, *args: object, **kwargs: object) -> ModelInfo:
        assert kwargs.get("refresh_remote") is True
        requested = kwargs.get("revision", args[0] if args else None)
        if model_id == pocket["model_id"]:
            assert requested == pocket["revision"]
        else:
            assert requested in (None, revision)
        return info_by_id[model_id]

    service._orchestrator.get_model_info = AsyncMock(side_effect=get_info)
    service._orchestrator.snapshot_registry_entry = AsyncMock(return_value=None)

    results = await service.get_recommendations()
    assert results["essential_installed"] == 0
    assert results["essential_total"] == 2
    for item in results["recommendations"]:
        assert item["metadata_verified"] is True
        expected_revision = info_by_id[item["model_id"]].revision
        assert item["resolved_revision"] == expected_revision
        job = await service.start_download(
            {
                "model_id": item["model_id"],
                "channel_id": item["channel_id"],
                "validated_revision": item["resolved_revision"],
                "accept_license": True,
                "include_patterns": item.get("include_patterns") or [],
            },
            {"user_id": "authorized-test-user", "tenant_id": "test-tenant"},
        )
        assert job["status"] == "queued"
        assert job["model_id"] == item["model_id"]
        assert job["revision"] == expected_revision
        assert job["license_accepted"] is True
        assert job["channel_id"] == item["channel_id"]
        assert job["requested_by"] == "authorized-test-user"
        assert job["include_patterns"] == (item.get("include_patterns") or None)

    assert len(repository.jobs) == len(configured)


@pytest.mark.asyncio
async def test_curated_pocket_pin_rejects_mismatched_remote_revision(
    tmp_path: Path,
) -> None:
    from ai_karen_engine.config.config_asset_loaders import load_model_download_recommendations

    curated = load_model_download_recommendations()["recommendations"]
    pocket = next(item for item in curated if item["id"] == "pocket-tts-english-18m-refl")
    service = _service(tmp_path, FakeModelDownloadRepository())

    async def get_info(model_id: str, *args: object, **kwargs: object) -> ModelInfo:
        if model_id != pocket["model_id"]:
            raise RuntimeError("Other recommendations are not installed in this test")
        assert kwargs.get("revision", args[0] if args else None) == pocket["revision"]
        return ModelInfo(
            model_id=model_id,
            owner="kyutai",
            repository="pocket-tts",
            storage_key="transformers",
            license="CC-BY-4.0",
            gated=True,
            revision="f" * 40,
        )

    service._orchestrator.get_model_info = AsyncMock(side_effect=get_info)
    service._orchestrator.snapshot_registry_entry = AsyncMock(return_value=None)
    recommendations = await service.get_recommendations()
    item = next(
        entry for entry in recommendations["recommendations"]
        if entry["id"] == pocket["id"]
    )
    assert item["metadata_verified"] is False
    assert item["verification_state"] == "unavailable"
    assert item["resolved_revision"] is None
    assert item["installed"] is False


@pytest.mark.asyncio
async def test_curated_recommended_model_does_not_queue_without_acknowledgement(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    service._orchestrator.get_model_info = AsyncMock(
        return_value=ModelInfo(
            model_id="spacy/en_core_web_sm",
            owner="spacy",
            repository="en_core_web_sm",
            storage_key="spacy",
            license="MIT",
            revision="0123456789abcdef0123456789abcdef01234567",
        )
    )
    with pytest.raises(ModelOrchestratorError, match="License acceptance is required"):
        await service.start_download(
            {
                "model_id": "spacy/en_core_web_sm",
                "channel_id": "core_spacy",
                "validated_revision": "0123456789abcdef0123456789abcdef01234567",
                "accept_license": False,
            },
            {"user_id": "authorized-test-user", "tenant_id": "test-tenant"},
        )


@pytest.mark.asyncio
async def test_recommended_model_ignores_empty_or_symlink_install_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    install_root = tmp_path / "empty-install"
    install_root.mkdir()
    service._orchestrator.snapshot_registry_entry = AsyncMock(
        return_value={"install_path": str(install_root)}
    )
    service._orchestrator.get_model_info = AsyncMock(return_value=ModelInfo(
        model_id="spacy/en_core_web_sm",
        owner="spacy",
        repository="en_core_web_sm",
        storage_key="spacy",
        license="MIT",
        revision="0123456789abcdef0123456789abcdef01234567",
    ))
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.model_download_control_service.load_model_download_recommendations",
        lambda: {"recommendations": [{
            "id": "spacy-english-core",
            "model_id": "spacy/en_core_web_sm",
            "tier": "essential",
            "channel_id": "core_spacy",
        }]},
    )
    result = await service.get_recommendations()
    assert result["essential_ready"] is False
    assert result["essential_installed"] == 0
    assert result["recommendations"][0]["installed"] is False

    (install_root / "config.cfg").write_text("[nlp]", encoding="utf-8")
    result = await service.get_recommendations()
    assert result["essential_installed"] == 1

    alias = tmp_path / "install-alias"
    alias.symlink_to(install_root, target_is_directory=True)
    service._orchestrator.snapshot_registry_entry = AsyncMock(
        return_value={"install_path": str(alias)}
    )
    result = await service.get_recommendations()
    assert result["essential_ready"] is False


@pytest.mark.asyncio
async def test_recommended_cache_only_directory_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    install_path = tmp_path / "installed"
    install_path.mkdir()
    (install_path / ".cache").mkdir()
    (install_path / ".cache" / "metadata.json").write_text("{}", encoding="utf-8")
    service._orchestrator.snapshot_registry_entry = AsyncMock(
        return_value={"install_path": str(install_path)}
    )
    service._orchestrator.get_model_info = AsyncMock(
        side_effect=RuntimeError("source unavailable")
    )
    monkeypatch.setattr(
        "ai_karen_engine.core.model_runtime.model_download_control_service.load_model_download_recommendations",
        lambda: {"recommendations": [{
            "id": "spacy-english-core",
            "model_id": "spacy/en_core_web_sm",
            "tier": "essential",
        }]},
    )
    result = await service.get_recommendations()
    assert result["essential_installed"] == 0
    assert result["essential_ready"] is False
    (install_path / "config.cfg").write_text("[nlp]", encoding="utf-8")
    result = await service.get_recommendations()
    assert result["essential_installed"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["hf_hub", "direct_https"])
async def test_transfer_method_changes_no_license_or_job_authority(
    tmp_path: Path, method: str,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    sha = "db04f0e653473e5c7333c69686ac92b7460b0c1d"
    service._orchestrator.get_model_info = AsyncMock(return_value=ModelInfo(
        model_id="kyutai/pocket-tts", owner="kyutai", repository="pocket-tts",
        storage_key="audio", license="CC-BY-4.0", gated=True, revision=sha,
    ))
    request = {
        "model_id": "kyutai/pocket-tts", "channel_id": "plugin_audio",
        "validated_revision": sha, "include_patterns": ["model.safetensors"],
        "accept_license": True, "download_method": method,
        "trust_remote_code": False,
    }
    job = await service.start_download(
        request, {"user_id": "admin-test", "tenant_id": "tenant-test"},
    )
    assert job["status"] == "queued"
    assert job["download_method"] == method
    assert job["license_accepted"] is True
    assert job["revision"] == sha
    assert job["channel_id"] == "plugin_audio"
    assert job["requested_by"] == "admin-test"
    assert job["tenant_id"] == "tenant-test"
    assert job["trust_remote_code"] is False
    assert repository.jobs[job["job_id"]]["download_method"] == method


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"download_method": "unsafe_shell"},
        {"download_method": "direct_https", "validated_revision": "main"},
        {"download_method": "direct_https", "include_patterns": []},
        {"download_method": "direct_https", "accept_license": False},
    ],
)
async def test_direct_transport_cannot_skip_review_or_source_license(
    tmp_path: Path, overrides: dict[str, object],
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    sha = "db04f0e653473e5c7333c69686ac92b7460b0c1d"
    service._orchestrator.get_model_info = AsyncMock(return_value=ModelInfo(
        model_id="kyutai/pocket-tts", owner="kyutai", repository="pocket-tts",
        storage_key="audio", license="CC-BY-4.0", gated=True, revision=sha,
    ))
    request: dict[str, object] = {
        "model_id": "kyutai/pocket-tts", "channel_id": "plugin_audio",
        "validated_revision": sha, "include_patterns": ["model.safetensors"],
        "accept_license": True, "download_method": "direct_https",
    }
    request.update(overrides)
    with pytest.raises(ModelOrchestratorError):
        await service.start_download(
            request, {"user_id": "admin-test", "tenant_id": "tenant-test"},
        )
    assert repository.jobs == {}


@pytest.mark.asyncio
async def test_model_library_root_write_failure_is_typed_and_preserves_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path, FakeModelDownloadRepository())
    original_root = service.models_root
    original_registry = service._orchestrator.registry_path
    target = tmp_path / "unwritable-model-library"
    target.mkdir()
    original_open = Path.open

    def fail_probe(path: Path, *args: Any, **kwargs: Any):
        if path.parent == target and path.name.startswith(".karen-write-test-"):
            raise PermissionError("fixture denies write")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_probe)
    with pytest.raises(ModelOrchestratorError) as error:
        await service.update_models_root(str(target))
    assert error.value.code == E_DISK
    assert service.models_root == original_root
    assert service._orchestrator.models_root == original_root
    assert service._orchestrator.registry_path == original_registry
    assert not list(target.glob(".karen-write-test-*"))

@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["allowed", "busy", "changed", "foreign_namespace"])
async def test_control_removal_validates_alias_and_rechecks_under_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    model_id = "test-owner/test-model"
    channel = service._channels["core_runtime_transformers"]
    path = service._build_install_path(
        channel, "foreign/other" if scenario == "foreign_namespace" else model_id,
        "refs/pr/8",
    )
    path.mkdir(parents=True)
    artifact = path / "weights.bin"
    artifact.write_bytes(b"weights")
    entry = {
        "model_id": model_id, "revision": "resolved-sha",
        "storage_key": channel.storage_key, "install_path": str(path),
    }
    await service._orchestrator.replace_registry_entry(model_id, entry)
    calls = []

    @asynccontextmanager
    async def guard(*, model_id: str, install_path: str):
        calls.append((model_id, install_path))
        if scenario == "changed":
            await service._orchestrator.replace_registry_entry(
                model_id, {**entry, "revision": "different-sha"},
            )
        yield scenario != "busy"

    monkeypatch.setattr(repository, "removal_guard", guard, raising=False)
    if scenario == "allowed":
        result = await service.remove_model(model_id=model_id)
        assert result.deleted_artifacts == [str(path)]
        assert not artifact.exists()
        assert await service._orchestrator.snapshot_registry_entry(model_id) is None
    else:
        with pytest.raises(ModelOrchestratorError) as captured:
            await service.remove_model(model_id=model_id)
        assert captured.value.code == ("E_INVALID" if scenario == "foreign_namespace" else "E_COMPAT")
        assert artifact.read_bytes() == b"weights"
        assert await service._orchestrator.snapshot_registry_entry(model_id) is not None
    assert calls == ([] if scenario == "foreign_namespace" else [(model_id, str(path))])

@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["detach", "destructive", "busy", "changed_type"])
async def test_removal_after_library_root_change_preserves_metadata_only_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    from ai_karen_engine.core.model_runtime import model_download_control_service as module

    repository = FakeModelDownloadRepository()
    service = _service(tmp_path, repository)
    model_id = "test-owner/test-model"
    channel = service._channels["core_runtime_transformers"]
    path = service._build_install_path(channel, model_id, "main")
    path.mkdir(parents=True)
    artifact = path / "weights.bin"
    artifact.write_bytes(b"weights")
    entry = {
        "model_id": model_id, "revision": "main",
        "storage_key": channel.storage_key, "install_path": str(path),
        "total_size": 1,
    }
    await service._orchestrator.replace_registry_entry(model_id, entry)
    # Root-change configuration is isolated to the temporary test fixture.
    monkeypatch.setattr(module, "update_config", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(service._discovery_service, "set_primary_root", lambda _root: None, raising=False)
    monkeypatch.setattr(service, "get_storage_settings", AsyncMock(return_value={}))
    await service.update_models_root(str(tmp_path / "new-models"))
    assert service.models_root != path
    calls = []

    @asynccontextmanager
    async def guard(*, model_id: str, install_path: str):
        calls.append((model_id, install_path))
        if scenario == "changed_type":
            await service._orchestrator.replace_registry_entry(
                model_id, {**entry, "total_size": True},
            )
        yield scenario != "busy"

    monkeypatch.setattr(repository, "removal_guard", guard, raising=False)
    if scenario == "detach":
        result = await service.remove_model(model_id=model_id, delete_files=False)
        assert result.deleted_artifacts == []
        assert await service._orchestrator.snapshot_registry_entry(model_id) is None
    else:
        with pytest.raises(ModelOrchestratorError) as captured:
            await service.remove_model(model_id=model_id, delete_files=scenario == "destructive")
        assert captured.value.code == ("E_INVALID" if scenario == "destructive" else "E_COMPAT")
        assert await service._orchestrator.snapshot_registry_entry(model_id) is not None
    assert artifact.read_bytes() == b"weights"
    assert calls == ([] if scenario == "destructive" else [(model_id, str(path))])

@pytest.mark.asyncio
async def test_model_library_settings_persistence_failure_does_not_project_new_root(tmp_path, monkeypatch):
    from ai_karen_engine.core.model_runtime import model_download_control_service as module

    service = _service(tmp_path, FakeModelDownloadRepository())
    original = service.models_root
    observed = []

    def fail(_update):
        assert service.models_root == original
        assert service._orchestrator.models_root == original
        raise OSError("settings write failed")

    monkeypatch.setattr(module, "update_config", fail)
    monkeypatch.setattr(service._discovery_service, "set_primary_root", observed.append)
    with pytest.raises(ModelOrchestratorError) as captured:
        await service.update_models_root(str(tmp_path / "other"))
    assert captured.value.code == E_DISK
    assert service.models_root == original
    assert service._orchestrator.models_root == original
    assert observed == []
    assert not list((tmp_path / "other").glob(".karen-write-test-*"))
