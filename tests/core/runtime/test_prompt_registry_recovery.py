from __future__ import annotations

import json

import pytest

from ai_karen_engine.core.runtime.prompt.prompt_contract import PromptDefinition
from ai_karen_engine.core.runtime.prompt.prompt_registry import PromptRegistry, RegistryError


def test_prompt_registry_migrates_legacy_versions_and_quarantines_invalid_records(tmp_path) -> None:
    registry_path = tmp_path / "registry"
    registry_path.mkdir()
    (registry_path / "registry.json").write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "legacy.prompt",
                        "version": "v1",
                        "name": "Legacy prompt",
                        "description": "Legacy persisted prompt",
                        "system_instructions": "legacy",
                        "token_budget": 1024,
                        "is_default": True,
                    },
                    {
                        "prompt_id": "valid.prompt",
                        "version": "v2.3.4",
                        "name": "Valid prompt",
                        "description": "Strict semantic version",
                        "token_budget": 1024,
                    },
                    {
                        "prompt_id": "broken.prompt",
                        "version": "banana",
                        "name": "Broken prompt",
                        "description": "Must not take down the registry",
                        "token_budget": 1024,
                    },
                ],
                "active_versions": {
                    "legacy.prompt": "v1",
                    "valid.prompt": "v2.3.4",
                    "broken.prompt": "banana",
                },
            }
        ),
        encoding="utf-8",
    )

    registry = PromptRegistry(registry_path=registry_path)

    legacy = registry.get_prompt("legacy.prompt")
    assert legacy.version == "v1.0.0"
    assert registry.get_prompt("legacy.prompt", "v1.0.0") is legacy

    valid = registry.get_prompt("valid.prompt", "v2.3.4")
    assert valid.prompt_id == "valid.prompt"

    assert registry.list_versions("broken.prompt") == []

    # A stale persisted record must never prevent the canonical chat prompt
    # from being restored and resolved on first runtime use.
    builtin = registry.get_prompt("karen.chat.default", "v1.0.0")
    assert builtin.prompt_id == "karen.chat.default"


def test_prompt_registry_migrates_two_part_legacy_version(tmp_path) -> None:
    registry_path = tmp_path / "registry"
    registry_path.mkdir()
    (registry_path / "registry.json").write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "legacy.minor",
                        "version": "1.7",
                        "name": "Legacy minor",
                        "token_budget": 1024,
                    }
                ],
                "active_versions": {"legacy.minor": "1.7"},
            }
        ),
        encoding="utf-8",
    )

    registry = PromptRegistry(registry_path=registry_path)

    prompt = registry.get_prompt("legacy.minor")
    assert prompt.version == "v1.7.0"
    assert registry.get_prompt("legacy.minor", "v1.7.0") is prompt


def test_prompt_registry_round_trip_restores_lifecycle_types(tmp_path) -> None:
    registry_path = tmp_path / "registry"
    registry = PromptRegistry(registry_path=registry_path)

    builtin = registry.get_prompt("karen.chat.default", "v1.0.0")
    original_created_at = builtin.created_at
    registry._save_registry()

    reloaded = PromptRegistry(registry_path=registry_path)
    restored = reloaded.get_prompt("karen.chat.default", "v1.0.0")

    assert restored.status.value == "active"
    assert restored.created_at == original_created_at

    provenance = reloaded.get_prompt_provenance(
        "karen.chat.default",
        "v1.0.0",
    )
    assert provenance["status"] == "active"
    assert provenance["created_at"] == original_created_at.isoformat()


def test_calibration_annotation_contract_is_pinned_and_detached(tmp_path) -> None:
    registry = PromptRegistry(registry_path=tmp_path / "registry")
    prompt = registry.get_calibration_annotation_prompt()
    assert prompt.prompt_id == "karen.knowledge.calibration_annotation"
    assert prompt.version == "v1.0.0"
    assert prompt.metadata["execution_authority"] == "none"
    assert prompt.metadata["persistence_authority"] == "none"
    assert prompt.allowed_overrides == []
    assert prompt.tool_contracts == []
    schema = prompt.output_schema
    assert schema["required"] == ["source_digest", "annotations"]
    assert schema["additionalProperties"] is False
    row = schema["properties"]["annotations"]["items"]
    assert row["required"] == ["ref", "role", "level"]
    assert row["additionalProperties"] is False
    assert row["properties"]["role"]["enum"] == ["title", "section_header", "text"]

    prompt.system_instructions = "tampered detached copy"
    prompt.output_schema.clear()
    pinned = registry.get_calibration_annotation_prompt()
    assert pinned.system_instructions != prompt.system_instructions
    assert pinned.output_schema

    registry.register_prompt(PromptDefinition(
        prompt_id=pinned.prompt_id, version="v2.0.0", name="Unqualified revision",
        system_instructions="not v1", is_default=True,
    ))
    assert registry.get_prompt(pinned.prompt_id).version == "v2.0.0"
    assert registry.get_calibration_annotation_prompt().version == "v1.0.0"


@pytest.mark.parametrize("change", ["instructions", "schema", "metadata", "status"])
def test_calibration_annotation_contract_rejects_same_version_drift(tmp_path, change) -> None:
    path = tmp_path / "registry"
    registry = PromptRegistry(registry_path=path)
    prompt = registry.get_prompt("karen.knowledge.calibration_annotation", "v1.0.0")
    if change == "instructions":
        prompt.system_instructions = "changed"
    elif change == "schema":
        prompt.output_schema.clear()
    elif change == "metadata":
        prompt.metadata["execution_authority"] = "granted"
    else:
        from ai_karen_engine.core.runtime.prompt.prompt_contract import PromptLifecycleStatus
        prompt.status = PromptLifecycleStatus.DRAFT
    with pytest.raises(RegistryError, match="calibration annotation prompt contract mismatch"):
        registry.get_calibration_annotation_prompt()
    registry._save_registry()
    reloaded = PromptRegistry(registry_path=path)
    with pytest.raises(RegistryError, match="calibration annotation prompt contract mismatch"):
        reloaded.get_calibration_annotation_prompt()
