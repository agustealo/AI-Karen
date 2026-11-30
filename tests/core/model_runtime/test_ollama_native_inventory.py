"""Regression proof for Ollama native model inventory endpoints."""

from __future__ import annotations

import json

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


def test_all_installed_ollama_models_are_returned_with_exact_tags(monkeypatch) -> None:
    provider = OllamaProvider(
        base_url="http://host.docker.internal:11434/v1",
        max_retries=0,
    )
    requested_urls: list[str] = []

    from ai_karen_engine.core.model_runtime import provider_execution

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, limit):
            assert limit == 4 * 1024 * 1024 + 1
            return json.dumps({"models": [
                {"name": "deepseek-r1:1.5b"},
                {"name": "qwen2.5:7b"},
                {"model": "llama3.2:latest"},
            ]}).encode()

    def open_request(request, timeout):
        requested_urls.append(request.full_url)
        return Response()

    monkeypatch.setattr(provider_execution, "_open_provider_request", open_request)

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

    monkeypatch.setattr(provider, "_read_native_inventory", lambda: read("/tags"))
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

    monkeypatch.setattr(provider, "_read_native_inventory", lambda: unavailable("/tags"))
    with pytest.raises(ConnectionError):
        provider.get_model_revision_observations()


@pytest.mark.parametrize("url", [
    "http://169.254.169.254",
    "http://user:password@ollama",
    "http://2852039166",
])
def test_native_inventory_rejects_unsafe_destination(monkeypatch, url) -> None:
    from ai_karen_engine.core.model_runtime import provider_execution

    def forbidden(*args, **kwargs):
        pytest.fail("unsafe inventory reached transport")

    monkeypatch.setattr(provider_execution, "_open_provider_request", forbidden)
    provider = OllamaProvider(base_url=url)
    with pytest.raises(provider_execution.ProviderExecutionError, match="provider_destination_not_allowed"):
        provider.get_model_revision_observations()


def test_native_inventory_rejects_oversized_response(monkeypatch) -> None:
    from ai_karen_engine.core.model_runtime import provider_execution

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, limit):
            return b"x" * limit

    monkeypatch.setattr(provider_execution, "_open_provider_request", lambda *a, **kw: Response())
    with pytest.raises(provider_execution.ProviderExecutionError, match="provider_inventory_response_too_large"):
        OllamaProvider(base_url="http://ollama:11434").get_models()



@pytest.mark.parametrize("extra", [0, 1])
def test_revision_inventory_record_count_boundary(extra: int) -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        MAX_REVISION_INVENTORY_RECORDS,
        parse_ollama_revision_inventory,
    )

    records = [
        {"name": f"model-{index}:latest", "digest": "a" * 64}
        for index in range(MAX_REVISION_INVENTORY_RECORDS + extra)
    ]
    if extra:
        with pytest.raises(ValueError, match="invalid Ollama revision inventory"):
            parse_ollama_revision_inventory({"models": records})
    else:
        assert len(parse_ollama_revision_inventory({"models": records})) == len(records)


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("field", ["name", "model"])
def test_revision_inventory_model_identifier_length_boundary(field: str, extra: int) -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        MAX_REVISION_MODEL_ID_LENGTH,
        parse_ollama_revision_inventory,
    )

    name = "x" * (MAX_REVISION_MODEL_ID_LENGTH + extra)
    payload = {"models": [{field: name, "digest": "a" * 64}]}
    if extra:
        with pytest.raises(ValueError, match="invalid Ollama revision model identity"):
            parse_ollama_revision_inventory(payload)
    else:
        assert parse_ollama_revision_inventory(payload)[0].model_id == name


def test_revision_inventory_limit_applies_before_deduplication() -> None:
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        MAX_REVISION_INVENTORY_RECORDS,
        parse_ollama_revision_inventory,
    )

    record = {"name": "example:latest", "digest": "a" * 64}
    with pytest.raises(ValueError, match="invalid Ollama revision inventory"):
        parse_ollama_revision_inventory(
            {"models": [record] * (MAX_REVISION_INVENTORY_RECORDS + 1)}
        )
