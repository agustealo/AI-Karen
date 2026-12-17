"""Controlled transport and publication tests; no real-model or DB qualification."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from ai_karen_engine.core.model_runtime.management.model_orchestrator_service import (
    DownloadRequest,
    ModelOrchestratorService,
)
from ai_karen_engine.core.model_runtime.model_artifact_identity import (
    CheckpointIntegrityError,
    observe_snapshot,
)
from ai_karen_engine.core.model_runtime.model_download_publication_recovery import (
    ModelDownloadPublicationRecoveryStore,
)

REVISION = "a" * 40


@pytest.fixture
def installation(tmp_path, monkeypatch):
    from ai_karen_engine.core.model_runtime.management import direct_https_model_transport

    root = tmp_path / "models"
    registry = root / "llm_registry.json"
    orchestrator = ModelOrchestratorService({"models_root": str(root), "registry_path": str(registry)})

    def transfer(*, directory, **kwargs):
        (directory / "config.json").write_text("{}", encoding="utf-8")
        (directory / "model.safetensors").write_bytes(b"model weights")

    monkeypatch.setattr(direct_https_model_transport, "download_direct_https", transfer)
    monkeypatch.setattr(ModelOrchestratorService, "_get_hf_api", lambda self: MagicMock(
        model_info=MagicMock(side_effect=RuntimeError("offline fixture"))
    ))

    async def provision(model_id, *, governed=True):
        if not governed:
            result = await orchestrator.download_model(DownloadRequest(
                model_id=model_id, revision=REVISION, download_method="direct_https",
            ))
            return Path(result.install_path)
        stage_root = tmp_path / "stage"
        staging = ModelOrchestratorService({"models_root": str(stage_root / "models")})
        result = await staging.download_model(DownloadRequest(
            model_id=model_id, revision=REVISION, download_method="direct_https",
        ))
        final = root / "transformers" / model_id.replace("/", "--") / REVISION
        recovery = ModelDownloadPublicationRecoveryStore()
        journal = recovery.create_journal(
            stage_root=stage_root, staged_path=Path(result.install_path), final_path=final,
            job_id="mdl-test", source_lease_token=str(uuid.uuid4()), model_id=model_id,
            result_payload={}, prior_registry_entry=None,
            base_registry_entry=await staging.snapshot_registry_entry(model_id),
        )
        recovery.promote(journal=journal, staged_path=Path(result.install_path))
        await orchestrator.replace_registry_entry(model_id, journal.expected_registry_entry)
        with pytest.raises(CheckpointIntegrityError):
            orchestrator.verify_checkpoint(model_id, final)
        # Controlled publication boundary only; production completion uses the DB lease.
        recovery.cleanup_committed(journal=journal, stage_root=stage_root)
        return final

    return SimpleNamespace(root=root, registry=registry, orchestrator=orchestrator, provision=provision)


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", ["distilbert/distilbert-base-uncased", "sentence-transformers/all-MiniLM-L6-v2"])
async def test_governed_checkpoint_survives_restart(installation, model_id):
    source = await installation.provision(model_id)
    reopened = ModelOrchestratorService({
        "models_root": str(installation.root), "registry_path": str(installation.registry),
    })
    identity = reopened.verify_checkpoint(model_id, source)
    assert identity is not None
    assert identity.repository_id == model_id
    assert identity.revision == REVISION
    assert identity.provenance == "governed_installation"
    assert identity.observation.sha256 == observe_snapshot(source).sha256


@pytest.mark.asyncio
async def test_transport_fixture_does_not_claim_governed_installation(installation):
    model_id = "distilbert/distilbert-base-uncased"
    source = await installation.provision(model_id, governed=False)
    assert installation.orchestrator.verify_checkpoint(model_id, source).provenance == "pinned_transport_observed"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["modified", "replaced", "extra", "symlink", "revision", "repository", "bad_digest", "bad_publication"])
async def test_checkpoint_integrity_fails_closed(installation, mutation):
    model_id = "distilbert/distilbert-base-uncased"
    source = await installation.provision(model_id)
    entry = await installation.orchestrator.snapshot_registry_entry(model_id)
    weights = source / "model.safetensors"
    if mutation == "modified":
        weights.write_bytes(b"other weights")
    elif mutation == "replaced":
        weights.unlink()
        weights.write_bytes(b"new weights")
    elif mutation == "extra":
        (source / "unrecorded.json").write_text("{}", encoding="utf-8")
    elif mutation == "symlink":
        outside = source.parent / "outside"
        outside.write_bytes(weights.read_bytes())
        weights.unlink()
        weights.symlink_to(outside)
    elif mutation == "revision":
        entry["revision"] = "b" * 40
    elif mutation == "repository":
        entry["repository"] = "different"
    elif mutation == "bad_digest":
        entry["artifact_sha256"] = "not-a-digest"
    elif mutation == "bad_publication":
        entry["_karen_publication"] = {"publication_id": "forged"}
    await installation.orchestrator.replace_registry_entry(model_id, entry)
    with pytest.raises(CheckpointIntegrityError):
        installation.orchestrator.verify_checkpoint(model_id, source)


@pytest.mark.asyncio
async def test_arbitrary_directory_and_legacy_record_have_no_checkpoint(installation, tmp_path):
    model_id = "distilbert/distilbert-base-uncased"
    arbitrary = tmp_path / REVISION
    arbitrary.mkdir()
    (arbitrary / "config.json").write_text("{}", encoding="utf-8")
    assert installation.orchestrator.verify_checkpoint(model_id, arbitrary) is None
    source = await installation.provision(model_id)
    entry = await installation.orchestrator.snapshot_registry_entry(model_id)
    entry.pop("artifact_sha256")
    await installation.orchestrator.replace_registry_entry(model_id, entry)
    assert installation.orchestrator.verify_checkpoint(model_id, source) is None


@pytest.mark.asyncio
async def test_symlinked_or_outside_installation_path_is_rejected(installation, tmp_path):
    model_id = "distilbert/distilbert-base-uncased"
    source = await installation.provision(model_id)
    outside = tmp_path / "outside"
    source.rename(outside)
    source.symlink_to(outside, target_is_directory=True)
    with pytest.raises(CheckpointIntegrityError):
        installation.orchestrator.verify_checkpoint(model_id, source)
    entry = await installation.orchestrator.snapshot_registry_entry(model_id)
    entry["install_path"] = str(outside)
    await installation.orchestrator.replace_registry_entry(model_id, entry)
    with pytest.raises(CheckpointIntegrityError):
        installation.orchestrator.verify_checkpoint(model_id, outside)


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id,dimension", [
    ("distilbert/distilbert-base-uncased", 768),
    ("sentence-transformers/all-MiniLM-L6-v2", 384),
])
@pytest.mark.parametrize("mutation", ["weights", "detach", "receipt", "corrupt", "deleted_ledger", "authority_switch", "inflight_detach"])
async def test_loaded_identity_single_batch_cache_and_mutation(installation, monkeypatch, tmp_path, model_id, dimension, mutation):
    from ai_karen_engine.core.intelligence.ml.encoders import distilbert as module
    from ai_karen_engine.core.intelligence.ml.distilbert_config import DistilBertConfig
    from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry

    source = await installation.provision(model_id)
    from ai_karen_engine.core.model_runtime.management import model_orchestrator_service as owner_module

    settings = {"models_root": str(installation.root), "registry_path": str(installation.registry)}
    monkeypatch.setattr(owner_module, "load_model_download_settings", lambda: dict(settings))
    # An older SHA directory and unmanaged alias both precede the verified
    # snapshot in legacy discovery. Neither may shadow the selected receipt.
    older = source.parent / ("0" * 40)
    older.mkdir()
    (older / "config.json").write_text("{}", encoding="utf-8")
    alias = installation.root / "transformers" / model_id
    alias.mkdir(parents=True)
    (alias / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(module, "_ensure_transformers_stack", lambda: True)
    monkeypatch.setattr(module, "torch", None)
    fake_model = MagicMock()
    fake_model.config.hidden_size = dimension
    monkeypatch.setattr(module, "AutoModel", MagicMock(from_pretrained=MagicMock(return_value=fake_model)))
    monkeypatch.setattr(module, "AutoTokenizer", MagicMock())
    encoder = module.DistilBertSemanticEncoder(
        DistilBertConfig(model_name=model_id, local_model_root=str(installation.root / "transformers")),
        registry=MLModelRegistry(str(tmp_path / "ml-registry")),
    )
    assert encoder._loaded_model_source == source
    module.AutoModel.from_pretrained.assert_called_once_with(str(source), local_files_only=True)
    encoder._generate_embedding = AsyncMock(return_value=[1.0] * dimension)
    fresh = await encoder.encode("request")
    assert fresh.model_version == REVISION
    assert fresh.metadata["artifact_digest_verified"] is True
    assert fresh.dimensions == fresh.metadata["embedding_dimension"] == dimension
    assert fresh.metadata["artifact_sha256"] == (await encoder.metadata())["artifact_sha256"]
    # The existing cache has no active writer. Inject the original observation
    # to exercise defensive read behavior without enabling cross-tenant caching.
    encoder.cache[encoder._get_cache_key("request")] = fresh
    cached = (await encoder.encode_batch(["request"]))[0]
    assert cached == fresh
    assert cached is not fresh
    assert encoder._generate_embedding.await_count == 1
    # An unrelated model publication must not invalidate this selected receipt.
    await installation.orchestrator.replace_registry_entry(
        "other/model", {"model_id": "other/model", "install_path": str(source.parent / "other")}
    )
    assert (await encoder.encode("request")) == fresh
    assert encoder._generate_embedding.await_count == 1

    weights = source / "model.safetensors"
    if mutation == "weights":
        weights.unlink()
        weights.write_bytes(b"replacement")
    elif mutation == "detach":
        await installation.orchestrator.replace_registry_entry(model_id, None)
    elif mutation == "receipt":
        entry = await installation.orchestrator.snapshot_registry_entry(model_id)
        entry["_karen_publication"]["publication_id"] = str(uuid.uuid4())
        await installation.orchestrator.replace_registry_entry(model_id, entry)
    elif mutation == "corrupt":
        installation.registry.write_text("{", encoding="utf-8")
    elif mutation == "deleted_ledger":
        installation.registry.unlink()
    elif mutation == "authority_switch":
        replacement = installation.root / "new-installation-ledger.json"
        replacement.write_bytes(installation.registry.read_bytes())
        settings["registry_path"] = str(replacement)
        assert installation.registry.exists()
    elif mutation == "inflight_detach":
        async def generate_then_detach(_text):
            await installation.orchestrator.replace_registry_entry(model_id, None)
            return [1.0] * dimension
        encoder._generate_embedding.side_effect = generate_then_detach
    if mutation != "weights":
        assert weights.read_bytes() == b"model weights"
    failed = await encoder.encode("uncached request" if mutation == "inflight_detach" else "request")
    assert failed.fallback_used is True
    assert failed.model_version == ""
    assert failed.metadata["artifact_digest_verified"] is False
    assert (await encoder.metadata())["model_version"] == ""
    assert not encoder.cache
    assert encoder._generate_embedding.await_count == (2 if mutation == "inflight_detach" else 1)


@pytest.mark.asyncio
async def test_selected_invalid_checkpoint_cannot_fall_through_to_alias(installation, monkeypatch):
    from ai_karen_engine.core.model_runtime.management import model_orchestrator_service as owner_module

    model_id = "distilbert/distilbert-base-uncased"
    source = await installation.provision(model_id)
    monkeypatch.setattr(owner_module, "load_model_download_settings", lambda: {
        "models_root": str(installation.root), "registry_path": str(installation.registry),
    })
    alias = installation.root / "transformers" / model_id
    alias.mkdir(parents=True)
    (alias / "config.json").write_text("{}", encoding="utf-8")
    (source / "model.safetensors").write_bytes(b"tampered")
    with pytest.raises(CheckpointIntegrityError):
        ModelOrchestratorService.verify_local_checkpoint(model_id)
