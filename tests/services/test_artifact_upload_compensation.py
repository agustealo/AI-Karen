"""Canonical artifact upload compensation and storage-key regression tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.services.database.repositories.artifact_store import ArtifactUploadRequest
from ai_karen_engine.services.database.repositories.supabase_artifact_store import SupabaseArtifactStore


class Bucket:
    def __init__(self):
        self.objects = {}
        self.removals = []
        self.uploads = []

    def upload(self, key, data, options):
        self.uploads.append((key, data, options))
        self.objects[key] = data

    def remove(self, keys):
        self.removals.extend(keys)
        for key in keys:
            self.objects.pop(key, None)


class Session:
    def __init__(self, failure=None):
        self.failure = failure
        self.queries = []
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement, params):
        self.queries.append(params)
        if self.failure == "insert":
            raise RuntimeError("database insert failed")

    async def commit(self):
        self.commits += 1
        if self.failure == "commit":
            raise RuntimeError("commit outcome unknown")


def make_store(session):
    bucket = Bucket()
    storage = SimpleNamespace(from_=lambda name: bucket)
    store = SupabaseArtifactStore(
        session_factory=lambda: session,
        storage_client=SimpleNamespace(storage=storage),
    )
    return store, bucket


def request(filename="../../private.txt"):
    return ArtifactUploadRequest(
        tenant_id="tenant-a",
        user_id="owner-a",
        filename=filename,
        content_type="text/plain",
        data=b"verified",
    )


@pytest.mark.asyncio
async def test_uploaded_object_uses_opaque_key_and_retains_display_name():
    session = Session()
    store, bucket = make_store(session)
    result = await store.upload(request())
    assert result.success
    artifact = result.data
    assert artifact.filename == "../../private.txt"
    assert artifact.storage_key.endswith("/content")
    assert "../../" not in artifact.storage_key
    assert bucket.objects[artifact.storage_key] == b"verified"
    assert session.queries[0]["storage_uri"].endswith("/content")
    assert session.commits == 1


@pytest.mark.asyncio
async def test_failed_insert_compensates_storage_object():
    session = Session(failure="insert")
    store, bucket = make_store(session)
    result = await store.upload(request("file.txt"))
    assert not result.success
    assert result.error == "artifact_commit_failed"
    assert bucket.objects == {}
    assert len(bucket.removals) == 1
    assert session.commits == 0


@pytest.mark.asyncio
async def test_uncertain_commit_preserves_object_for_reconciliation():
    session = Session(failure="commit")
    store, bucket = make_store(session)
    result = await store.upload(request("file.txt"))
    assert not result.success
    assert result.error == "artifact_commit_failed"
    assert len(bucket.objects) == 1
    assert bucket.removals == []
    assert session.commits == 1



@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "insert", "commit"])
async def test_reserved_writer_consumes_claim_and_never_compensates(monkeypatch, failure):
    from hashlib import sha256
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    tenant, owner, session_id, token = (str(uuid4()) for _ in range(4))
    session = Session(failure=failure)
    store, bucket = make_store(session)
    calls = SimpleNamespace(
        consume_write_claim=AsyncMock(return_value=SimpleNamespace(state="reconcile_required")),
        reconcile_verified_text=AsyncMock(return_value=SimpleNamespace(
            state="committed", artifact_id=session_id,
        )),
    )
    monkeypatch.setattr(module, "UploadSessionRepository", lambda factory: calls)
    upload = ArtifactUploadRequest(
        tenant_id=tenant, user_id=owner, filename="generated.txt",
        content_type="text/plain", data=b"verified",
    )
    result = await store.upload_reserved_text(upload, session_id=session_id, lease_token=token)
    calls.consume_write_claim.assert_awaited_once_with(
        tenant_id=tenant, owner_user_id=owner, session_id=session_id, lease_token=token,
        observed_bytes=len(upload.data), observed_sha256=sha256(upload.data).hexdigest(),
    )
    key = f"{tenant}/{session_id}/content"
    assert bucket.uploads == [(key, b"verified", {"content-type": "text/plain", "upsert": "false"})]
    assert bucket.objects[key] == b"verified"
    assert bucket.removals == []
    if failure is None:
        assert result.success and result.data.id == session_id
        calls.reconcile_verified_text.assert_awaited_once_with(
            tenant_id=tenant, owner_user_id=owner, session_id=session_id, artifact_store=store,
        )
    else:
        assert not result.success and result.error == "reserved_upload_reconcile_required"
        calls.reconcile_verified_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_reserved_writer_denies_replay_and_unverified_readback(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    tenant, owner, session_id, token = (str(uuid4()) for _ in range(4))
    db = Session()
    store, bucket = make_store(db)
    ledger = SimpleNamespace(
        consume_write_claim=AsyncMock(side_effect=[SimpleNamespace(state="reconcile_required"), None]),
        reconcile_verified_text=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(module, "UploadSessionRepository", lambda factory: ledger)
    upload = ArtifactUploadRequest(
        tenant_id=tenant, user_id=owner, filename="generated.md",
        content_type="text/plain", data=b"verified",
    )
    first = await store.upload_reserved_text(upload, session_id=session_id, lease_token=token)
    second = await store.upload_reserved_text(upload, session_id=session_id, lease_token=token)
    assert not first.success and first.error == "reserved_upload_reconcile_required"
    assert not second.success
    assert len(bucket.uploads) == 1 and bucket.removals == []
    ledger.reconcile_verified_text.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,data", [
    ("../../private.txt", b"valid"), ("run.html", b"valid"),
    ("generated.txt", b""), ("generated.txt", b"\xff"),
    ("generated.txt", b"x" * 65537), ("generated.txt", b"\x00"),
])
async def test_reserved_writer_rejects_invalid_content_before_claim(monkeypatch, filename, data):
    from uuid import uuid4
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    tenant, owner, session_id, token = (str(uuid4()) for _ in range(4))
    store, bucket = make_store(Session())
    def forbidden(factory):
        raise AssertionError("invalid input must not reach the ledger")
    monkeypatch.setattr(module, "UploadSessionRepository", forbidden)
    upload = ArtifactUploadRequest(
        tenant_id=tenant, user_id=owner, filename=filename,
        content_type="text/plain", data=data,
    )
    result = await store.upload_reserved_text(upload, session_id=session_id, lease_token=token)
    assert not result.success and result.error == "reserved_upload_unavailable"
    assert not bucket.uploads


@pytest.mark.asyncio
async def test_reserved_writer_freezes_payload_before_claim(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    tenant, owner, session_id, token = (str(uuid4()) for _ in range(4))
    db = Session()
    store, bucket = make_store(db)
    upload = ArtifactUploadRequest(
        tenant_id=tenant, user_id=owner, filename="generated.txt",
        content_type="text/plain", data=b"first\nsecond",
        metadata={"generation": {"version": 1}},
    )

    async def claim(**kwargs):
        assert not bucket.uploads
        upload.tenant_id = str(uuid4())
        upload.data = b"changed"
        upload.metadata["generation"]["version"] = 2
        return SimpleNamespace(state="reconcile_required")

    ledger = SimpleNamespace(
        consume_write_claim=claim,
        reconcile_verified_text=AsyncMock(return_value=SimpleNamespace(
            state="committed", artifact_id=session_id,
        )),
    )
    monkeypatch.setattr(module, "UploadSessionRepository", lambda factory: ledger)
    result = await store.upload_reserved_text(upload, session_id=session_id, lease_token=token)
    assert result.success
    assert bucket.objects == {f"{tenant}/{session_id}/content": b"first\nsecond"}
    assert result.data.metadata == {"generation": {"version": 1}}
    assert result.data.tenant_id == tenant


@pytest.mark.asyncio
async def test_reserved_writer_rechecks_host_after_spending_claim(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    tenant, owner, session_id, token = (str(uuid4()) for _ in range(4))
    store, bucket = make_store(Session())
    ledger = SimpleNamespace(
        consume_write_claim=AsyncMock(return_value=SimpleNamespace(state="reconcile_required")),
        reconcile_verified_text=AsyncMock(),
    )
    monkeypatch.setattr(module, "UploadSessionRepository", lambda factory: ledger)

    async def revoked():
        ledger.consume_write_claim.assert_awaited_once()
        assert not bucket.uploads
        raise PermissionError("session revoked")

    upload = ArtifactUploadRequest(
        tenant_id=tenant, user_id=owner, filename="generated.txt",
        content_type="text/plain", data=b"verified",
    )
    with pytest.raises(PermissionError):
        await store.upload_reserved_text(
            upload, session_id=session_id, lease_token=token, before_write=revoked,
        )
    assert not bucket.uploads
    ledger.reconcile_verified_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata,expected", [
    ({"id": "artifacts", "public": False}, True),
    ({"id": "artifacts", "public": True}, False),
    ({"id": "different", "public": False}, False),
    ({"id": "artifacts"}, False),
    (None, False),
])
async def test_reserved_storage_readiness_observes_private_bucket_without_writes(metadata, expected):
    from unittest.mock import Mock

    store, bucket = make_store(Session())
    store._storage.url = "https://storage.example.test"
    bucket.create_signed_url = Mock()
    store._storage.storage.get_bucket = Mock(return_value=metadata)
    assert await store.reserved_text_storage_ready() is expected
    store._storage.storage.get_bucket.assert_called_once_with("artifacts")
    bucket.create_signed_url.assert_not_called()
    assert bucket.uploads == []
    assert bucket.removals == []


@pytest.mark.asyncio
async def test_reserved_storage_readiness_denies_insecure_origin_and_remote_failure():
    from unittest.mock import Mock

    store, bucket = make_store(Session())
    store._storage.url = "http://storage.example.test"
    bucket.create_signed_url = Mock()
    store._storage.storage.get_bucket = Mock(side_effect=RuntimeError("private credential"))
    assert await store.reserved_text_storage_ready() is False
    store._storage.storage.get_bucket.assert_not_called()
    store._storage.url = "https://storage.example.test"
    assert await store.reserved_text_storage_ready() is False
    store._storage.storage.get_bucket.assert_called_once_with("artifacts")
    assert bucket.uploads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_readiness_worker_retains_slot_until_real_sdk_exit(monkeypatch, cancel):
    import asyncio
    import threading
    from unittest.mock import Mock
    from ai_karen_engine.services.database.repositories import supabase_artifact_store as module

    first, bucket = make_store(Session())
    second, other_bucket = make_store(Session())
    started = threading.Event()
    release = threading.Event()

    def blocked(name):
        started.set()
        if not release.wait(10):
            raise RuntimeError("test worker not released")
        return {"id": "artifacts", "public": False}

    for store, b in ((first, bucket), (second, other_bucket)):
        store._storage.url = "https://storage.example.test"
        b.create_signed_url = Mock()
    first._storage.storage.get_bucket = Mock(side_effect=blocked)
    second._storage.storage.get_bucket = Mock(return_value={"id": "artifacts", "public": False})
    monkeypatch.setenv("KAREN_ARTIFACT_SIGNED_RANGE_DEADLINE_SECONDS", "1")
    task = asyncio.create_task(first.reserved_text_storage_ready())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task is False
        assert await second.reserved_text_storage_ready() is False
        second._storage.storage.get_bucket.assert_not_called()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        async with asyncio.timeout(5):
            while module._RESERVED_READINESS_SLOT.locked():
                await asyncio.sleep(0.01)

    assert await second.reserved_text_storage_ready() is True
    second._storage.storage.get_bucket.assert_called_once_with("artifacts")
    assert bucket.uploads == other_bucket.uploads == []


@pytest.mark.asyncio
async def test_readiness_discards_replaced_platform_client():
    from unittest.mock import Mock

    store, bucket = make_store(Session())
    store._storage.url = "https://storage.example.test"
    bucket.create_signed_url = Mock()

    def replaced(name):
        store._storage.storage = object()
        return {"id": "artifacts", "public": False}

    store._storage.storage.get_bucket = Mock(side_effect=replaced)
    assert await store.reserved_text_storage_ready() is False
