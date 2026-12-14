"""Model discovery projections must remain generated, atomic, and non-authoritative."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.model_runtime import model_registry_writer as writer
from ai_karen_engine.core.model_runtime import model_discovery_service as discovery


ROOT = Path(__file__).resolve().parents[3]


def test_root_snapshot_is_not_tracked():
    result = subprocess.run(
        ["git", "ls-files", "--", "model_registry.json"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    assert result.stdout == ""
    assert (ROOT / "docs/archive/runtime-refactor/model_registry.json.txt").is_file()


@pytest.fixture
def discovered(monkeypatch):
    calls = []
    model = SimpleNamespace(
        name="example", path="/fixture/example", model_format="transformers",
        model_id="fixture/example", preferred_runtime="builtin_transformers",
    )

    def get_all_models(*, force_refresh):
        calls.append(force_refresh)
        return [model]

    monkeypatch.setattr(discovery, "get_model_discovery_service",
                        lambda: SimpleNamespace(get_all_models=get_all_models))
    monkeypatch.delenv("KARI_MODEL_REGISTRY", raising=False)
    return calls


def test_default_flat_snapshot_uses_owned_cache_path(tmp_path, monkeypatch, discovered):
    monkeypatch.chdir(tmp_path)
    config = json.loads(
        (ROOT / "config_assets/model_runtime_discovery.json").read_text(encoding="utf-8")
    )
    monkeypatch.setattr(writer, "load_model_runtime_discovery_config", lambda: config)
    path = writer.sync_model_registry_cache(emit_events=False)
    assert path == Path("models/.runtime_registry/model_registry.json")
    assert json.loads(path.read_text()) == [{
        "name": "example", "path": "/fixture/example", "type": "transformers",
        "source": "local", "model_id": "fixture/example",
    }]
    assert discovered == [True]
    assert not Path("model_registry.json").exists()


def test_explicit_and_environment_override_precedence(tmp_path, monkeypatch, discovered):
    env_path = tmp_path / "external" / "flat.json"
    explicit = tmp_path / "explicit.json"
    monkeypatch.setenv("KARI_MODEL_REGISTRY", str(env_path))
    assert writer.sync_model_registry_cache(explicit, emit_events=False) == explicit
    assert not env_path.exists()
    assert writer.sync_model_registry_cache(emit_events=False, force_refresh=False) == env_path
    assert json.loads(explicit.read_text()) == json.loads(env_path.read_text())
    assert discovered == [True, False]


def test_compatibility_fallback_follows_configured_cache_directory(tmp_path, monkeypatch, discovered):
    monkeypatch.setattr(writer, "load_model_runtime_discovery_config", lambda: {
        "cache": {"path": str(tmp_path / "cache" / "structured.json")},
    })
    assert writer.sync_model_registry_cache(emit_events=False) == tmp_path / "cache" / "model_registry.json"


@pytest.mark.parametrize("projection", ["flat", "structured"])
def test_failed_atomic_publication_keeps_previous_snapshot(tmp_path, monkeypatch, discovered, projection):
    target = tmp_path / "snapshot.json"
    target.write_text('{"old": true}', encoding="utf-8")

    def fail_replace(*_args):
        raise OSError("publication failed")

    monkeypatch.setattr(writer.os, "replace", fail_replace)
    with pytest.raises(OSError, match="publication failed"):
        if projection == "flat":
            writer.sync_model_registry_cache(target, emit_events=False)
        else:
            writer.write_model_registry_cache([], {"cache": {"path": str(target)}})
    assert json.loads(target.read_text()) == {"old": True}
    assert list(tmp_path.iterdir()) == [target]


def test_structured_projection_preserves_schema(tmp_path):
    target = tmp_path / "structured.json"
    config = {"schema_version": 2, "model_roots": ["models"], "cache": {"path": str(target)}}
    assert writer.write_model_registry_cache([{"model_id": "fixture"}], config) == target
    result = json.loads(target.read_text())
    assert result["schema_version"] == 2
    assert result["source_roots"] == ["models"]
    assert result["models"] == [{"model_id": "fixture"}]
    assert result["generated_at"]


def test_no_unreviewed_literal_root_registry_references():
    """Find displaced-path references in tracked text, not untracked local state."""
    result = subprocess.run(
        ["git", "grep", "-I", "-l", "-z", "-F", "-e", "model_registry.json",
         "--", ".", ":(exclude)tests/core/model_runtime/test_model_registry_writer.py",
         ":(exclude)src/ai_karen_engine/core/model_runtime/model_registry_writer.py",
         ":(exclude).gitignore"],
        cwd=ROOT, capture_output=True,
    )
    assert result.returncode in (0, 1), result.stderr.decode(errors="replace")
    reviewed_paths = (
        "docs/archive/runtime-refactor/model_registry.json.txt",
        "models/.runtime_registry/model_registry.json",
        "server/model_registry.json",
    )
    unresolved = []
    for raw in result.stdout.split(b"\x00"):
        if not raw:
            continue
        relative = os.fsdecode(raw)
        source = (ROOT / relative).read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(source.splitlines(), start=1):
            for reviewed in reviewed_paths:
                line = line.replace(reviewed, "")
            if "model_registry.json" in line:
                unresolved.append(f"{relative}:{number}")
    assert not unresolved, "Review displaced flat-registry references:\n" + "\n".join(unresolved)
