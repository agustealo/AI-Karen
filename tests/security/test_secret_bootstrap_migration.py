"""Serial restart and partial-bootstrap regressions for the existing encrypted store."""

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
