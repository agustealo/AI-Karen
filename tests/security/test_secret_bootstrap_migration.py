"""Restart, partial-bootstrap and concurrent initialization regressions."""

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from ai_karen_engine.core.security.secrets import secrets as secret_module


def _legacy_fixture(tmp_path, monkeypatch):
    # Never read repository secret artifacts or a real user key.
    monkeypatch.chdir(tmp_path)
    legacy = tmp_path / "config_assets" / "secrets"
    legacy.mkdir(parents=True)
    key = Fernet.generate_key()
    (legacy / ".key").write_bytes(key)
    (legacy / "FIXTURE_API_KEY.enc").write_bytes(Fernet(key).encrypt(b"fixture-old"))
    (legacy / "metadata.json").write_text(
        '{"FIXTURE_API_KEY":{"description":"synthetic","file":"FIXTURE_API_KEY.enc"}}',
        encoding="utf-8",
    )
    return legacy


def test_legacy_import_only_bootstraps_new_store_and_never_resurrects_deleted_key(tmp_path, monkeypatch):
    legacy = _legacy_fixture(tmp_path, monkeypatch)
    target = tmp_path / "secure"
    first = secret_module.SecretManager(target)
    assert first.get_secret("FIXTURE_API_KEY") == "fixture-old"
    assert first.delete_secret("FIXTURE_API_KEY") is True
    assert not first.has_secret("FIXTURE_API_KEY")
    # Preserve the legacy source so this reproduces the historical resurrection.
    assert (legacy / "FIXTURE_API_KEY.enc").exists()
    restarted = secret_module.SecretManager(target)
    assert restarted.get_secret("FIXTURE_API_KEY") is None
    assert restarted.has_secret("FIXTURE_API_KEY") is False
    assert not (target / "FIXTURE_API_KEY.enc").exists()


def test_existing_initialized_store_never_imports_missing_legacy_ciphertext(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "secure"
    first = secret_module.SecretManager(target)
    assert first.set_secret("OTHER_API_KEY", "fixture-new")
    key_before = (target / ".key").read_bytes()
    _legacy_fixture(tmp_path, monkeypatch)
    restarted = secret_module.SecretManager(target)
    assert restarted.get_secret("OTHER_API_KEY") == "fixture-new"
    assert restarted.get_secret("FIXTURE_API_KEY") is None
    assert (target / ".key").read_bytes() == key_before


@pytest.mark.parametrize("artifact", ["metadata.json", "FIXTURE_API_KEY.enc"])
def test_existing_unkeyed_artifacts_require_explicit_recovery(tmp_path, monkeypatch, artifact):
    _legacy_fixture(tmp_path, monkeypatch)
    target = tmp_path / "secure"
    target.mkdir()
    (target / artifact).write_bytes(b"fixture-existing")
    with pytest.raises(RuntimeError, match="explicit recovery"):
        secret_module.SecretManager(target)
    assert not (target / ".key").exists()
    assert (target / artifact).read_bytes() == b"fixture-existing"


def test_incomplete_legacy_store_does_not_generate_replacement_key(tmp_path, monkeypatch):
    legacy = _legacy_fixture(tmp_path, monkeypatch)
    (legacy / ".key").unlink()
    target = tmp_path / "secure"
    with pytest.raises(RuntimeError, match="explicit recovery"):
        secret_module.SecretManager(target)
    assert not (target / ".key").exists()


def test_failed_legacy_copy_cannot_be_reported_as_initialized_store(tmp_path, monkeypatch):
    _legacy_fixture(tmp_path, monkeypatch)
    target = tmp_path / "secure"
    copy = secret_module.shutil.copy2

    def fail_ciphertext(source, destination, *args, **kwargs):
        if Path(source).suffix == ".enc":
            raise OSError("synthetic copy failure")
        return copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(secret_module.shutil, "copy2", fail_ciphertext)
    with pytest.raises(RuntimeError, match="bootstrap failed"):
        secret_module.SecretManager(target)
    assert not (target / ".key").exists()
    assert (target / "metadata.json").exists()
    with pytest.raises(RuntimeError, match="explicit recovery"):
        secret_module.SecretManager(target)


def test_concurrent_fresh_initializers_share_one_key(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, BrokenBarrierError, Lock

    monkeypatch.chdir(tmp_path)
    target = tmp_path / "secure"
    start = Barrier(2)
    competing_generation = Barrier(2, timeout=1)
    count_lock = Lock()
    generated = []
    generate_key = Fernet.generate_key

    def generate():
        key = generate_key()
        with count_lock:
            generated.append(key)
        # The previous implementation reaches this barrier from both workers,
        # generating different keys before either can publish. With the guard,
        # only one worker can generate; it times out here and then publishes.
        try:
            competing_generation.wait()
        except BrokenBarrierError:
            pass
        return key

    monkeypatch.setattr(Fernet, "generate_key", staticmethod(generate))

    def initialize():
        start.wait(timeout=5)
        return secret_module.SecretManager(target)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(initialize)
        second_future = pool.submit(initialize)
        first = first_future.result(timeout=10)
        second = second_future.result(timeout=10)

    assert len(generated) == 1
    assert (target / ".key").read_bytes() == generated[0]
    assert first.set_secret("FIXTURE_API_KEY", "fixture-shared")
    assert second.get_secret("FIXTURE_API_KEY") == "fixture-shared"
    assert not list(target.glob(".key-bootstrap-*"))


def test_failed_key_publication_leaves_no_partial_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "secure"

    def refuse(*args, **kwargs):
        raise OSError("synthetic key publish failure")

    with monkeypatch.context() as patch:
        patch.setattr(secret_module.os, "link", refuse)
        with pytest.raises(OSError, match="synthetic key publish failure"):
            secret_module.SecretManager(target)
    assert not (target / ".key").exists()
    assert not list(target.glob(".key-bootstrap-*"))
    restarted = secret_module.SecretManager(target)
    assert restarted.set_secret("FIXTURE_API_KEY", "fixture-recovered")


def test_concurrent_legacy_initializers_share_one_import(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    _legacy_fixture(tmp_path, monkeypatch)
    target = tmp_path / "secure"
    start = Barrier(2)
    copied = []
    count_lock = Lock()
    copy = secret_module.shutil.copy2

    def observe(source, destination, *args, **kwargs):
        with count_lock:
            copied.append(Path(source).name)
        return copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(secret_module.shutil, "copy2", observe)

    def initialize():
        start.wait(timeout=5)
        return secret_module.SecretManager(target)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(initialize) for _ in range(2)]
        owners = [future.result(timeout=10) for future in futures]

    assert sorted(copied) == ["FIXTURE_API_KEY.enc", "metadata.json"]
    assert all(owner.get_secret("FIXTURE_API_KEY") == "fixture-old" for owner in owners)
    assert owners[0].delete_secret("FIXTURE_API_KEY")
    assert owners[1].get_secret("FIXTURE_API_KEY") is None
    assert secret_module.SecretManager(target).get_secret("FIXTURE_API_KEY") is None
