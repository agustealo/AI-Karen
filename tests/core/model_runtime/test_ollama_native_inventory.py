"""Regression proof for Ollama native model inventory endpoints."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.integrations.providers.ollama_provider import OllamaProvider


@pytest.mark.parametrize(
    "configured,expected",
    [
        ("http://host.docker.internal:11434", "http://host.docker.internal:11434/api"),
        ("http://host.docker.internal:11434/v1", "http://host.docker.internal:11434/api"),
        ("http://host.docker.internal:11434/v1/", "http://host.docker.internal:11434/api"),
        ("http://ollama:11434", "http://ollama:11434/api"),
        ("http://ollama:11434/api", "http://ollama:11434/api"),
    ],
)
def test_ollama_native_api_normalization(configured: str, expected: str) -> None:
    assert OllamaProvider._normalize_base_url(configured) == expected


def test_all_installed_ollama_models_are_returned_with_exact_tags() -> None:
    provider = OllamaProvider(
        base_url="http://host.docker.internal:11434/v1",
        max_retries=0,
    )
    requested_urls: list[str] = []

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {
                "models": [
                    {"name": "deepseek-r1:1.5b"},
                    {"name": "qwen2.5:7b"},
                    {"model": "llama3.2:latest"},
                ]
            }

    provider._requests = SimpleNamespace(
        get=lambda url, timeout: (requested_urls.append(url), Response())[1],
        exceptions=SimpleNamespace(RequestException=Exception),
    )

    assert provider.get_models() == [
        "deepseek-r1:1.5b",
        "qwen2.5:7b",
        "llama3.2:latest",
    ]
    assert requested_urls == ["http://host.docker.internal:11434/api/tags"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("a" * 64, "a" * 64),
        ("sha256:" + "B" * 64, "b" * 64),
        (None, None),
        ("a" * 63, None),
        ("g" * 64, None),
        (True, None),
        ({"digest": "a" * 64}, None),
        (" " + "a" * 64, None),
    ],
)
def test_native_revision_observation_preserves_only_valid_digest(
    monkeypatch, raw, expected,
) -> None:
    provider = OllamaProvider(base_url="http://ollama:11434")
    calls = []

    def read(path):
        calls.append(path)
        return {"models": [{"name": "example:latest", "digest": raw,
                            "semantic_verification_qualified": True}]}

    monkeypatch.setattr(provider, "_request", read)
    records = provider.get_model_revision_observations()
    assert calls == ["/tags"]
    assert len(records) == 1
    assert records[0].model_id == "example:latest"
    assert records[0].manifest_sha256 == expected
    assert not hasattr(records[0], "semantic_verification_qualified")


@pytest.mark.parametrize("models", [
    [{"name": "example:latest", "digest": "a" * 64},
     {"name": "example:latest", "digest": "b" * 64}],
    [{"name": "example:latest", "digest": "a" * 64},
     {"name": "example:latest"}],
    [{"name": "example:latest", "model": "other:latest"}],
    [{"name": True}],
    [{"name": " example:latest"}],
    ["example:latest"],
])
def test_native_revision_inventory_rejects_ambiguous_records(models) -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_revision_inventory,
    )

    with pytest.raises(ValueError):
        parse_ollama_revision_inventory({"models": models})


def test_native_revision_inventory_deduplicates_identical_observations() -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_revision_inventory,
    )

    record = {"model": "namespace/example:latest", "digest": "a" * 64}
    assert len(parse_ollama_revision_inventory({"models": [record, record]})) == 1


@pytest.mark.parametrize("payload", [None, {}, {"models": {}}, {"models": [], "error": "private"}])
def test_native_revision_inventory_rejects_invalid_envelope(payload) -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_revision_inventory,
    )

    with pytest.raises(ValueError):
        parse_ollama_revision_inventory(payload)


def test_native_revision_read_propagates_transport_failure(monkeypatch) -> None:
    provider = OllamaProvider(base_url="http://ollama:11434")

    def unavailable(path):
        raise ConnectionError("daemon unavailable")

    monkeypatch.setattr(provider, "_request", unavailable)
    with pytest.raises(ConnectionError):
        provider.get_model_revision_observations()
