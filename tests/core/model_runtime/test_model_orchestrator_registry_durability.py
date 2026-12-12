from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.model_runtime.management import model_orchestrator_service as module
from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import (
    E_DISK,
    E_SCHEMA,
    ModelOrchestratorError,
    ModelOrchestratorService,
)


def _service(tmp_path: Path) -> ModelOrchestratorService:
    return ModelOrchestratorService(
        {
            "models_root": str(tmp_path / "models"),
            "registry_path": str(tmp_path / "models" / "llm_registry.json"),
        }
    )


def _entry(revision: str) -> dict[str, object]:
    return {
        "model_id": "test-owner/test-model",
        "storage_key": "transformers",
        "revision": revision,
        "install_path": f"/models/test-owner--test-model/{revision}",
    }


@pytest.mark.asyncio
async def test_registry_candidate_is_fsynced_before_memory_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    fsync_calls: list[int] = []

    monkeypatch.setattr(module.os, "fsync", lambda fd: fsync_calls.append(fd))

    await service.replace_registry_entry("test-owner/test-model", _entry("v1"))

    persisted = json.loads(service.registry_path.read_text(encoding="utf-8"))
    assert persisted["test-owner/test-model"]["revision"] == "v1"
    assert (await service.snapshot_registry_entry("test-owner/test-model"))["revision"] == "v1"
    expected_fsyncs = 1 if os.name == "nt" else 2
    assert len(fsync_calls) == expected_fsyncs
    assert not list(service.registry_path.parent.glob(f".{service.registry_path.name}.*.tmp"))


@pytest.mark.asyncio
async def test_pre_replace_fsync_failure_preserves_previous_disk_and_memory_truth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    await service.replace_registry_entry("test-owner/test-model", _entry("old"))
    previous_disk = service.registry_path.read_text(encoding="utf-8")

    def fail_file_fsync(_: int) -> None:
        raise OSError("file fsync failed")

    monkeypatch.setattr(module.os, "fsync", fail_file_fsync)

    with pytest.raises(ModelOrchestratorError) as error:
        await service.replace_registry_entry("test-owner/test-model", _entry("new"))

    assert error.value.code == E_DISK
    assert error.value.details["canonical_replaced"] is False
    assert service.registry_path.read_text(encoding="utf-8") == previous_disk
    assert (await service.snapshot_registry_entry("test-owner/test-model"))["revision"] == "old"
    assert not list(service.registry_path.parent.glob(f".{service.registry_path.name}.*.tmp"))


@pytest.mark.asyncio
async def test_post_replace_directory_fsync_failure_aligns_memory_with_canonical_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    await service.replace_registry_entry("test-owner/test-model", _entry("old"))

    def fail_directory_fsync() -> None:
        raise OSError("directory fsync failed")

    monkeypatch.setattr(service, "_fsync_registry_directory", fail_directory_fsync)

    with pytest.raises(ModelOrchestratorError) as error:
        await service.replace_registry_entry("test-owner/test-model", _entry("new"))

    assert error.value.code == E_DISK
    assert error.value.details["canonical_replaced"] is True
    persisted = json.loads(service.registry_path.read_text(encoding="utf-8"))
    assert persisted["test-owner/test-model"]["revision"] == "new"
    assert (await service.snapshot_registry_entry("test-owner/test-model"))["revision"] == "new"


def test_registry_writer_contract_is_candidate_first_and_crash_durable() -> None:
    writer = inspect.getsource(ModelOrchestratorService._write_registry_unlocked)
    replace = inspect.getsource(ModelOrchestratorService.replace_registry_entry)

    flush = writer.index("handle.flush()")
    file_fsync = writer.index("os.fsync(handle.fileno())")
    atomic_replace = writer.index("os.replace(tmp, self.registry_path)")
    directory_fsync = writer.index("self._fsync_registry_directory()")
    assert flush < file_fsync < atomic_replace < directory_fsync
    assert "os.getpid()" in writer
    assert "time.time_ns()" in writer
    assert '"canonical_replaced": canonical_replaced' in writer

    candidate = replace.index("candidate = copy.deepcopy(self._registry)")
    persist = replace.index("self._write_registry_unlocked(candidate)", candidate)
    publish = replace.rindex("self._registry = candidate")
    assert candidate < persist < publish
    assert 'exc.details.get("canonical_replaced")' in replace


@pytest.mark.asyncio
async def test_legacy_local_entry_remains_readable_offline_and_governed_refreshes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    await service.replace_registry_entry(
        "test-owner/test-model",
        {
            **_entry("main"),
            "license": "custom",
        },
    )

    local_info = await service.get_model_info("test-owner/test-model")
    assert local_info.gated is False
    assert local_info.license == "custom"
    assert local_info.revision == "main"

    remote = SimpleNamespace(
        siblings=[],
        library_name="transformers",
        last_modified=None,
        downloads=10,
        likes=2,
        tags=["text-generation"],
        card_data={"license": "custom", "model_description": "gated test"},
        gated=True,
        sha="remote-sha",
    )
    api = SimpleNamespace(model_info=lambda **_: remote)
    monkeypatch.setattr(service, "_get_hf_api", lambda: api)

    refreshed = await service.get_model_info(
        "test-owner/test-model",
        refresh_remote=True,
    )

    assert refreshed.gated is True
    assert refreshed.license == "custom"
    assert refreshed.revision == "remote-sha"


def test_unknown_gate_provenance_is_not_persisted_as_false() -> None:
    source = inspect.getsource(ModelOrchestratorService.download_model)

    assert 'if entry.get("gated") is None:' in source
    assert 'entry.pop("gated", None)' in source


@pytest.mark.asyncio
async def test_refresh_remote_overrides_cached_ungated_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    await service.replace_registry_entry(
        "test-owner/test-model",
        {
            **_entry("main"),
            "license": None,
            "gated": False,
        },
    )

    remote = SimpleNamespace(
        siblings=[],
        library_name="transformers",
        last_modified=None,
        downloads=10,
        likes=2,
        tags=["text-generation"],
        card_data={"license": "custom", "model_description": "now gated"},
        gated=True,
        sha="fresh-sha",
    )
    api = SimpleNamespace(model_info=lambda **_: remote)
    monkeypatch.setattr(service, "_get_hf_api", lambda: api)

    cached = await service.get_model_info("test-owner/test-model")
    refreshed = await service.get_model_info(
        "test-owner/test-model",
        refresh_remote=True,
    )

    assert cached.gated is False
    assert refreshed.gated is True
    assert refreshed.revision == "fresh-sha"


@pytest.mark.asyncio
async def test_remote_model_info_reads_canonical_huggingface_card_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    remote = SimpleNamespace(
        siblings=[],
        library_name="transformers",
        last_modified=None,
        downloads=1,
        likes=1,
        tags=[],
        card_data={
            "license": "apache-2.0",
            "model_description": "canonical metadata",
        },
        gated=False,
        sha="canonical-sha",
    )
    monkeypatch.setattr(
        service,
        "_get_hf_api",
        lambda: SimpleNamespace(model_info=lambda **_: remote),
    )

    info = await service.get_model_info(
        "test-owner/test-model",
        refresh_remote=True,
    )

    assert info.license == "apache-2.0"
    assert info.description == "canonical metadata"
    assert info.revision == "canonical-sha"


def _provider_record() -> dict[str, object]:
    return {"name": "fixture-provider", "provider_class": "FixtureProvider",
            "description": "historical provider", "health_status": "unknown"}


@pytest.mark.parametrize("shape", ["list", "mapping"])
def test_provider_snapshot_is_not_installation_inventory(tmp_path: Path, shape: str) -> None:
    service = _service(tmp_path)
    record = _provider_record()
    raw = [record] if shape == "list" else {"fixture-provider": record}
    original = json.dumps(raw)
    service.registry_path.write_text(original, encoding="utf-8")
    restarted = _service(tmp_path)
    assert restarted.get_available_models() == []
    assert restarted.registry_path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("raw", [
    [_provider_record(), _entry("v1")],
    {"fixture-provider": _provider_record(), "test-owner/test-model": _entry("v1")},
    [{**_provider_record(), "install_path": "/fixture/model"}],
    [{**_provider_record(), "files": [{"path": "model.bin"}]}],
    ["invalid"],
    [dict(name="unknown")],
    {"unknown": {}},
    {"wrong-id": _entry("v1")},
    {"test-owner/test-model": {**_entry("v1"), "install_path": ""}},
    [_entry("v1"), _entry("v2")],
    42,
])
def test_ambiguous_registry_requires_recovery_without_mutation(tmp_path: Path, raw) -> None:
    service = _service(tmp_path)
    original = json.dumps(raw)
    service.registry_path.write_text(original, encoding="utf-8")
    with pytest.raises(ModelOrchestratorError) as error:
        _service(tmp_path)
    assert error.value.code == E_SCHEMA
    assert service.registry_path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("shape", ["list", "mapping"])
@pytest.mark.asyncio
async def test_legacy_installation_receipt_survives_restart(tmp_path: Path, shape: str) -> None:
    service = _service(tmp_path)
    entry = _entry("legacy")
    raw = [entry] if shape == "list" else {"test-owner/test-model": entry}
    original = json.dumps(raw)
    service.registry_path.write_text(original, encoding="utf-8")
    restarted = _service(tmp_path)
    assert await restarted.snapshot_registry_entry("test-owner/test-model") == entry
    assert restarted.registry_path.read_text(encoding="utf-8") == original


def test_legacy_default_writes_cannot_replace_installation_receipt(tmp_path, monkeypatch):
    from ai_karen_engine.integrations.llm_registry import (
        LLMRegistry, ProviderRegistration, RegistryValidationError,
    )
    from ai_karen_engine.config.model_download import LEGACY_PROVIDER_REGISTRY_PATH

    monkeypatch.chdir(tmp_path)
    service = _service(tmp_path)
    original = json.dumps({"test-owner/test-model": _entry("legacy")})
    service.registry_path.write_text(original, encoding="utf-8")
    # Isolate provider configuration/adapter initialization, not persistence methods.
    monkeypatch.setattr(LLMRegistry, "_register_configured_providers", lambda self: None)
    monkeypatch.setattr(LLMRegistry, "ensure_builtin_providers_registered", lambda self: None)
    legacy = LLMRegistry()
    assert legacy.registry_path == LEGACY_PROVIDER_REGISTRY_PATH
    assert legacy.registry_path.resolve() != service.registry_path.resolve()
    legacy._registrations["fixture-provider"] = ProviderRegistration(
        name="fixture-provider", provider_class="FixtureProvider", description="fixture",
    )
    legacy._save_registry()
    assert json.loads(legacy.registry_path.read_text(encoding="utf-8"))[0]["name"] == "fixture-provider"
    legacy_entry = {"test-owner/test-model": _entry("compatibility")}
    legacy._save_model_registry_data(legacy_entry)
    assert json.loads(legacy.registry_path.read_text(encoding="utf-8")) == legacy_entry
    assert service.registry_path.read_text(encoding="utf-8") == original
    with pytest.raises(RegistryValidationError, match="reserved for ModelOrchestratorService"):
        LLMRegistry(registry_path=service.registry_path)
    with pytest.raises(ModelOrchestratorError) as error:
        ModelOrchestratorService({
            "models_root": str(tmp_path / "models"),
            "registry_path": str(legacy.registry_path),
        })
    assert error.value.code == E_SCHEMA


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink", "temp", "backup"])
def test_configured_installation_path_reserved_from_legacy_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias: str,
) -> None:
    from ai_karen_engine.integrations import llm_registry as legacy_module

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(legacy_module.LLMRegistry, "_register_configured_providers", lambda self: None)
    monkeypatch.setattr(legacy_module.LLMRegistry, "ensure_builtin_providers_registered", lambda self: None)
    ledger = tmp_path / "custom-installations.json"
    original = json.dumps({"test-owner/test-model": _entry("v1")})
    ledger.write_text(original, encoding="utf-8")
    monkeypatch.setattr(legacy_module, "load_model_download_settings", lambda: {"registry_path": str(ledger)})
    if alias == "direct":
        candidate = ledger
    elif alias == "symlink":
        candidate = tmp_path / "alias.json"
        candidate.symlink_to(ledger)
    elif alias == "hardlink":
        candidate = tmp_path / "alias.json"
        os.link(ledger, candidate)
    else:
        candidate = tmp_path / "legacy.json"
        sidecar = candidate.with_suffix(".tmp" if alias == "temp" else ".backup")
        sidecar.symlink_to(ledger)
    with pytest.raises(legacy_module.RegistryValidationError, match="reserved for ModelOrchestratorService"):
        legacy_module.LLMRegistry(registry_path=candidate)
    assert ledger.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("suffix", [".json", ".tmp", ".backup"])
def test_installation_registry_rejects_legacy_sidecars(tmp_path, monkeypatch, suffix):
    from ai_karen_engine.config.model_download import LEGACY_PROVIDER_REGISTRY_PATH

    monkeypatch.chdir(tmp_path)
    with pytest.raises(ModelOrchestratorError) as error:
        ModelOrchestratorService({
            "models_root": str(tmp_path / "models"),
            "registry_path": str(LEGACY_PROVIDER_REGISTRY_PATH.with_suffix(suffix)),
        })
    assert error.value.code == E_SCHEMA


def test_legacy_writer_rechecks_mutable_config_before_publication(tmp_path, monkeypatch):
    from ai_karen_engine.integrations import llm_registry as legacy_module

    monkeypatch.chdir(tmp_path)
    settings = {}
    monkeypatch.setattr(legacy_module, "load_model_download_settings", lambda: settings)
    monkeypatch.setattr(legacy_module.LLMRegistry, "_register_configured_providers", lambda self: None)
    monkeypatch.setattr(legacy_module.LLMRegistry, "ensure_builtin_providers_registered", lambda self: None)
    legacy = legacy_module.LLMRegistry(registry_path=tmp_path / "custom.json")
    original = json.dumps({"test-owner/test-model": _entry("v1")})
    legacy.registry_path.write_text(original, encoding="utf-8")
    settings["registry_path"] = str(legacy.registry_path)
    legacy._save_registry()
    with pytest.raises(legacy_module.RegistryValidationError):
        legacy._save_model_registry_data({})
    with pytest.raises(legacy_module.RegistryValidationError):
        legacy.atomic_registry_update(lambda: None)
    assert legacy.registry_path.read_text(encoding="utf-8") == original


def test_registry_settings_snapshot_has_no_config_publication_or_observers(tmp_path, monkeypatch):
    from ai_karen_engine.config import config_manager
    from ai_karen_engine.config.model_download import load_model_download_settings

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_manager, "CONFIG_PATH", path)
    monkeypatch.setattr(config_manager, "notify_observers", lambda _: pytest.fail("observer called"))
    monkeypatch.delenv("KARI_MODEL_DOWNLOAD", raising=False)
    assert load_model_download_settings() == {}
    assert not path.exists()

    path.write_text(json.dumps({"model_download": {"registry_path": "first.json"}}), encoding="utf-8")
    original = path.read_bytes()
    monkeypatch.setenv("KARI_MODEL_DOWNLOAD", json.dumps({"registry_path": "override.json"}))
    assert load_model_download_settings() == {"registry_path": "override.json"}
    assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_separate_registry_instances_reload_before_snapshot_and_replace(tmp_path: Path) -> None:
    first = _service(tmp_path)
    second = _service(tmp_path)
    stale = _service(tmp_path)
    first_id = "test-owner/test-model"
    second_id = "test-owner/another-model"
    first_entry = _entry("first")
    second_entry = {**_entry("second"), "model_id": second_id}
    await first.replace_registry_entry(first_id, first_entry)
    assert await second.snapshot_registry_entry(first_id) == first_entry
    # The third instance has not refreshed since either was created.
    await stale.replace_registry_entry(second_id, second_entry)
    assert await first.snapshot_registry_entry(second_id) == second_entry
    restarted = _service(tmp_path)
    assert await restarted.snapshot_registry_entry(first_id) == first_entry
    assert await restarted.snapshot_registry_entry(second_id) == second_entry
    await second.replace_registry_entry(first_id, None)
    assert await stale.snapshot_registry_entry(first_id) is None
    assert await stale.snapshot_registry_entry(second_id) == second_entry

@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_remove_failure_retains_installation_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    service = _service(tmp_path)
    model_id = "test-owner/test-model"
    install = service.models_root / "test-model"
    install.mkdir()
    artifact = install / "weights.bin"
    artifact.write_bytes(b"weights")
    entry = {**_entry("v1"), "install_path": str(install)}
    await service.replace_registry_entry(model_id, entry)
    previous = service.registry_path.read_bytes()

    def fail_removal(path: Path) -> None:
        assert path == install
        if partial:
            artifact.unlink()
        raise PermissionError("private filesystem detail")

    monkeypatch.setattr(module.shutil, "rmtree", fail_removal)
    with pytest.raises(ModelOrchestratorError) as captured:
        await service.remove_model(model_id)

    assert captured.value.code == E_DISK
    assert "private filesystem detail" not in captured.value.message
    assert "private filesystem detail" not in str(captured.value.details)
    assert service.registry_path.read_bytes() == previous
    assert await service.snapshot_registry_entry(model_id) == entry
    assert install.is_dir()
    assert artifact.exists() is not partial


@pytest.mark.asyncio
async def test_remove_missing_artifacts_preserves_existing_detach_contract(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    model_id = "test-owner/test-model"
    install = service.models_root / "absent-model"
    await service.replace_registry_entry(
        model_id, {**_entry("v1"), "install_path": str(install)}
    )

    result = await service.remove_model(model_id)

    assert result.deleted_artifacts == []
    assert result.metadata["removed_from_registry"] is True
    assert await service.snapshot_registry_entry(model_id) is None


@pytest.mark.asyncio
async def test_remove_registry_only_does_not_delete_artifacts(tmp_path: Path) -> None:
    service = _service(tmp_path)
    model_id = "test-owner/test-model"
    install = service.models_root / "test-model"
    install.mkdir()
    artifact = install / "weights.bin"
    artifact.write_bytes(b"weights")
    await service.replace_registry_entry(
        model_id, {**_entry("v1"), "install_path": str(install)}
    )

    result = await service.remove_model(model_id, delete_files=False)

    assert result.deleted_artifacts == []
    assert result.metadata["delete_files"] is False
    assert artifact.read_bytes() == b"weights"
    assert await service.snapshot_registry_entry(model_id) is None

@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["root", "outside", "symlink", "shared", "pinned"])
async def test_removal_rejects_unsafe_or_protected_artifacts(tmp_path: Path, kind: str) -> None:
    service = _service(tmp_path)
    model_id = "test-owner/test-model"
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep"
    marker.write_text("untouched", encoding="utf-8")
    target = service.models_root / "test-model"
    if kind == "root":
        target = service.models_root
    elif kind == "outside":
        target = outside
    elif kind == "symlink":
        target.symlink_to(outside, target_is_directory=True)
    else:
        target.mkdir()
    entry = {**_entry("v1"), "install_path": str(target), "pinned": kind == "pinned"}
    await service.replace_registry_entry(model_id, entry)
    if kind == "shared":
        await service.replace_registry_entry(
            "test-owner/other",
            {"model_id": "test-owner/other", "install_path": str(target / "nested")},
        )
    previous = service.registry_path.read_bytes()
    with pytest.raises(ModelOrchestratorError):
        await service.remove_model(model_id)
    assert service.registry_path.read_bytes() == previous
    assert marker.read_text(encoding="utf-8") == "untouched"
    assert target.exists()
