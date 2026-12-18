"""Regression contracts for the real Ollama Settings-to-runtime smoke harness."""

from __future__ import annotations

import pytest

from scripts.ci.ollama_settings_live_proof import (
    LiveProofError,
    assert_default_runtime_response,
    assert_chat_catalog_matches,
    assert_inventory_matches,
    assert_saved_selection,
    installed_models,
    native_ollama_root,
)


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("http://localhost:11434", "http://localhost:11434"),
        ("http://host.docker.internal:11434/v1/", "http://host.docker.internal:11434"),
        ("http://ollama:11434/api", "http://ollama:11434"),
    ],
)
def test_ollama_native_inventory_uses_native_api(endpoint: str, expected: str) -> None:
    assert native_ollama_root(endpoint) == expected


@pytest.mark.parametrize("endpoint", [
    "file:///etc/passwd",
    "http://user:secret@localhost:11434",
    "http://localhost:11434/v1?something=1",
])
def test_discovery_probe_rejects_non_endpoint_urls(endpoint: str) -> None:
    with pytest.raises(LiveProofError):
        native_ollama_root(endpoint)


def test_native_inventory_reads_exact_installed_model_ids() -> None:
    assert installed_models({
        "models": [{"name": "smollm2:135m"}, {"model": "qwen2.5:0.5b"}],
    }) == ["smollm2:135m", "qwen2.5:0.5b"]


def test_backend_inventory_must_match_daemon_not_saved_defaults() -> None:
    native = ["smollm2:135m", "qwen2.5:0.5b"]
    assert_inventory_matches(native, {
        "provider": "ollama",
        "models": [
            {"id": "qwen2.5:0.5b", "is_installed": True},
            {"id": "smollm2:135m", "is_installed": True},
        ],
    })
    with pytest.raises(LiveProofError, match="differ"):
        assert_inventory_matches(native, {
            "provider": "ollama",
            "models": [{"id": "saved-default:fake", "is_installed": True}],
        })
    with pytest.raises(LiveProofError, match="unverified"):
        assert_inventory_matches(native, {
            "provider": "ollama",
            "models": [{"id": "smollm2:135m", "is_installed": False}],
        })


def test_settings_round_trip_requires_host_source_and_selected_model() -> None:
    response = {
        "selected_provider": "ollama",
        "selected_model": "smollm2:135m",
        "chat_response_mode": "non_streaming",
        "providers": [{
            "id": "ollama",
            "selected_model": "smollm2:135m",
            "runtime_source": "host",
            "base_url": "http://host.docker.internal:11434/v1",
        }],
    }
    endpoint = "http://host.docker.internal:11434/v1"
    assert_saved_selection(response, "smollm2:135m", expected_base_url=endpoint)
    response["providers"][0]["selected_model"] = "not-installed"
    with pytest.raises(LiveProofError):
        assert_saved_selection(response, "smollm2:135m", expected_base_url=endpoint)


@pytest.mark.parametrize("returned_endpoint", [
    None, "", 123, "http://ollama:11434/v1",
    "http://host.docker.internal:11435/v1",
    "http://host.docker.internal:11434/api",
    "https://host.docker.internal:11434/v1",
])
def test_settings_round_trip_rejects_missing_or_changed_endpoint(returned_endpoint) -> None:
    endpoint = "http://host.docker.internal:11434/v1"
    provider = {
        "id": "ollama",
        "selected_model": "smollm2:135m",
        "runtime_source": "host",
    }
    if returned_endpoint is not None:
        provider["base_url"] = returned_endpoint
    response = {
        "selected_provider": "ollama",
        "selected_model": "smollm2:135m",
        "chat_response_mode": "non_streaming",
        "providers": [provider],
    }
    with pytest.raises(LiveProofError, match="Saved Ollama endpoint did not round-trip"):
        assert_saved_selection(response, "smollm2:135m", expected_base_url=endpoint)


def test_default_runtime_must_not_relabel_fallback_as_ollama_success() -> None:
    good = {
        "content": "Hello!",
        "model": "smollm2:135m",
        "metadata": {
            "actual_provider": "ollama-local",
            "actual_model": "smollm2:135m",
            "response_source": "model",
            "fallback_level": 0,
            "degraded_mode": False,
        },
    }
    assert_default_runtime_response(good, "smollm2:135m")

    for actual_provider, actual_model, fallback_level in (
        ("fallback", "smollm2:135m", 0),
        ("ollama", "a-different-model", 0),
        ("ollama", "smollm2:135m", 1),
    ):
        changed = {
            **good,
            "metadata": {
                **good["metadata"],
                "actual_provider": actual_provider,
                "actual_model": actual_model,
                "fallback_level": fallback_level,
            },
        }
        with pytest.raises(LiveProofError):
            assert_default_runtime_response(changed, "smollm2:135m")


def test_chat_catalog_includes_all_installed_models_and_selected_default() -> None:
    native = ["goekdenizguelmez/JOSIEFIED-Qwen3:8b", "qwen2.5:7b"]
    catalog = {
        "default_provider": "ollama",
        "default_model": native[0],
        "providers": [{
            "id": "ollama",
            "selected_model": native[0],
            "models": [
                {"id": native[0], "available": True},
                {"id": native[1], "available": True},
            ],
        }],
    }
    assert_chat_catalog_matches(native, catalog, native[0])
    catalog["providers"][0]["models"] = [{"id": native[0], "available": True}]
    with pytest.raises(LiveProofError, match="differs"):
        assert_chat_catalog_matches(native, catalog, native[0])


def test_chat_catalog_rejects_saved_model_masquerading_as_installed() -> None:
    native = ["qwen2.5:7b"]
    catalog = {
        "default_provider": "ollama",
        "default_model": "removed:latest",
        "providers": [{
            "id": "ollama", "selected_model": "removed:latest",
            "models": [{"id": "removed:latest", "available": True}],
        }],
    }
    with pytest.raises(LiveProofError, match="differs"):
        assert_chat_catalog_matches(native, catalog, native[0])


def test_ollama_live_proof_mismatch_diagnostics_never_log_private_model_or_metadata() -> None:
    """CI should distinguish routing from fallback without leaking sensitive fields."""
    saved_model = "private-saved-model-sensitive"
    actual_model = "unexpected-private-model-sensitive"
    credentials = "never-print-this-token"
    response = {
        "content": "Test response (must not appear in mismatch diagnostics)",
        "model": actual_model,
        "metadata": {
            "actual_provider": "unexpected-" + credentials,
            "actual_model": actual_model,
            "response_source": credentials,
            "fallback_level": 1,
            "degraded_mode": True,
            "degradation_reason": credentials,
            "private_payload": credentials,
        },
    }
    with pytest.raises(LiveProofError, match="ignored the saved Ollama") as caught:
        assert_default_runtime_response(response, saved_model)
    message = str(caught.value)
    assert '"observed_provider_class": "other"' in message
    assert '"selected_model_matched": false' in message
    assert '"source_class": "other"' in message
    assert '"fallback_active": true' in message
    assert '"degraded": true' in message
    for forbidden in (
        credentials, saved_model, actual_model, "Test response",
    ):
        assert forbidden not in message


@pytest.mark.parametrize(
    ("returncode", "status", "expected"),
    [(22, "500", "500"), (22, "401", "401"), (28, "000", "000"),
     (22, "private-injected-value", "unknown"), (22, "999", "unknown")],
)
def test_live_http_failure_status_is_bounded(monkeypatch, returncode, status, expected):
    from types import SimpleNamespace
    from scripts.ci import ollama_settings_live_proof as proof

    def execute(args, **kwargs):
        assert args[args.index("--write-out") + 1] == "\n%{http_code}"
        return SimpleNamespace(
            returncode=returncode,
            stdout='{"detail":"private-response-body"}\n' + status,
            stderr="private-transport-error",
        )

    monkeypatch.setattr(proof.subprocess, "run", execute)
    with pytest.raises(LiveProofError) as caught:
        proof._request("http://localhost:18000/api/chat", method="POST",
                       body={}, timeout=120)
    assert str(caught.value) == (
        f"Live endpoint request failed: POST /api/chat (curl exit {returncode}; HTTP {expected})"
    )
    assert "private-" not in str(caught.value)


@pytest.mark.parametrize("status", ["200", "201", "302", "000", "unknown"])
def test_live_http_success_requires_observed_2xx(monkeypatch, status):
    from types import SimpleNamespace
    from scripts.ci import ollama_settings_live_proof as proof

    monkeypatch.setattr(
        proof.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0, stdout='{"status":"ok"}\n' + status, stderr="",
        ),
    )
    if status in {"200", "201"}:
        assert proof._request("http://localhost:18000/api/chat", timeout=120) == {"status": "ok"}
    else:
        with pytest.raises(LiveProofError, match="unverified HTTP success status"):
            proof._request("http://localhost:18000/api/chat", timeout=120)

def test_successful_chat_workload_uses_only_bounded_observations():
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    result = observed_chat_workload({
        "content": "private-assistant-text",
        "metadata": {
            "usage": {"prompt_tokens": 1512, "completion_tokens": 27,
                      "total_tokens": 1539, "private": "private-credential"},
            "prompt_telemetry": {"estimated_input_tokens": 1550,
                                 "assembly_duration_ms": 4.126,
                                 "source": "prompt_runtime_estimate",
                                 "breakdown": {"system": 100, "memory": 0,
                                               "tools": 0, "messages": 50,
                                               "overhead": 1400,
                                               "private": "private-source"},
                                 "assembled_shape": {"messages": 2, "prefix_messages": 1,
                                                     "request_messages": 1, "content_chars": 4667,
                                                     "fixed_contract_chars": 4600, "other_prefix_chars": 0,
                                                     "request_chars": 67, "private": "private-content"}},
            "execution_spans": [
                {"name": "provider_generation", "source": "expression_gateway",
                 "duration_ms": 8120.456, "private": "private-prompt"},
            ],
            "finish_reason": "stop",
        },
    }, 8271.123)
    assert result == {
        "scope": "authenticated_chat_response_metadata_not_native_daemon_timing",
        "http_elapsed_ms": 8271.12,
        "estimated_input_tokens": 1550,
        "estimated_input_breakdown": {"system": 100, "memory": 0, "tools": 0,
                                      "messages": 50, "overhead": 1400},
        "assembled_prompt_shape": {"messages": 2, "prefix_messages": 1,
                                   "request_messages": 1, "content_chars": 4667,
                                   "fixed_contract_chars": 4600, "other_prefix_chars": 0,
                                   "request_chars": 67},
        "reported_prompt_tokens": 1512,
        "reported_completion_tokens": 27,
        "reported_total_tokens": 1539,
        "prompt_assembly_ms": 4.13,
        "expression_gateway_generation_ms": 8120.46,
        "finish_reason": "stop",
    }


@pytest.mark.parametrize("value", [True, -1, 10**100, float("nan"), float("inf"), "private"])
def test_successful_chat_workload_does_not_invent_missing_or_malformed_observations(value):
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    result = observed_chat_workload({
        "metadata": {
            "usage": {"prompt_tokens": value},
            "prompt_telemetry": {"estimated_input_tokens": value,
                                 "assembly_duration_ms": value},
            "execution_spans": [
                {"name": "provider_generation", "source": "expression_gateway",
                 "duration_ms": value},
            ],
            "finish_reason": value,
        },
    }, value)
    assert all(v is None for key, v in result.items() if key != "scope")


def test_successful_chat_workload_refuses_ambiguous_or_unattributed_generation_time():
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    span = {"name": "provider_generation", "source": "expression_gateway", "duration_ms": 1}
    for spans in ([span, span], [{**span, "source": "unverified"}], None):
        result = observed_chat_workload({"metadata": {"execution_spans": spans}}, 2)
        assert result["expression_gateway_generation_ms"] is None
        assert result["reported_prompt_tokens"] is None
        assert result["http_elapsed_ms"] == 2


@pytest.mark.parametrize("overrides", [
    {"source": "unverified"},
    {"source": None},
    {"estimated_input_tokens": 99},
    {"estimated_input_tokens": True},
    {"breakdown": None},
    {"breakdown": {"system": 100}},
    {"breakdown": {"system": 100, "memory": False, "tools": 0, "messages": 0, "overhead": 0}},
    {"breakdown": {"system": 101, "memory": -1, "tools": 0, "messages": 0, "overhead": 0}},
    {"breakdown": {"system": 100, "memory": 0, "tools": 0, "messages": "private", "overhead": 0}},
    {"breakdown": {"system": 100, "memory": 0, "tools": 0, "messages": 0, "overhead": 10**100}},
])
def test_chat_workload_rejects_unattributed_or_inconsistent_breakdown(overrides):
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    prompt = {
        "source": "prompt_runtime_estimate", "estimated_input_tokens": 100,
        "breakdown": {"system": 100, "memory": 0, "tools": 0, "messages": 0, "overhead": 0},
        **overrides,
    }
    result = observed_chat_workload({"metadata": {"prompt_telemetry": prompt}}, 2)
    assert result["estimated_input_breakdown"] is None
    assert result["http_elapsed_ms"] == 2
    assert result["reported_prompt_tokens"] is None
    assert "private" not in str(result)


def test_chat_workload_preserves_observed_zero_estimate_breakdown():
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    breakdown = dict.fromkeys(("system", "memory", "tools", "messages", "overhead"), 0)
    result = observed_chat_workload({"metadata": {"prompt_telemetry": {
        "source": "prompt_runtime_estimate", "estimated_input_tokens": 0,
        "breakdown": breakdown,
    }}}, 2)
    assert result["estimated_input_breakdown"] == breakdown
    assert result["reported_prompt_tokens"] is None


@pytest.mark.parametrize("source,overrides", [
    ("unverified", {}),
    ("prompt_runtime_estimate", {"messages": 3}),
    ("prompt_runtime_estimate", {"prefix_messages": 0}),
    ("prompt_runtime_estimate", {"fixed_contract_chars": True}),
    ("prompt_runtime_estimate", {"request_chars": -1}),
    ("prompt_runtime_estimate", {"other_prefix_chars": "private"}),
    ("prompt_runtime_estimate", {"content_chars": 10**100}),
    ("prompt_runtime_estimate", {"content_chars": 4668}),
    ("prompt_runtime_estimate", {"fixed_contract_chars": None}),
])
def test_live_proof_refuses_unverified_assembled_shape(source, overrides):
    from scripts.ci.ollama_settings_live_proof import observed_chat_workload

    shape = {"messages": 2, "prefix_messages": 1, "request_messages": 1,
             "content_chars": 4667, "fixed_contract_chars": 4600,
             "other_prefix_chars": 0, "request_chars": 67, **overrides}
    result = observed_chat_workload({"metadata": {"prompt_telemetry": {
        "source": source, "assembled_shape": shape,
    }}}, 2)
    assert result["assembled_prompt_shape"] is None
    assert "private" not in str(result)


@pytest.mark.parametrize("fault", [None, "alias", "missing", "drift", "wrong_model",
                                    "no_actual_model", "truncated", "fallback", "degraded",
                                    "same_actor", "wrong_role", "wrong_tenant", "mixed_allowed",
                                    "wrong_denial_status", "denied_mutates", "platform_no_save",
                                    "platform_changes_workspace"])
def test_disposable_switching_proof_uses_unforced_fresh_chat_and_stops_on_failure(
    monkeypatch, fault,
):
    from urllib.parse import urlsplit
    from scripts.ci import ollama_settings_live_proof as proof

    a, b = "fixture:a", "fixture:b"
    endpoint = "http://host.docker.internal:11434/v1"
    selected = a
    saved_endpoint = None
    runtime_source = None
    response_mode = "auto"
    workspace_revision = 0
    saved_models = []
    platform_writes = []
    sessions = []

    def request(url, *, timeout, cookies=None, method="GET", body=None):
        nonlocal selected, saved_endpoint, runtime_source, response_mode, workspace_revision
        path = urlsplit(url).path
        assert timeout == 120
        if path == "/api/tags":
            assert cookies is None
            second_digest = "a" * 64 if fault == "alias" else "b" * 64
            if fault == "drift" and sessions:
                second_digest = "c" * 64
            rows = [{"name": a, "model": a, "digest": "a" * 64}]
            if fault != "missing":
                rows.append({"name": b, "model": b, "digest": second_digest})
            return {"models": rows}
        if path == "/api/auth/me":
            assert cookies in {"cookie-jar", "platform-cookie"}
            platform = cookies == "platform-cookie"
            return {
                "user_id": "cookie-jar" if platform and fault == "same_actor" else cookies,
                "tenant_id": "other-tenant" if platform and fault == "wrong_tenant" else "same-tenant",
                "is_active": True,
                "roles": ["super_admin", "user"] if platform and fault != "wrong_role" else ["admin", "user"],
            }
        assert cookies in {"cookie-jar", "platform-cookie"}
        if path == "/api/settings/model":
            if method == "PUT":
                if "base_url" in body:
                    if cookies == "cookie-jar":
                        assert body == {
                            "provider": "ollama", "model": body["model"],
                            "base_url": endpoint, "runtime_source": "host",
                            "chat_response_mode": "non_streaming",
                            "workspace_mode": "custom", "expected_workspace_revision": workspace_revision,
                        }
                        if fault == "denied_mutates":
                            selected = "unauthorized-model"
                        if fault != "mixed_allowed":
                            raise proof.LiveProofError(
                                "denied", http_status="401" if fault == "wrong_denial_status" else "403",
                                curl_returncode=22,
                            )
                    else:
                        assert body == {"provider": "ollama", "base_url": endpoint, "runtime_source": "host"}
                        platform_writes.append(body)
                        if fault != "platform_no_save":
                            saved_endpoint, runtime_source = endpoint, "host"
                        if fault == "platform_changes_workspace":
                            selected = "unauthorized-model"
                else:
                    assert cookies == "cookie-jar"
                    assert body == {"provider": "ollama", "model": body["model"],
                                    "chat_response_mode": "non_streaming",
                                    "workspace_mode": "custom", "expected_workspace_revision": workspace_revision}
                    workspace_revision += 1
                    selected = body["model"]
                    saved_models.append(selected)
                    response_mode = body["chat_response_mode"]
            else:
                assert method == "GET" and body is None
            return {
                "selected_provider": "ollama", "selected_model": selected,
                "chat_response_mode": response_mode,
                "workspace_preference": {
                    "role": "conversation", "revision": workspace_revision, "mode": "custom",
                    "model_selection": {"provider": "ollama", "model": selected},
                    "runtime_authorized": False,
                },
                "providers": [{"id": "ollama", "enabled": True,
                               "selected_model": selected, "base_url": saved_endpoint,
                               "runtime_source": runtime_source,
                               "runtime_options": [{"source": "host", "available": True}]}],
            }
        if path == "/api/settings/model/providers/ollama/models":
            return {"provider": "ollama", "models": [
                {"id": model, "is_installed": True} for model in (a, b)
            ]}
        if path == "/api/runtime/providers":
            return {"default_provider": "ollama", "default_model": selected,
                    "providers": [{"id": "ollama", "selected_model": selected,
                                   "models": [{"id": model, "available": True}
                                              for model in (a, b)]}]}
        assert cookies == "cookie-jar"
        assert path == "/api/chat" and method == "POST"
        assert set(body) == {"messages", "session_id", "max_tokens", "temperature", "stream"}
        assert body["max_tokens"] == 512 and body["stream"] is False
        assert body["session_id"] not in sessions
        sessions.append(body["session_id"])
        metadata = {"actual_provider": "ollama-local", "actual_model": selected,
                    "response_source": "model", "fallback_level": 0,
                    "degraded_mode": False, "finish_reason": "stop"}
        if selected == b:
            if fault == "wrong_model":
                metadata["actual_model"] = a
            elif fault == "no_actual_model":
                metadata.pop("actual_model")
            elif fault == "truncated":
                metadata.update(finish_reason="length", output_truncated=True,
                                degraded_mode=True, degradation_reason="output_token_limit")
            elif fault == "fallback":
                metadata["fallback_level"] = 1
            elif fault == "degraded":
                metadata["degraded_mode"] = True
        return {"content": "Synthetic controlled response", "model": selected,
                "metadata": metadata}

    monkeypatch.setattr(proof, "_request", request)
    kwargs = dict(api_url="http://127.0.0.1:18000", ollama_url="http://127.0.0.1:11434",
                  backend_ollama_url=endpoint, cookie_file="cookie-jar",
                  platform_cookie_file="platform-cookie", configured_model=a, switch_model=b, timeout=120)
    if fault is None:
        report = proof.run_switching(**kwargs)
        assert report["status"] == "passed"
        assert report["verification"] == "authenticated_ollama_settings_model_switch_aba"
        assert report["distinct_installed_manifests"] is True
        assert report["executed_model_revision_proven"] is False
        assert [stage["actual_model"] for stage in report["stages"]] == [a, b, a]
        assert saved_models == [a, b, a]
        assert len(platform_writes) == 3
        assert len(sessions) == 3
    else:
        with pytest.raises(LiveProofError):
            proof.run_switching(**kwargs)
        early = {"alias", "missing", "same_actor", "wrong_role", "wrong_tenant",
                 "mixed_allowed", "wrong_denial_status", "denied_mutates", "platform_no_save",
                 "platform_changes_workspace"}
        expected = [] if fault in early else [a] if fault == "drift" else [a, b]
        if fault in early - {"platform_no_save", "platform_changes_workspace"}:
            assert platform_writes == []
        assert saved_models == expected
        assert len(sessions) == len(expected)
