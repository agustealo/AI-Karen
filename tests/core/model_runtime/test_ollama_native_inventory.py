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



@pytest.mark.parametrize("source,path", [("installed", "tags"), ("running", "ps")])
@pytest.mark.parametrize("change", [None, "replace", "disable", "destination", "replace_back"])
def test_registry_fences_native_revision_read(monkeypatch, change, source, path) -> None:
    from dataclasses import replace

    from ai_karen_engine.core.model_runtime import provider_execution
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    calls = []

    def read(url):
        calls.append(url)
        if change == "replace":
            registry.register_provider_endpoint(replace(endpoint, default_model="replacement"))
        elif change == "disable":
            registry.register_provider_endpoint(replace(endpoint, enabled=False))
        elif change == "destination":
            monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11435/v1")
        elif change == "replace_back":
            registry.register_provider_endpoint(replace(endpoint, default_model="replacement"))
            registry.register_provider_endpoint(endpoint)
        return {"models": [{"name": "example:latest", "digest": "a" * 64}]}

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", read)
    if change is None:
        bound = registry.observe_ollama_model_revisions(endpoint, source=source)
        assert bound.is_current(registry)
        assert len(bound.observations) == 1
        assert bound.observations[0].manifest_sha256 == "a" * 64
        registry.register_provider_endpoint(replace(endpoint, default_model="later"))
        assert not bound.is_current(registry)
    else:
        with pytest.raises(provider_execution.ProviderExecutionError,
                           match="revision_inventory_registration_changed"):
            registry.observe_ollama_model_revisions(endpoint, source=source)
    assert calls == [f"http://127.0.0.1:11434/api/{path}"]


@pytest.mark.parametrize("condition", ["tenant", "credential", "external", "disabled", "unregistered", "unsupported_path", "unsafe_url"])
def test_registry_revision_read_rejects_ineligible_endpoint_before_io(monkeypatch, condition) -> None:
    from dataclasses import replace

    from ai_karen_engine.core.model_runtime import provider_execution
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    if condition == "tenant":
        endpoint = replace(endpoint, tenant_scoped=True)
    elif condition == "credential":
        endpoint = replace(endpoint, api_key_env="TEST_OLLAMA_KEY")
    elif condition == "external":
        monkeypatch.setenv("OLLAMA_BASE_URL", "https://external.example/v1")
    elif condition == "disabled":
        endpoint = replace(endpoint, enabled=False)
    elif condition == "unsupported_path":
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/custom")
    elif condition == "unsafe_url":
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://169.254.169.254/v1")
    else:
        endpoint = replace(endpoint, default_model="not-registered")
    if condition != "unregistered":
        registry.register_provider_endpoint(endpoint)

    def forbidden(*args, **kwargs):
        pytest.fail("ineligible endpoint reached inventory transport")

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", forbidden)
    with pytest.raises(provider_execution.ProviderExecutionError, match="revision_inventory_"):
        registry.observe_ollama_model_revisions(endpoint)



@pytest.mark.parametrize(
    "age,max_age,expected",
    [
        (0.0, 30.0, True),
        (30.0, 30.0, True),
        (30.01, 30.0, False),
        (-1.0, 30.0, False),
        (2.0, 1.0, False),
        (0.0, 0.0, False),
        (0.0, -1.0, False),
        (0.0, 31.0, False),
        (0.0, float("inf"), False),
        (0.0, float("nan"), False),
    ],
)
def test_bound_revision_inventory_requires_freshness(monkeypatch, age, max_age, expected):
    from dataclasses import replace

    from ai_karen_engine.core.model_runtime import ollama_model_inventory, provider_execution
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    monkeypatch.setattr(
        provider_execution, "read_provider_inventory_json",
        lambda url: {"models": [{"name": "example:latest", "digest": "a" * 64}]},
    )
    bound = registry.observe_ollama_model_revisions(endpoint)
    bound = replace(bound, observed_monotonic=100.0)
    monkeypatch.setattr(ollama_model_inventory.time, "monotonic", lambda: 100.0 + age)
    assert bound.is_current(registry, max_age_seconds=max_age) is expected
    assert not bound.is_current(ProviderRegistryService(), max_age_seconds=max_age)



@pytest.mark.parametrize("elapsed", [0.0, 30.0, 30.01])
def test_registry_revision_freshness_includes_retrieval(monkeypatch, elapsed):
    from ai_karen_engine.core.model_runtime import provider_execution, provider_registry_service

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = provider_registry_service.ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    now = [100.0]
    monkeypatch.setattr(provider_registry_service.time, "monotonic", lambda: now[0])

    def read(url):
        now[0] += elapsed
        return {"models": [{"name": "example:latest", "digest": "a" * 64}]}

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", read)
    if elapsed > 30.0:
        with pytest.raises(provider_execution.ProviderExecutionError,
                           match="revision_inventory_expired_or_changed"):
            registry.observe_ollama_model_revisions(endpoint)
    else:
        bound = registry.observe_ollama_model_revisions(endpoint)
        assert bound.observed_monotonic == 100.0
        assert bound.is_current(registry)


def test_registry_revision_read_rejects_unknown_source_before_io(monkeypatch):
    from ai_karen_engine.core.model_runtime import provider_execution
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None

    def forbidden(*args, **kwargs):
        pytest.fail("unknown inventory source reached transport")

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", forbidden)
    with pytest.raises(provider_execution.ProviderExecutionError, match="revision_inventory_not_eligible"):
        registry.observe_ollama_model_revisions(endpoint, source="unknown")


@pytest.mark.parametrize(
    "observed,max_age,started,completed,current,expected,fence_calls",
    [
        (100.0, 30.0, 129.99, 130.01, True, False, 1),
        (100.0, 30.0, 129.99, 130.0, True, True, 1),
        (100.0, 30.0, 130.0, 130.0, True, True, 1),
        (100.0, 30.0, 130.01, 130.01, True, False, 0),
        (100.0, 30.0, 101.0, 100.5, True, False, 1),
        (100.0, 30.0, 101.0, 102.0, False, False, 1),
        (100.0, True, 100.0, 100.0, True, False, 0),
        (100.0, None, 100.0, 100.0, True, False, 0),
        (100.0, "30", 100.0, 100.0, True, False, 0),
        (100.0, 10**400, 100.0, 100.0, True, False, 0),
        (100.0, float("nan"), 100.0, 100.0, True, False, 0),
        (100.0, float("inf"), 100.0, 100.0, True, False, 0),
        (True, 30.0, 100.0, 100.0, True, False, 0),
        (None, 30.0, 100.0, 100.0, True, False, 0),
        (10**400, 30.0, 100.0, 100.0, True, False, 0),
        (float("nan"), 30.0, 100.0, 100.0, True, False, 0),
        (101.0, 30.0, 100.0, 100.0, True, False, 0),
        (100.0, 1, 100.0, 101.0, True, True, 1),
    ],
)
def test_bound_revision_inventory_rechecks_freshness_after_registration(
    monkeypatch, observed, max_age, started, completed, current, expected, fence_calls,
):
    from ai_karen_engine.core.model_runtime import ollama_model_inventory as inventory

    now = [started]
    calls = []
    registry = object()
    fence = object()
    bound = inventory.BoundOllamaRevisionInventory(
        fence=fence, observations=(), observed_monotonic=observed,
    )
    monkeypatch.setattr(inventory.time, "monotonic", lambda: now[0])

    def check_registration(actual_registry, actual_fence):
        assert actual_registry is registry
        assert actual_fence is fence
        calls.append(True)
        now[0] = completed
        return current

    monkeypatch.setattr(inventory, "ollama_revision_inventory_fence_is_current", check_registration)
    assert bound.is_current(registry, max_age_seconds=max_age) is expected
    assert len(calls) == fence_calls

@pytest.mark.parametrize(
    "size,vram,context,placement,expected_size,expected_vram,expected_context",
    [
        (100, 0, 2048, "no_reported_vram", 100, 0, 2048),
        (100, 50, 4096, "partial_reported_bytes_in_vram", 100, 50, 4096),
        (100, 100, 4096, "all_reported_bytes_in_vram", 100, 100, 4096),
        (100, 101, 0, "unknown", 100, None, None),
        (True, False, True, "unknown", None, None, None),
        (None, None, None, "unknown", None, None, None),
        (10**100, -1, 10**100, "unknown", None, None, None),
        ("100", 50, "4096", "unknown", None, 50, None),
    ],
)
def test_running_inventory_optional_allocation_is_bounded(
    size, vram, context, placement, expected_size, expected_vram, expected_context,
):
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_running_inventory,
    )

    row, = parse_ollama_running_inventory({"models": [{
        "name": "example:latest", "digest": "a" * 64,
        "size": size, "size_vram": vram, "context_length": context,
        "processor": "GPU", "untrusted": "not retained",
    }]})
    assert row.manifest_sha256 == "a" * 64
    assert row.reported_size_bytes == expected_size
    assert row.reported_vram_bytes == expected_vram
    assert row.reported_context_length == expected_context
    assert row.reported_memory_placement == placement
    assert not hasattr(row, "processor")
    assert not hasattr(row, "untrusted")


def test_running_inventory_conflicting_optional_fields_remain_unknown():
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        parse_ollama_running_inventory,
    )

    first = {"name": "example:latest", "digest": "a" * 64,
             "size": 100, "size_vram": 25, "context_length": 2048}
    second = {**first, "size_vram": 100, "context_length": 4096}
    row, = parse_ollama_running_inventory({"models": [first, second, first]})
    assert row.reported_size_bytes == 100
    assert row.reported_vram_bytes is None
    assert row.reported_context_length is None
    assert row.reported_memory_placement == "unknown"
    with pytest.raises(ValueError, match="conflicting Ollama revision records"):
        parse_ollama_running_inventory({"models": [
            first, {**second, "digest": "b" * 64},
        ]})


def test_running_diagnostics_reuse_fenced_read_and_never_claim_execution_device(monkeypatch):
    from dataclasses import replace
    from ai_karen_engine.core.model_runtime import provider_execution
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    calls = []

    def read(url):
        calls.append(url)
        return {"models": [{"name": "example:latest", "digest": "a" * 64,
                            "size": 100, "size_vram": 50, "context_length": 4096}]}

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", read)
    running = registry.observe_ollama_model_revisions(endpoint, source="running")
    report = running.running_model_diagnostics(registry, model_id="example:latest")
    assert report == {
        "status": "observed",
        "scope": "native_inventory_boundary_not_effective_request_context",
        "model_listed": True,
        "reported_size_bytes": 100,
        "reported_vram_bytes": 50,
        "reported_context_length": 4096,
        "reported_memory_placement": "partial_reported_bytes_in_vram",
        "execution_device_proven": False,
        "effective_request_context_proven": False,
    }
    absent = running.running_model_diagnostics(registry, model_id="other:latest")
    assert absent["model_listed"] is False
    assert absent["reported_memory_placement"] == "unknown"
    assert calls == ["http://127.0.0.1:11434/api/ps"]
    installed = registry.observe_ollama_model_revisions(endpoint)
    assert installed.running_models is None
    assert installed.running_model_diagnostics(registry, model_id="example:latest")["status"] == "unavailable"
    stale = replace(running, observed_monotonic=running.observed_monotonic - 31)
    assert stale.running_model_diagnostics(registry, model_id="example:latest")["status"] == "unavailable"
    registry.register_provider_endpoint(replace(endpoint, default_model="changed"))
    assert running.running_model_diagnostics(registry, model_id="example:latest")["status"] == "unavailable"
    assert calls == ["http://127.0.0.1:11434/api/ps", "http://127.0.0.1:11434/api/tags"]

