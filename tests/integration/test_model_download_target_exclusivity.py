from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import uuid
from typing import Any, Iterator
from datetime import datetime, timezone

import psycopg
import pytest

from ai_karen_engine.persistence.repositories.model_download_repository import (
    ModelDownloadRepository,
)


DATABASE_URL = os.environ.get("MODEL_DOWNLOAD_TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        not DATABASE_URL,
        reason="MODEL_DOWNLOAD_TEST_DATABASE_URL is required for PostgreSQL target-exclusivity proofs",
    ),
]


def _payload(job_id: str, install_path: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "model_id": "test-owner/shared-target",
        "revision": None,
        "channel_id": "core_runtime_transformers",
        "storage_key": "transformers",
        "progress": 0.0,
        "message": "Queued for download",
        "error": None,
        "result": None,
        "requested_by": "integration-test",
        "tenant_id": "integration-tenant",
        "trust_remote_code": False,
        "license_accepted": True,
        "include_patterns": None,
        "exclude_patterns": None,
        "pin": False,
        "force_redownload": False,
        "warnings": [],
        "detected_runtime": "vllm",
        "detected_modality": "text",
        "install_path": install_path,
    }


@pytest.fixture(autouse=True)
def reset_download_authority() -> Iterator[None]:
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute("TRUNCATE TABLE public.model_download_jobs, public.model_removal_operations, public.model_installation_references")
        connection.execute(
            """
            INSERT INTO public.model_download_runtime_settings (
                singleton, max_concurrent_downloads
            ) VALUES (true, 2)
            ON CONFLICT (singleton) DO UPDATE
            SET max_concurrent_downloads = EXCLUDED.max_concurrent_downloads
            """
        )

    try:
        yield
    finally:
        with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
            connection.execute("TRUNCATE TABLE public.model_removal_operations, public.model_installation_references")


async def test_concurrent_create_reuses_one_nonterminal_target_owner() -> None:
    install_path = "/tmp/models/transformers/test-owner--shared-target/main"
    first, second = await asyncio.gather(
        ModelDownloadRepository().create_job(
            _payload("mdl-create-a", install_path),
            max_attempts=3,
        ),
        ModelDownloadRepository().create_job(
            _payload("mdl-create-b", install_path),
            max_attempts=3,
        ),
    )

    assert first["job_id"] == second["job_id"]
    assert {bool(first.get("_target_reused")), bool(second.get("_target_reused"))} == {
        False,
        True,
    }

    jobs = await ModelDownloadRepository().list_jobs(limit=10)
    assert len(jobs) == 1
    assert jobs[0]["install_path"] == install_path


async def test_claim_cancels_legacy_queued_duplicate_and_uses_spare_slot_elsewhere() -> None:
    assert DATABASE_URL is not None
    duplicate_path = "/tmp/models/transformers/test-owner--duplicate/main"
    other_path = "/tmp/models/transformers/test-owner--other/main"
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, max_attempts, created_at, available_at
            ) VALUES
                (
                    'mdl-duplicate-old', 'test-owner/duplicate',
                    'core_runtime_transformers', 'transformers', 'queued', 'Queued',
                    %s, 3, now() - interval '2 minutes', now() - interval '2 minutes'
                ),
                (
                    'mdl-duplicate-new', 'test-owner/duplicate',
                    'core_runtime_transformers', 'transformers', 'queued', 'Queued',
                    %s, 3, now() - interval '1 minute', now() - interval '1 minute'
                ),
                (
                    'mdl-other', 'test-owner/other',
                    'core_runtime_transformers', 'transformers', 'queued', 'Queued',
                    %s, 3, now(), now()
                )
            """,
            (duplicate_path, duplicate_path, other_path),
        )

    repository = ModelDownloadRepository()
    first = await repository.claim_next(
        worker_id="worker-a",
        lease_seconds=30,
        retry_base_seconds=0,
    )
    second = await repository.claim_next(
        worker_id="worker-b",
        lease_seconds=30,
        retry_base_seconds=0,
    )

    assert first is not None and first["job_id"] == "mdl-duplicate-old"
    assert second is not None and second["job_id"] == "mdl-other"

    superseded = await repository.get_job("mdl-duplicate-new")
    assert superseded is not None
    assert superseded["status"] == "cancelled"
    assert superseded["cancel_requested"] is True
    assert superseded["lease_token"] is None


async def test_promotion_lock_allows_exactly_one_legacy_same_target_lease() -> None:
    assert DATABASE_URL is not None
    install_path = "/tmp/models/transformers/test-owner--promotion-race/main"
    token_a = str(uuid.uuid4())
    token_b = str(uuid.uuid4())
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, max_attempts, attempt_count, lease_owner, lease_token,
                lease_expires_at, heartbeat_at, started_at, created_at, available_at
            ) VALUES
                (
                    'mdl-promote-a', 'test-owner/promotion-race',
                    'core_runtime_transformers', 'transformers', 'running', 'Downloading',
                    %s, 3, 1, 'worker-a', %s::uuid,
                    now() + interval '30 seconds', now(), now(), now() - interval '2 seconds', now()
                ),
                (
                    'mdl-promote-b', 'test-owner/promotion-race',
                    'core_runtime_transformers', 'transformers', 'running', 'Downloading',
                    %s, 3, 1, 'worker-b', %s::uuid,
                    now() + interval '30 seconds', now(), now(), now() - interval '1 second', now()
                )
            """,
            (install_path, token_a, install_path, token_b),
        )

    first_result, second_result = await asyncio.gather(
        ModelDownloadRepository().lease_is_valid(
            job_id="mdl-promote-a",
            lease_token=token_a,
        ),
        ModelDownloadRepository().lease_is_valid(
            job_id="mdl-promote-b",
            lease_token=token_b,
        ),
    )

    assert sorted((first_result, second_result)) == [False, True]
    first = await ModelDownloadRepository().get_job("mdl-promote-a")
    second = await ModelDownloadRepository().get_job("mdl-promote-b")
    assert first is not None and second is not None
    assert {first["status"], second["status"]} == {"promoting", "cancelled"}

    loser = first if first["status"] == "cancelled" else second
    assert loser["cancel_requested"] is True
    assert loser["lease_token"] is None
    assert loser["completed_at"] is not None


async def test_completion_does_not_mutate_legacy_promoting_sibling() -> None:
    assert DATABASE_URL is not None
    install_path = "/tmp/models/transformers/test-owner--promotion-boundary/main"
    token_a = str(uuid.uuid4())
    token_b = str(uuid.uuid4())
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, max_attempts, attempt_count, lease_owner, lease_token,
                lease_expires_at, heartbeat_at, started_at, created_at, available_at
            ) VALUES
                (
                    'mdl-boundary-a', 'test-owner/promotion-boundary',
                    'core_runtime_transformers', 'transformers', 'promoting',
                    'Promoting staged artifacts', %s, 3, 1, 'worker-a', %s::uuid,
                    now() + interval '30 seconds', now(), now(), now() - interval '2 seconds', now()
                ),
                (
                    'mdl-boundary-b', 'test-owner/promotion-boundary',
                    'core_runtime_transformers', 'transformers', 'promoting',
                    'Promoting staged artifacts', %s, 3, 1, 'worker-b', %s::uuid,
                    now() + interval '30 seconds', now(), now(), now() - interval '1 second', now()
                )
            """,
            (install_path, token_a, install_path, token_b),
        )

    repository = ModelDownloadRepository()
    completed = await repository.complete_job(
        job_id="mdl-boundary-a",
        lease_token=token_a,
        result_payload={"artifact_path": install_path},
        install_path=install_path,
    )

    assert completed is not None
    assert completed["status"] == "completed"

    sibling = await repository.get_job("mdl-boundary-b")
    assert sibling is not None
    assert sibling["status"] == "promoting"
    assert sibling["cancel_requested"] is False
    assert str(sibling["lease_token"]) == token_b
    assert sibling["message"] == "Promoting staged artifacts"


async def test_publication_guard_rejects_lease_expired_while_waiting_for_target_lock() -> None:
    assert DATABASE_URL is not None
    install_path = "/tmp/models/transformers/test-owner--publication-wait/main"
    token = str(uuid.uuid4())
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, max_attempts, attempt_count, lease_owner, lease_token,
                lease_expires_at, heartbeat_at, started_at, created_at, available_at
            ) VALUES (
                'mdl-publication-wait', 'test-owner/publication-wait',
                'core_runtime_transformers', 'transformers', 'promoting',
                'Promoting staged artifacts', %s, 3, 1, 'worker-a', %s::uuid,
                now() + interval '1 second', now(), now(), now(), now()
            )
            """,
            (install_path, token),
        )

    blocker = psycopg.connect(DATABASE_URL)
    try:
        blocker.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (install_path,),
        )

        async def attempt_publication() -> bool:
            async with ModelDownloadRepository().publication_guard(
                job_id="mdl-publication-wait",
                lease_token=token,
                install_path=install_path,
            ) as publication:
                return publication is not None

        publication_task = asyncio.create_task(attempt_publication())
        await asyncio.sleep(1.2)
        assert publication_task.done() is False
        blocker.commit()
        assert await asyncio.wait_for(publication_task, timeout=2.0) is False
    finally:
        blocker.close()

    durable = await ModelDownloadRepository().get_job("mdl-publication-wait")
    assert durable is not None
    assert durable["status"] == "promoting"
    assert str(durable["lease_token"]) == token


async def test_publication_guard_denies_all_reclaim_authority_until_guard_releases() -> None:
    assert DATABASE_URL is not None
    install_path = "/tmp/models/transformers/test-owner--publication-guard/main"
    token = str(uuid.uuid4())
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, max_attempts, attempt_count, lease_owner, lease_token,
                lease_expires_at, heartbeat_at, started_at, created_at, available_at
            ) VALUES (
                'mdl-publication-guard', 'test-owner/publication-guard',
                'core_runtime_transformers', 'transformers', 'promoting',
                'Promoting staged artifacts', %s, 3, 1, 'worker-a', %s::uuid,
                now() + interval '1 second', now(), now(), now(), now()
            )
            """,
            (install_path, token),
        )

    repository = ModelDownloadRepository()
    async with repository.publication_guard(
        job_id="mdl-publication-guard",
        lease_token=token,
        install_path=install_path,
    ) as publication:
        assert publication is not None
        await asyncio.sleep(1.2)

        ordinary = await ModelDownloadRepository().claim_next(
            worker_id="ordinary-worker",
            lease_seconds=30,
            retry_base_seconds=0,
        )
        recovery = await ModelDownloadRepository().claim_expired_promotion_for_recovery(
            worker_id="recovery-worker",
            lease_seconds=30,
        )

        assert ordinary is None
        assert recovery is None
        durable_inside = await ModelDownloadRepository().get_job("mdl-publication-guard")
        assert durable_inside is not None
        assert durable_inside["status"] == "promoting"
        assert str(durable_inside["lease_token"]) == token

    recovered = await ModelDownloadRepository().claim_expired_promotion_for_recovery(
        worker_id="recovery-worker",
        lease_seconds=30,
    )
    assert recovered is not None
    assert recovered["job_id"] == "mdl-publication-guard"
    assert recovered["interrupted_lease_token"] == token
    assert str(recovered["lease_token"]) != token
    assert recovered["status"] == "promoting"


async def test_busy_target_other_tenant_fails_closed_without_job_disclosure() -> None:
    path = "/tmp/models/transformers/owner--cross-tenant/main"
    first = await ModelDownloadRepository().create_job(
        _payload("mdl-tenant-a", path), max_attempts=3
    )
    assert first["_target_reused"] is False
    foreign = _payload("mdl-tenant-b", path)
    foreign["tenant_id"] = "another-tenant"
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await ModelDownloadRepository().create_job(foreign, max_attempts=3)
    jobs = await ModelDownloadRepository().list_owned_jobs(
        tenant_id="another-tenant", user_id="integration-test"
    )
    assert jobs == []


async def test_owned_jobs_are_scoped_before_limit_and_redacted() -> None:
    repository = ModelDownloadRepository()
    for index, (tenant, owner) in enumerate([
        ("tenant-a", "user-a"), ("tenant-b", "user-a"),
        ("tenant-a", "user-b"), ("tenant-a", "user-a"),
    ]):
        payload = _payload(f"mdl-owner-{index}", f"/tmp/models/owner-{index}")
        payload["tenant_id"] = tenant
        payload["requested_by"] = owner
        await repository.create_job(payload, max_attempts=3)
    jobs = await repository.list_owned_jobs(
        tenant_id="tenant-a", user_id="user-a", limit=1
    )
    assert len(jobs) == 1
    assert jobs[0]["job_id"] == "mdl-owner-3"
    assert "install_path" not in jobs[0]
    assert "requested_by" not in jobs[0]
    assert "lease_token" not in jobs[0]
    with pytest.raises(PermissionError):
        await repository.list_owned_jobs(tenant_id="default", user_id="user-a")


async def test_legacy_job_is_not_inferred_owned() -> None:
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute("""
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, status, requested_by
            ) VALUES ('mdl-legacy-unowned', 'org/legacy', 'core_runtime_transformers',
                      'queued', 'user-a')
        """)
    assert await ModelDownloadRepository().list_owned_jobs(
        tenant_id="tenant-a", user_id="user-a"
    ) == []


async def test_owned_single_job_lookup_isolated_by_tenant_and_user() -> None:
    repository = ModelDownloadRepository()
    await repository.create_job(
        _payload("mdl-owned-one", "/tmp/models/owned-one"), max_attempts=3
    )
    owned = await repository.get_owned_job(
        job_id="mdl-owned-one", tenant_id="integration-tenant",
        user_id="integration-test",
    )
    assert owned is not None
    assert owned["job_id"] == "mdl-owned-one"
    assert "install_path" not in owned
    assert "lease_token" not in owned
    assert await repository.get_owned_job(
        job_id="mdl-owned-one", tenant_id="foreign-tenant",
        user_id="integration-test",
    ) is None
    assert await repository.get_owned_job(
        job_id="mdl-owned-one", tenant_id="integration-tenant",
        user_id="foreign-user",
    ) is None
    with pytest.raises(PermissionError):
        await repository.get_owned_job(
            job_id="mdl-owned-one", tenant_id="default",
            user_id="integration-test",
        )


async def test_distinct_install_targets_serialize_shared_registry_publication(tmp_path) -> None:
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorService

    assert DATABASE_URL is not None
    model_ids = ("test-owner/shared-ledger-a", "test-owner/shared-ledger-b")
    job_ids = ("mdl-shared-ledger-a", "mdl-shared-ledger-b")
    tokens = (str(uuid.uuid4()), str(uuid.uuid4()))
    targets = tuple(str(tmp_path / model_id.replace("/", "--")) for model_id in model_ids)
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        for job_id, model_id, token, target in zip(job_ids, model_ids, tokens, targets):
            connection.execute(
                """
                INSERT INTO public.model_download_jobs (
                    job_id, model_id, channel_id, storage_key, status, message,
                    install_path, max_attempts, attempt_count, lease_owner, lease_token,
                    lease_expires_at, heartbeat_at, started_at, created_at, available_at
                ) VALUES (
                    %s, %s, 'core_runtime_transformers', 'transformers', 'promoting',
                    'Promoting staged artifacts', %s, 3, 1, 'worker', %s::uuid,
                    clock_timestamp() + interval '30 seconds',
                    now(), now(), now(), now()
                )
                """,
                (job_id, model_id, target, token),
            )

    config = {"models_root": str(tmp_path), "registry_path": str(tmp_path / "installations.json")}
    first = ModelOrchestratorService(config)
    second = ModelOrchestratorService(config)
    started = asyncio.Event()
    entered = asyncio.Event()

    def entry(index):
        return {"model_id": model_ids[index], "revision": "fixture",
                "storage_key": "transformers", "install_path": targets[index]}

    async def publish_second():
        started.set()
        async with ModelDownloadRepository().publication_guard(
            job_id=job_ids[1], lease_token=tokens[1], install_path=targets[1],
        ) as publication:
            assert publication is not None
            entered.set()
            assert await second.snapshot_registry_entry(model_ids[0]) == entry(0)
            await second.replace_registry_entry(model_ids[1], entry(1))
            await publication.complete({"install_path": targets[1]})

    task = None
    try:
        async with ModelDownloadRepository().publication_guard(
            job_id=job_ids[0], lease_token=tokens[0], install_path=targets[0],
        ) as publication:
            assert publication is not None
            task = asyncio.create_task(publish_second())
            await asyncio.wait_for(started.wait(), timeout=5)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(entered.wait(), timeout=0.25)
            await first.replace_registry_entry(model_ids[0], entry(0))
            await publication.complete({"install_path": targets[0]})
        await asyncio.wait_for(task, timeout=10)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    restarted = ModelOrchestratorService(config)
    for index in range(2):
        assert await restarted.snapshot_registry_entry(model_ids[index]) == entry(index)
        row = await ModelDownloadRepository().get_job(job_ids[index])
        assert row is not None and row["status"] == "completed"

async def test_removal_guard_rejects_nonterminal_target_and_blocks_new_same_target() -> None:
    repository = ModelDownloadRepository()
    target = "/tmp/models/transformers/test-owner--shared-target/main"
    model_id = "test-owner/shared-target"
    job = await repository.create_job(_payload("mdl-removal-existing", target), max_attempts=3)
    async with repository.removal_guard(model_id=model_id, install_path=target) as available:
        assert not available
    await repository.cancel_job(job["job_id"])

    started = asyncio.Event()

    async def create_again():
        started.set()
        return await ModelDownloadRepository().create_job(
            _payload("mdl-removal-next", target), max_attempts=3,
        )

    task = None
    try:
        async with repository.removal_guard(model_id=model_id, install_path=target) as available:
            assert available
            task = asyncio.create_task(create_again())
            await asyncio.wait_for(started.wait(), timeout=5)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.25)
        row = await asyncio.wait_for(task, timeout=10)
        assert row["job_id"] == "mdl-removal-next"
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

@pytest.mark.parametrize("admission", ["revision_alias", "nested_target", "legacy_import"])
async def test_removal_fences_distinct_target_and_legacy_job_admission(admission: str) -> None:
    repository = ModelDownloadRepository()
    model_id = "test-owner/shared-target"
    target = "/tmp/models/transformers/test-owner--shared-target/main"
    alternate = (
        target + "/nested"
        if admission == "nested_target"
        else "/tmp/models/transformers/test-owner--shared-target/alternate"
    )
    job_id = "mdl-removal-admission-" + admission
    payload = _payload(job_id, alternate)
    if admission == "nested_target":
        # Exercise path overlap even when the model identity differs.
        payload["model_id"] = "test-owner/other"
    started = asyncio.Event()

    async def admit():
        started.set()
        other = ModelDownloadRepository()
        if admission == "legacy_import":
            return await other.import_legacy_jobs([payload], max_attempts=3)
        return await other.create_job(payload, max_attempts=3)

    task = None
    try:
        async with repository.removal_guard(model_id=model_id, install_path=target) as available:
            assert available
            task = asyncio.create_task(admit())
            await asyncio.wait_for(started.wait(), timeout=5)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.25)
            assert await repository.get_job(job_id) is None
        await asyncio.wait_for(task, timeout=10)
        row = await repository.get_job(job_id)
        assert row is not None
        assert row["status"] == "queued"
        assert row["install_path"] == alternate

        # After admission commits, the reverse order must deny removal.
        async with repository.removal_guard(model_id=model_id, install_path=target) as available:
            assert not available
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

@pytest.mark.parametrize("timestamp", [
    "2026-10-01T10:30:00+03:00",
    "2026-10-01T07:30:00Z",
    "2026-10-01T07:30:00",
    datetime(2026, 10, 1, 7, 30, tzinfo=timezone.utc),
])
async def test_legacy_import_preserves_timestamp_instant_and_replay(timestamp: Any) -> None:
    repository = ModelDownloadRepository()
    payload = _payload("mdl-legacy-timestamp", "/tmp/models/legacy-timestamp")
    payload.update(status="completed", created_at=timestamp, updated_at=timestamp)
    assert await repository.import_legacy_jobs([payload], max_attempts=3) == 1
    row = await repository.get_job(payload["job_id"])
    expected = datetime(2026, 10, 1, 7, 30, tzinfo=timezone.utc)
    assert row is not None
    assert row["created_at"] == expected
    assert row["updated_at"] == expected
    assert row["completed_at"] == expected
    assert row["status"] == "completed"
    assert await repository.import_legacy_jobs([payload], max_attempts=3) == 0


async def test_invalid_legacy_timestamp_rolls_back_import_batch() -> None:
    repository = ModelDownloadRepository()
    valid = _payload("mdl-valid-legacy", "/tmp/models/valid-legacy")
    invalid = _payload("mdl-invalid-legacy", "/tmp/models/invalid-legacy")
    invalid["updated_at"] = "not-a-timestamp"
    with pytest.raises(ValueError, match="Invalid legacy model download timestamp"):
        await repository.import_legacy_jobs([valid, invalid], max_attempts=3)
    assert await repository.get_job(valid["job_id"]) is None
    assert await repository.get_job(invalid["job_id"]) is None

def _removal_intent() -> dict[str, Any]:
    model_id = "test-owner/shared-target"
    install_path = "/tmp/models/transformers/test-owner--shared-target/main"
    return {
        "operation_id": str(uuid.uuid4()),
        "actor_id": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "model_id": model_id,
        "install_path": install_path,
        "delete_files": True,
        "prior_registry_entry": {
            "model_id": model_id, "install_path": install_path,
            "storage_key": "transformers", "revision": "resolved",
        },
    }


async def test_removal_intent_commits_and_replays_across_repository_instances() -> None:
    intent = _removal_intent()
    first = await ModelDownloadRepository().prepare_removal_intent(**intent)
    replay = await ModelDownloadRepository().prepare_removal_intent(**intent)
    assert first == replay
    assert first["state"] == "prepared"
    assert first["prior_registry_entry"] == intent["prior_registry_entry"]
    assert str(first["operation_id"]) == intent["operation_id"]
    assert str(first["actor_id"]) == intent["actor_id"]
    assert str(first["tenant_id"]) == intent["tenant_id"]
    # Persisted reservation, not a held transaction, prevents new operations.
    async with ModelDownloadRepository().removal_guard(
        model_id=intent["model_id"], install_path=intent["install_path"],
    ) as available:
        assert not available


@pytest.mark.parametrize("changed", ["actor_id", "tenant_id", "delete_files", "prior_registry_entry"])
async def test_removal_intent_replay_rejects_changed_identity_or_evidence(changed: str) -> None:
    intent = _removal_intent()
    repository = ModelDownloadRepository()
    first = await repository.prepare_removal_intent(**intent)
    changed_intent = dict(intent)
    if changed in ("actor_id", "tenant_id"):
        changed_intent[changed] = str(uuid.uuid4())
    elif changed == "delete_files":
        changed_intent[changed] = False
    else:
        changed_intent[changed] = {**intent[changed], "revision": "changed"}
    with pytest.raises(PermissionError, match="model_removal_intent_unavailable"):
        await ModelDownloadRepository().prepare_removal_intent(**changed_intent)
    assert await repository.prepare_removal_intent(**intent) == first


@pytest.mark.parametrize("admission", ["same_model", "nested", "ancestor", "legacy"])
async def test_committed_removal_intent_blocks_conflicting_admissions(admission: str) -> None:
    intent = _removal_intent()
    await ModelDownloadRepository().prepare_removal_intent(**intent)
    target = intent["install_path"]
    if admission == "nested":
        target += "/child"
    elif admission == "ancestor":
        target = target.rsplit("/", 1)[0]
    else:
        target += "-alternate"
    payload = _payload("mdl-removal-reservation", target)
    if admission in ("nested", "ancestor"):
        payload["model_id"] = "other-owner/other-model"
    repository = ModelDownloadRepository()
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        if admission == "legacy":
            await repository.import_legacy_jobs([payload], max_attempts=3)
        else:
            await repository.create_job(payload, max_attempts=3)
    assert await repository.get_job(payload["job_id"]) is None
    independent = _payload("mdl-unrelated", "/tmp/models/unrelated")
    independent["model_id"] = "other-owner/unrelated"
    assert (await repository.create_job(independent, max_attempts=3))["job_id"] == "mdl-unrelated"


async def test_removal_intent_rejects_outstanding_download_and_competing_operation() -> None:
    intent = _removal_intent()
    repository = ModelDownloadRepository()
    job = await repository.create_job(
        _payload("mdl-pending-before-removal", intent["install_path"]), max_attempts=3,
    )
    with pytest.raises(PermissionError, match="model_removal_target_unavailable"):
        await repository.prepare_removal_intent(**intent)
    await repository.cancel_job(job["job_id"])
    await repository.prepare_removal_intent(**intent)
    competitor = {**intent, "operation_id": str(uuid.uuid4())}
    with pytest.raises(PermissionError, match="model_removal_target_unavailable"):
        await ModelDownloadRepository().prepare_removal_intent(**competitor)


async def test_removal_intent_blocks_legacy_promotion_even_with_live_lease() -> None:
    intent = _removal_intent()
    await ModelDownloadRepository().prepare_removal_intent(**intent)
    token = str(uuid.uuid4())
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        # A non-cooperating historical writer cannot gain publication authority.
        connection.execute("""
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, lease_owner, lease_token, lease_expires_at
            ) VALUES (
                'mdl-legacy-promotion', %s, 'core_runtime_transformers',
                'transformers', 'promoting', 'fixture', %s, 'fixture', %s::uuid,
                clock_timestamp() + interval '30 seconds'
            )
        """, (intent["model_id"], intent["install_path"], token))
    async with ModelDownloadRepository().publication_guard(
        job_id="mdl-legacy-promotion", lease_token=token,
        install_path=intent["install_path"],
    ) as publication:
        assert publication is None


async def test_removal_intent_schema_is_server_owned_and_not_download_cleanup() -> None:
    intent = _removal_intent()
    repository = ModelDownloadRepository()
    first = await repository.prepare_removal_intent(**intent)
    await repository.cleanup_finished_jobs(max_age_seconds=0)
    assert await repository.prepare_removal_intent(**intent) == first
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        assert connection.execute("""
            SELECT relrowsecurity FROM pg_class
            WHERE oid = 'public.model_removal_operations'::regclass
        """).fetchone() == (True,)
        for role in ("anon", "authenticated"):
            if connection.execute("SELECT to_regrole(%s)", (role,)).fetchone()[0] is not None:
                assert connection.execute(
                    "SELECT has_table_privilege(%s, 'public.model_removal_operations', 'SELECT, INSERT, UPDATE, DELETE')",
                    (role,),
                ).fetchone() == (False,)

@pytest.mark.parametrize("original,changed", [
    ({"count": 1}, {"count": True}),
    ({"pinned": False}, {"pinned": 0}),
    ({"nested": [False, {"count": 1}]}, {"nested": [0, {"count": True}]}),
])
async def test_removal_intent_replay_distinguishes_json_booleans_and_numbers(
    original: dict[str, Any], changed: dict[str, Any],
) -> None:
    intent = _removal_intent()
    intent["prior_registry_entry"].update(original)
    repository = ModelDownloadRepository()
    first = await repository.prepare_removal_intent(**intent)
    altered = {
        **intent,
        "prior_registry_entry": {**intent["prior_registry_entry"], **changed},
    }
    with pytest.raises(PermissionError, match="model_removal_intent_unavailable"):
        await ModelDownloadRepository().prepare_removal_intent(**altered)
    assert await repository.prepare_removal_intent(**intent) == first
    assert "receipt_matches" not in first

async def test_removal_recovery_milestones_preserve_exclusion(tmp_path) -> None:
    from ai_karen_engine.core.model_runtime.model_download_control_service import ModelDownloadControlService

    repository = ModelDownloadRepository()
    config = {"models_root": str(tmp_path / "models"),
              "registry_path": str(tmp_path / "installations.json"),
              "runtime_registry_root": str(tmp_path / "runtime")}
    service = ModelDownloadControlService(config, repository=repository)
    intent = _removal_intent()
    channel = service._channels["core_runtime_transformers"]
    source = service._build_install_path(channel, intent["model_id"], "main")
    source.mkdir(parents=True)
    (source / "weights.bin").write_bytes(b"original")
    intent["install_path"] = str(source)
    intent["prior_registry_entry"]["install_path"] = str(source)
    await service._orchestrator.replace_registry_entry(intent["model_id"], intent["prior_registry_entry"])
    await repository.prepare_removal_intent(**intent)
    identity = {key: intent[key] for key in ("operation_id", "actor_id", "tenant_id")}
    assert await service._reconcile_removal_operation(**identity) == "quarantined"
    assert not source.exists()
    assert await service._orchestrator.snapshot_registry_entry(intent["model_id"]) is None
    restarted = ModelDownloadControlService(config, repository=ModelDownloadRepository())
    assert await restarted._reconcile_removal_operation(**identity) == "quarantined"
    assert await restarted._reconcile_removal_operation(**identity, request_restore=True) == "restore_requested"
    assert not source.exists()
    assert (await repository.prepare_removal_intent(**intent))["state"] == "restore_requested"
    assert await restarted._reconcile_removal_operation(**identity) == "restored"
    assert (source / "weights.bin").read_bytes() == b"original"
    assert await restarted._orchestrator.snapshot_registry_entry(intent["model_id"]) == intent["prior_registry_entry"]
    assert await restarted._reconcile_removal_operation(**identity) == "restored"
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await repository.create_job(_payload("mdl-restored-still-held", str(source)), max_attempts=3)


async def test_removal_recovery_replays_after_registry_detach_failure(tmp_path, monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime.model_download_control_service import ModelDownloadControlService

    repository = ModelDownloadRepository()
    config = {"models_root": str(tmp_path / "models"),
              "registry_path": str(tmp_path / "installations.json"),
              "runtime_registry_root": str(tmp_path / "runtime")}
    service = ModelDownloadControlService(config, repository=repository)
    intent = _removal_intent()
    source = service._build_install_path(
        service._channels["core_runtime_transformers"], intent["model_id"], "main",
    )
    source.mkdir(parents=True)
    (source / "weights.bin").write_bytes(b"original")
    intent["install_path"] = str(source)
    intent["prior_registry_entry"]["install_path"] = str(source)
    await service._orchestrator.replace_registry_entry(intent["model_id"], intent["prior_registry_entry"])
    await repository.prepare_removal_intent(**intent)
    identity = {key: intent[key] for key in ("operation_id", "actor_id", "tenant_id")}
    original = service._orchestrator.replace_registry_entry

    async def interrupted(model_id, entry):
        await original(model_id, entry)
        raise RuntimeError("injected failure after registry detachment")

    monkeypatch.setattr(service._orchestrator, "replace_registry_entry", interrupted)
    with pytest.raises(RuntimeError, match="injected failure"):
        await service._reconcile_removal_operation(**identity)
    assert not source.exists()
    assert (await repository.prepare_removal_intent(**intent))["state"] == "prepared"
    restarted = ModelDownloadControlService(config, repository=ModelDownloadRepository())
    assert await restarted._reconcile_removal_operation(**identity) == "quarantined"
    assert await restarted._reconcile_removal_operation(**identity, request_restore=True) == "restore_requested"
    assert await restarted._reconcile_removal_operation(**identity) == "restored"
    assert (source / "weights.bin").read_bytes() == b"original"


async def test_removal_recovery_guard_binds_actor_and_rejects_illegal_transition() -> None:
    repository = ModelDownloadRepository()
    intent = _removal_intent()
    await repository.prepare_removal_intent(**intent)
    identity = {key: intent[key] for key in ("operation_id", "actor_id", "tenant_id")}
    async with repository.removal_recovery_guard(
        **{**identity, "actor_id": str(uuid.uuid4())},
    ) as recovery:
        assert recovery is None
    async with repository.removal_recovery_guard(**identity) as recovery:
        assert recovery is not None
        with pytest.raises(ValueError, match="Invalid removal recovery transition"):
            await recovery.advance("restored")
    with pytest.raises(ValueError, match="Invalid removal recovery transition"):
        await recovery.advance("quarantined")
    assert (await repository.prepare_removal_intent(**intent))["state"] == "prepared"


async def test_removal_transition_database_rejects_identity_mutation_and_state_skip() -> None:
    intent = _removal_intent()
    await ModelDownloadRepository().prepare_removal_intent(**intent)
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute("""
                UPDATE public.model_removal_operations SET state = 'restored'
                WHERE operation_id = %s::uuid
            """, (intent["operation_id"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute("""
                UPDATE public.model_removal_operations SET state = 'quarantined', model_id = 'other/model'
                WHERE operation_id = %s::uuid
            """, (intent["operation_id"],))
    assert (await ModelDownloadRepository().prepare_removal_intent(**intent))["state"] == "prepared"

# Kill an independent process at a real SQL/filesystem boundary. Unlike
# throwing an exception in the parent, SIGKILL cannot execute its context
# manager cleanup. PostgreSQL must retire the connection and transaction.
_REMOVAL_CRASH_CHILD = """
import asyncio
import json
import os
import signal
import sys

from ai_karen_engine.core.model_runtime.model_download_control_service import (
    ModelDownloadControlService,
)
from ai_karen_engine.persistence.repositories.model_download_repository import (
    ModelDownloadRepository, _ModelRemovalRecovery,
)

config, identity, phase, boundary, expected = json.loads(sys.argv[1])

def terminate():
    print("REMOVAL_CRASH_BOUNDARY_REACHED", flush=True)
    os.kill(os.getpid(), signal.SIGKILL)

async def main():
    if boundary == "before_commit":
        original = _ModelRemovalRecovery.advance

        async def interrupt(self, state):
            row = await original(self, state)
            assert row["state"] == expected
            terminate()

        _ModelRemovalRecovery.advance = interrupt

    service = ModelDownloadControlService(config, repository=ModelDownloadRepository())
    result = await service._reconcile_removal_operation(
        **identity, request_restore=phase == "request_restore",
    )
    assert result == expected
    assert boundary == "after_commit"
    terminate()

asyncio.run(main())
"""


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL process-death proof requires POSIX")
@pytest.mark.parametrize("phase", ["quarantine", "request_restore", "restore"])
@pytest.mark.parametrize("boundary", ["before_commit", "after_commit"])
async def test_removal_recovery_survives_process_death(
    tmp_path, phase: str, boundary: str,
) -> None:
    from ai_karen_engine.core.model_runtime.model_download_control_service import ModelDownloadControlService

    assert DATABASE_URL is not None
    repository = ModelDownloadRepository()
    config = {
        "models_root": str(tmp_path / "models"),
        "registry_path": str(tmp_path / "installations.json"),
        "runtime_registry_root": str(tmp_path / "runtime"),
    }
    service = ModelDownloadControlService(config, repository=repository)
    intent = _removal_intent()
    source = service._build_install_path(
        service._channels["core_runtime_transformers"], intent["model_id"], "main",
    )
    source.mkdir(parents=True)
    (source / "weights.bin").write_bytes(b"original")
    intent["install_path"] = str(source)
    intent["prior_registry_entry"]["install_path"] = str(source)
    await service._orchestrator.replace_registry_entry(
        intent["model_id"], intent["prior_registry_entry"],
    )
    unrelated_id = "other-owner/unrelated"
    unrelated = {
        "model_id": unrelated_id,
        "storage_key": "transformers",
        "install_path": str(tmp_path / "models" / "unrelated"),
        "revision": "unchanged",
    }
    await service._orchestrator.replace_registry_entry(unrelated_id, unrelated)
    await repository.prepare_removal_intent(**intent)
    identity = {key: intent[key] for key in ("operation_id", "actor_id", "tenant_id")}
    if phase in ("request_restore", "restore"):
        assert await service._reconcile_removal_operation(**identity) == "quarantined"
    if phase == "restore":
        assert await service._reconcile_removal_operation(
            **identity, request_restore=True,
        ) == "restore_requested"

    previous, expected = {
        "quarantine": ("prepared", "quarantined"),
        "request_restore": ("quarantined", "restore_requested"),
        "restore": ("restore_requested", "restored"),
    }[phase]
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _REMOVAL_CRASH_CHILD,
        json.dumps([config, identity, phase, boundary, expected]),
        env={**os.environ, "DATABASE_URL": DATABASE_URL},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == -signal.SIGKILL, stderr.decode(errors="replace")[-4000:]
    assert b"REMOVAL_CRASH_BOUNDARY_REACHED" in stdout

    # A separate repository must acquire the original database fence after
    # process death. Before-commit SQL is rolled back; after-commit SQL survives.
    restarted_repository = ModelDownloadRepository()
    durable = await asyncio.wait_for(
        restarted_repository.prepare_removal_intent(**intent), timeout=15,
    )
    assert durable["state"] == (previous if boundary == "before_commit" else expected)
    restarted = ModelDownloadControlService(config, repository=restarted_repository)
    current = await restarted._orchestrator.snapshot_registry_entry(intent["model_id"])
    quarantine = source.parent / (
        ".karen-removal-" + uuid.UUID(intent["operation_id"]).hex
    ) / "artifacts"
    if phase == "restore":
        assert current == intent["prior_registry_entry"]
        assert (source / "weights.bin").read_bytes() == b"original"
        assert not quarantine.exists()
    else:
        assert current is None
        assert not source.exists()
        assert (quarantine / "weights.bin").read_bytes() == b"original"
    assert await restarted._orchestrator.snapshot_registry_entry(unrelated_id) == unrelated
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await restarted_repository.create_job(
            _payload("mdl-crash-fence", str(source)), max_attempts=3,
        )

    # Never reverse movement merely because the request's response was lost.
    if phase == "quarantine":
        assert await restarted._reconcile_removal_operation(**identity) == "quarantined"
    if phase == "request_restore" and boundary == "before_commit":
        assert await restarted._reconcile_removal_operation(**identity) == "quarantined"
        assert not source.exists()
    if phase != "restore":
        assert await restarted._reconcile_removal_operation(
            **identity, request_restore=True,
        ) == "restore_requested"
    assert await restarted._reconcile_removal_operation(**identity) == "restored"
    assert (source / "weights.bin").read_bytes() == b"original"
    assert not quarantine.exists()
    assert await restarted._orchestrator.snapshot_registry_entry(intent["model_id"]) == intent["prior_registry_entry"]
    assert await restarted._orchestrator.snapshot_registry_entry(unrelated_id) == unrelated
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await restarted_repository.create_job(
            _payload("mdl-crash-fence", str(source)), max_attempts=3,
        )

async def _reserve_reference_fixture(repository: ModelDownloadRepository, **reference: Any):
    # Repository conflict tests use a synthetic registry reader. Real registry
    # and filesystem validation is exercised separately below.
    async def current():
        return reference["installation_receipt"]

    return await repository.reserve_installation_reference(
        **reference, read_current_receipt=current,
    )


def _reference_from_intent(intent: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference_id": str(uuid.uuid4()),
        "runtime_owner_id": str(uuid.uuid4()),
        "model_id": intent["model_id"],
        "install_path": intent["install_path"],
        "installation_receipt": dict(intent["prior_registry_entry"]),
    }


async def test_retained_reference_replays_and_blocks_conflicting_mutations() -> None:
    intent = _removal_intent()
    reference = _reference_from_intent(intent)
    repository = ModelDownloadRepository()
    first = await _reserve_reference_fixture(repository, **reference)
    restarted = ModelDownloadRepository()
    assert await _reserve_reference_fixture(restarted, **reference) == first
    second = await _reserve_reference_fixture(restarted, 
        **{**reference, "reference_id": str(uuid.uuid4()), "runtime_owner_id": str(uuid.uuid4())},
    )
    assert first["reference_id"] != second["reference_id"]
    assert first["installation_receipt"] == second["installation_receipt"]
    with pytest.raises(PermissionError, match="model_removal_target_unavailable"):
        await restarted.prepare_removal_intent(**intent)
    async with restarted.removal_guard(
        model_id=intent["model_id"], install_path=intent["install_path"],
    ) as available:
        assert not available
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await restarted.create_job(_payload("mdl-reference-blocked", intent["install_path"]), max_attempts=3)
    with pytest.raises(PermissionError, match="model_download_target_unavailable"):
        await restarted.import_legacy_jobs([_payload("mdl-reference-legacy", intent["install_path"])], max_attempts=3)
    independent = _payload("mdl-reference-independent", "/tmp/models/unrelated")
    independent["model_id"] = "other-owner/unrelated"
    assert (await restarted.create_job(independent, max_attempts=3))["job_id"] == "mdl-reference-independent"


@pytest.mark.parametrize("changed", ["owner", "receipt", "alias"])
async def test_retained_reference_rejects_changed_identity(changed: str) -> None:
    reference = _reference_from_intent(_removal_intent())
    reference["installation_receipt"]["numeric"] = 1
    repository = ModelDownloadRepository()
    first = await _reserve_reference_fixture(repository, **reference)
    altered = dict(reference)
    if changed == "owner":
        altered["runtime_owner_id"] = str(uuid.uuid4())
    elif changed == "receipt":
        altered["installation_receipt"] = {**reference["installation_receipt"], "numeric": True}
    else:
        altered["reference_id"] = str(uuid.uuid4())
        altered["install_path"] += "/child"
        altered["installation_receipt"] = {
            **reference["installation_receipt"], "install_path": altered["install_path"],
        }
    with pytest.raises(PermissionError, match="model_installation_reference_unavailable"):
        await _reserve_reference_fixture(repository, **altered)
    assert await _reserve_reference_fixture(repository, **reference) == first


@pytest.mark.parametrize("existing", ["download", "removal"])
async def test_reference_admission_denied_by_existing_mutation(existing: str) -> None:
    intent = _removal_intent()
    repository = ModelDownloadRepository()
    if existing == "download":
        await repository.create_job(_payload("mdl-before-reference", intent["install_path"]), max_attempts=3)
    else:
        await repository.prepare_removal_intent(**intent)
    with pytest.raises(PermissionError, match="model_installation_reference_unavailable"):
        await _reserve_reference_fixture(repository, **_reference_from_intent(intent))
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        assert connection.execute("SELECT count(*) FROM public.model_installation_references").fetchone() == (0,)


async def test_reference_survives_cleanup_and_blocks_publication() -> None:
    intent = _removal_intent()
    reference = _reference_from_intent(intent)
    repository = ModelDownloadRepository()
    first = await _reserve_reference_fixture(repository, **reference)
    await repository.cleanup_finished_jobs(max_age_seconds=0)
    assert await _reserve_reference_fixture(repository, **reference) == first
    token = str(uuid.uuid4())
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        connection.execute("""
            INSERT INTO public.model_download_jobs (
                job_id, model_id, channel_id, storage_key, status, message,
                install_path, lease_owner, lease_token, lease_expires_at
            ) VALUES (
                'mdl-reference-promotion', %s, 'core_runtime_transformers',
                'transformers', 'promoting', 'fixture', %s, 'fixture', %s::uuid,
                clock_timestamp() + interval '30 seconds'
            )
        """, (intent["model_id"], intent["install_path"], token))
    async with repository.publication_guard(
        job_id="mdl-reference-promotion", lease_token=token, install_path=intent["install_path"],
    ) as publication:
        assert publication is None

@pytest.mark.parametrize("mutation", ["download", "removal"])
async def test_reference_and_mutation_admission_are_mutually_exclusive(mutation: str) -> None:
    intent = _removal_intent()
    reference = _reference_from_intent(intent)
    gate = asyncio.Event()

    async def reserve():
        await gate.wait()
        return await _reserve_reference_fixture(ModelDownloadRepository(), **reference)

    async def mutate():
        await gate.wait()
        repository = ModelDownloadRepository()
        if mutation == "download":
            return await repository.create_job(
                _payload("mdl-reference-race", intent["install_path"]), max_attempts=3,
            )
        return await repository.prepare_removal_intent(**intent)

    participants = [asyncio.create_task(reserve()), asyncio.create_task(mutate())]
    gate.set()
    results = await asyncio.wait_for(asyncio.gather(*participants, return_exceptions=True), timeout=10)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, PermissionError) for result in results) == 1
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        references = connection.execute("SELECT count(*) FROM public.model_installation_references").fetchone()[0]
        if mutation == "download":
            mutations = connection.execute("SELECT count(*) FROM public.model_download_jobs").fetchone()[0]
        else:
            mutations = connection.execute("SELECT count(*) FROM public.model_removal_operations").fetchone()[0]
    assert references + mutations == 1

async def _native_reference_fixture(tmp_path):
    from ai_karen_engine.core.model_runtime.model_download_control_service import ModelDownloadControlService

    config = {
        "models_root": str(tmp_path / "models"),
        "registry_path": str(tmp_path / "installations.json"),
        "runtime_registry_root": str(tmp_path / "runtime"),
    }
    repository = ModelDownloadRepository()
    service = ModelDownloadControlService(config, repository=repository)
    intent = _removal_intent()
    source = service._build_install_path(
        service._channels["core_runtime_transformers"], intent["model_id"], "main",
    )
    source.mkdir(parents=True)
    (source / "weights.bin").write_bytes(b"original")
    intent["install_path"] = str(source)
    intent["prior_registry_entry"]["install_path"] = str(source)
    await service._orchestrator.replace_registry_entry(
        intent["model_id"], intent["prior_registry_entry"],
    )
    args = {
        "reference_id": str(uuid.uuid4()), "runtime_owner_id": str(uuid.uuid4()),
        "model_id": intent["model_id"], "selected_path": str(source),
    }
    return config, repository, service, intent, args, source


async def test_native_reference_binds_current_installation_and_replays(tmp_path) -> None:
    from ai_karen_engine.core.model_runtime.model_download_control_service import ModelDownloadControlService

    config, repository, service, intent, args, source = await _native_reference_fixture(tmp_path)
    first = await service._reserve_native_installation_reference(**args)
    assert first["installation_receipt"] == intent["prior_registry_entry"]
    restarted = ModelDownloadControlService(config, repository=ModelDownloadRepository())
    assert await restarted._reserve_native_installation_reference(**args) == first
    with pytest.raises(PermissionError, match="model_removal_target_unavailable"):
        await repository.prepare_removal_intent(**intent)
    assert (source / "weights.bin").read_bytes() == b"original"


@pytest.mark.parametrize("change", ["missing", "receipt", "boolean", "wrong_channel", "selected_alias", "missing_directory", "symlink"])
async def test_native_reference_denies_unverified_current_installation(tmp_path, monkeypatch, change: str) -> None:
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorError

    _, repository, service, intent, args, source = await _native_reference_fixture(tmp_path)
    prior = intent["prior_registry_entry"]
    prior["numeric"] = 1
    await service._orchestrator.replace_registry_entry(intent["model_id"], prior)
    original = service._orchestrator.snapshot_registry_entry
    reads = 0

    async def changed_snapshot(model_id):
        nonlocal reads
        reads += 1
        if reads == 2:
            if change == "missing":
                await service._orchestrator.replace_registry_entry(model_id, None)
            elif change in ("receipt", "boolean", "wrong_channel"):
                replacement = dict(prior)
                if change == "receipt":
                    replacement["revision"] = "new"
                elif change == "boolean":
                    replacement["numeric"] = True
                else:
                    replacement["storage_key"] = "spacy"
                await service._orchestrator.replace_registry_entry(model_id, replacement)
        return await original(model_id)

    monkeypatch.setattr(service._orchestrator, "snapshot_registry_entry", changed_snapshot)
    if change == "selected_alias":
        args["selected_path"] = str(source.parent / "." / source.name) + "/"
    elif change == "missing_directory":
        source.rename(source.with_name("moved"))
    elif change == "symlink":
        moved = source.with_name("moved")
        source.rename(moved)
        source.symlink_to(moved, target_is_directory=True)
    with pytest.raises((PermissionError, ModelOrchestratorError)):
        await service._reserve_native_installation_reference(**args)
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        assert connection.execute("SELECT count(*) FROM public.model_installation_references").fetchone() == (0,)


async def test_reference_revalidates_receipt_after_waiting_for_mutation_fence(tmp_path, monkeypatch) -> None:
    _, repository, service, intent, args, source = await _native_reference_fixture(tmp_path)
    original = service._orchestrator.snapshot_registry_entry
    sampled = asyncio.Event()

    async def observe_snapshot(model_id):
        entry = await original(model_id)
        sampled.set()
        return entry

    monkeypatch.setattr(service._orchestrator, "snapshot_registry_entry", observe_snapshot)
    async with repository.removal_guard(
        model_id=intent["model_id"], install_path=intent["install_path"],
    ) as available:
        assert available
        pending = asyncio.create_task(service._reserve_native_installation_reference(**args))
        try:
            await asyncio.wait_for(sampled.wait(), timeout=5)
            await service._orchestrator.replace_registry_entry(
                intent["model_id"], {**intent["prior_registry_entry"], "revision": "changed"},
            )
            assert not pending.done()
        except BaseException:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            raise
    with pytest.raises(PermissionError, match="model_installation_reference_unavailable"):
        await asyncio.wait_for(pending, timeout=10)
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        assert connection.execute("SELECT count(*) FROM public.model_installation_references").fetchone() == (0,)


async def test_native_reference_replay_cannot_hide_changed_registry(tmp_path) -> None:
    _, repository, service, intent, args, source = await _native_reference_fixture(tmp_path)
    first = await service._reserve_native_installation_reference(**args)
    await service._orchestrator.replace_registry_entry(
        intent["model_id"], {**intent["prior_registry_entry"], "revision": "changed"},
    )
    with pytest.raises(PermissionError, match="model_installation_reference_unavailable"):
        await service._reserve_native_installation_reference(**args)
    assert DATABASE_URL is not None
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        assert connection.execute(
            "SELECT installation_receipt FROM public.model_installation_references"
        ).fetchone()[0] == first["installation_receipt"]

@pytest.mark.parametrize("blocker", ["old_download", "reference", "removal"])
async def test_library_configuration_guard_denies_all_outstanding_owners(tmp_path, monkeypatch, blocker):
    from ai_karen_engine.core.model_runtime import model_download_control_service as module
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorError

    _, repository, service, intent, args, _ = await _native_reference_fixture(tmp_path)
    if blocker == "old_download":
        await repository.create_job(_payload("mdl-old-library-owner", intent["install_path"]), max_attempts=3)
        assert DATABASE_URL is not None
        with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
            connection.execute("""
                UPDATE public.model_download_jobs SET created_at = clock_timestamp() - interval '1 day'
                WHERE job_id = 'mdl-old-library-owner'
            """)
            connection.execute("""
                INSERT INTO public.model_download_jobs (
                    job_id, model_id, channel_id, storage_key, status, message
                )
                SELECT 'mdl-newer-' || n, 'fixture/model', 'core_runtime_transformers',
                       'transformers', 'completed', 'fixture'
                FROM generate_series(1, 205) AS n
            """)
    elif blocker == "reference":
        await service._reserve_native_installation_reference(**args)
    else:
        await repository.prepare_removal_intent(**intent)
    original = service.models_root
    target = tmp_path / "new-library"
    monkeypatch.setattr(module, "update_config", lambda _: pytest.fail("blocked settings write"))
    with pytest.raises(ModelOrchestratorError, match="outstanding"):
        await service.update_models_root(str(target))
    assert service.models_root == original
    assert not target.exists()


async def test_library_configuration_guard_serializes_waiting_download_admission(tmp_path):
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorError

    _, repository, service, intent, _, _ = await _native_reference_fixture(tmp_path)
    expected = service.models_root
    entered = asyncio.Event()

    async def queue():
        entered.set()
        return await ModelDownloadRepository().create_job(
            _payload("mdl-stale-library", intent["install_path"]), max_attempts=3,
            validate_target=lambda: service._require_current_library_root(expected),
        )

    async with repository.library_configuration_guard() as available:
        assert available
        pending = asyncio.create_task(queue())
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert not pending.done()
            new_root = tmp_path / "new-root"
            service.models_root = new_root
            service._orchestrator.models_root = new_root
        except BaseException:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            raise
    with pytest.raises(ModelOrchestratorError, match="library changed"):
        await asyncio.wait_for(pending, timeout=10)
    assert await repository.get_job("mdl-stale-library") is None


async def test_default_library_admission_rejects_stale_persisted_root(tmp_path, monkeypatch):
    from ai_karen_engine.core.model_runtime import model_download_control_service as module
    from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import ModelOrchestratorError

    _, repository, service, intent, _, _ = await _native_reference_fixture(tmp_path)
    service._explicit_models_root = False
    monkeypatch.setattr(module, "_load_orchestrator_settings", lambda: {
        "models_root": str(tmp_path / "changed-by-another-process"),
    })
    with pytest.raises(ModelOrchestratorError, match="configuration changed"):
        await repository.create_job(
            _payload("mdl-stale-config", intent["install_path"]), max_attempts=3,
            validate_target=lambda: service._require_current_library_root(service.models_root),
        )
    assert await repository.get_job("mdl-stale-config") is None
