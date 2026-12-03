"""OpenAI-compatible Ollama inference must use /v1, not the native /api root."""

from __future__ import annotations

import pytest

from ai_karen_engine.integrations.providers.openai_compatible_provider import (
    OpenAICompatibleProvider,
)
from ai_karen_engine.integrations.providers.openai_provider import OpenAIProvider


@pytest.mark.parametrize("provider_id", ["ollama", "ollama-local"])
@pytest.mark.parametrize(
    "configured",
    [
        "http://host.docker.internal:11434",
        "http://host.docker.internal:11434/",
        "http://host.docker.internal:11434/api",
        "http://host.docker.internal:11434/v1",
        "http://host.docker.internal:11434/v1/",
    ],
)
def test_ollama_inference_url_is_normalized_before_sdk_initialization(
    monkeypatch: pytest.MonkeyPatch,
    provider_id: str,
    configured: str,
) -> None:
    captured: list[str] = []

    def capture_sdk_url(self: OpenAIProvider) -> None:
        captured.append(self.base_url)

    monkeypatch.setattr(OpenAIProvider, "_initialize_client", capture_sdk_url)
    adapter = OpenAICompatibleProvider(
        provider_name=provider_id,
        model="qwen2.5:7b",
        base_url=configured,
        max_retries=0,
    )
    assert adapter.base_url == "http://host.docker.internal:11434/v1"
    assert captured == [adapter.base_url]
    assert adapter.model == "qwen2.5:7b"


def test_non_ollama_compatible_endpoint_keeps_its_original_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OpenAIProvider, "_initialize_client", lambda self: None)
    adapter = OpenAICompatibleProvider(
        provider_name="custom",
        model="a-model",
        base_url="https://custom.example.com/openai/v1",
    )
    assert adapter.base_url == "https://custom.example.com/openai/v1"


def _native_latency_payload():
    return {
        "model": "fixture:latest", "done": True, "done_reason": "stop",
        "message": {"role": "assistant", "content": "private-output-marker"},
        "total_duration": 4_000_000_000, "load_duration": 1_000_000_000,
        "prompt_eval_duration": 500_000_000, "eval_duration": 2_000_000_000,
        "prompt_eval_count": 20, "eval_count": 40,
    }


def test_native_latency_metrics_are_numeric_and_redacted():
    from scripts.ci.ollama_live_cancellation_probe import _latency_metrics
    result = _latency_metrics(_native_latency_payload(), "fixture:latest")
    assert result["total_duration_ms"] == 4000
    assert result["prompt_tokens_per_second"] == 40
    assert result["generation_tokens_per_second"] == 20
    assert "private-output-marker" not in str(result)


@pytest.mark.parametrize("field,value", [
    ("model", "foreign"), ("done", False), ("done_reason", "unknown"),
    ("eval_count", True), ("eval_count", 513), ("load_duration", -1),
    ("eval_duration", 5_000_000_000), ("prompt_eval_count", None),
])
def test_native_latency_rejects_unverified_metrics(field, value):
    from scripts.ci.ollama_live_cancellation_probe import (
        LiveInferenceProofError, _latency_metrics,
    )
    with pytest.raises(LiveInferenceProofError):
        _latency_metrics({**_native_latency_payload(), field: value}, "fixture:latest")


@pytest.mark.asyncio
async def test_native_latency_timeout_does_not_fabricate_metrics(monkeypatch):
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    def handler(request):
        raise httpx.ReadTimeout("private-error-marker")

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await probe._measure_native_latency(client, "fixture:latest")
    assert result["status"] == "deadline_exceeded"
    assert set(result) == {"status", "wall_ms"}
    assert "private-error-marker" not in str(result)


@pytest.mark.asyncio
async def test_native_latency_diagnostic_requires_explicit_opt_in(monkeypatch, tmp_path):
    from scripts.ci import ollama_live_cancellation_probe as probe
    monkeypatch.delenv("KAREN_CI_OLLAMA_LATENCY_PROOF", raising=False)
    with pytest.raises(probe.LiveInferenceProofError, match="not_authorized"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11434/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "report.json",
            expected_manifest="c" * 64,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected_calls,revision_consistent", [
    ("both_complete", 4, True),
    ("structured_timeout", 4, True),
    ("structured_invalid", 4, True),
    ("resident_lost_after_representative", 3, True),
    ("revision_changed_after_representative", 3, False),
    ("cold_timeout", 1, True),
    ("cold_invalid", 1, True),
    ("resident_missing", 1, True),
    ("revision_changed", 1, False),
    ("wrong_initial_manifest", 0, False),
    ("resident_timeout", 2, True),
    ("resident_invalid", 2, True),
    ("resident_lost_after_small", 2, True),
    ("revision_changed_after_small", 2, False),
    ("representative_timeout", 3, True),
    ("representative_invalid", 3, True),
])
async def test_native_latency_runs_only_verified_sequential_trials(
    monkeypatch, tmp_path, case, expected_calls, revision_consistent,
):
    import json
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    monkeypatch.setenv("KAREN_CI_OLLAMA_LATENCY_PROOF", "enabled")
    manifest = "c" * 64
    calls = []
    resident = True
    revision = "d" * 64 if case == "wrong_initial_manifest" else manifest
    unloaded = False

    def handler(request):
        nonlocal resident, revision, unloaded
        route = request.url.path
        if route == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "fixture:latest", "model": "fixture:latest", "digest": revision},
            ]})
        if route == "/api/ps":
            return httpx.Response(200, json={"models": [
                {"name": "fixture:latest", "size": 123}
            ] if resident else []})
        if route == "/api/generate":
            assert json.loads(request.content)["keep_alive"] == 0
            resident = False
            unloaded = True
            return httpx.Response(200, json={})
        assert route == "/api/chat" and unloaded
        payload = json.loads(request.content)
        calls.append(payload)
        assert payload["model"] == "fixture:latest"
        assert payload["stream"] is (len(calls) >= 3)
        assert ("format" in payload) is (len(calls) == 4)
        assert payload["options"]["num_predict"] == 512
        assert payload["options"]["temperature"] == 0.0
        if len(calls) == 1:
            assert resident is False
            if case == "cold_timeout":
                raise httpx.ReadTimeout("private-error-marker")
            if case == "cold_invalid":
                return httpx.Response(200, json={"private": "unverified"})
            resident = case != "resident_missing"
            if case == "revision_changed":
                revision = "d" * 64
        elif len(calls) == 2:
            assert resident and payload == calls[0]
            if case == "resident_timeout":
                raise httpx.ReadTimeout("private-error-marker")
            if case == "resident_invalid":
                return httpx.Response(200, json={"private": "unverified"})
            if case == "resident_lost_after_small":
                resident = False
            if case == "revision_changed_after_small":
                revision = "d" * 64
        elif len(calls) == 3:
            assert resident and revision == manifest
            assert payload["messages"] == probe._representative_latency_messages()
            assert payload["messages"] != calls[0]["messages"]
            if case == "representative_timeout":
                raise httpx.ReadTimeout("private-error-marker")
            if case == "representative_invalid":
                return httpx.Response(200, json={"private": "unverified"})
            if case == "resident_lost_after_representative":
                resident = False
            if case == "revision_changed_after_representative":
                revision = "d" * 64
        else:
            assert len(calls) == 4 and resident and revision == manifest
            messages, schema = probe._structured_latency_request()
            assert payload["messages"] == messages
            assert payload["format"] == schema
            assert payload["messages"] != calls[2]["messages"]
            if case == "structured_timeout":
                raise httpx.ReadTimeout("private-error-marker")
            if case == "structured_invalid":
                return httpx.Response(200, json={"private": "unverified"})
        if len(calls) >= 3:
            return httpx.Response(200, content=(json.dumps(_native_latency_payload()) + "\n").encode())
        return httpx.Response(200, json=_native_latency_payload())

    original_client = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(probe.httpx, "AsyncClient", client)
    path = tmp_path / "report.json"
    report = await probe.diagnose_latency(
        base_url="http://127.0.0.1:11434/v1", model="fixture:latest",
        timeout_seconds=30, report_path=path, expected_manifest=manifest,
    )
    assert len(calls) == expected_calls
    assert report["revision_consistent"] is revision_consistent
    assert report == json.loads(path.read_text())
    assert report["queue_duration_proven"] is False
    assert report["executed_model_revision_proven"] is False
    assert "private-output-marker" not in str(report)
    assert "private-error-marker" not in str(report)
    if expected_calls >= 2:
        assert report["cold"]["status"] == "observed"
        assert report["resident"]["status"] == {
            "resident_timeout": "deadline_exceeded",
            "resident_invalid": "unavailable",
        }.get(case, "observed")
    else:
        assert report["resident"]["status"] == "not_run"
    if expected_calls >= 3:
        representative = report["representative_resident"]
        assert representative["status"] == {
            "representative_timeout": "deadline_exceeded",
            "representative_invalid": "unavailable",
        }.get(case, "observed")
        assert representative["workload_scope"] == "synthetic_source_owned_prompt_shape"
        assert representative["messages"] == 2
        assert representative["transport_mode"] == "native_ndjson_stream"
        if case == "both_complete":
            assert representative["content_events"] == 1
            assert representative["first_content_ms"] is not None
        assert representative["content_chars"] == sum(
            len(m["content"]) for m in calls[2]["messages"]
        )
        if case in {"representative_timeout", "representative_invalid"}:
            assert "generated_tokens" not in representative
    else:
        assert report["representative_resident"] == {"status": "not_run"}
    if expected_calls == 4:
        structured = report["structured_resident"]
        assert structured["status"] == {
            "structured_timeout": "deadline_exceeded",
            "structured_invalid": "unavailable",
        }.get(case, "observed")
        assert structured["workload_scope"] == "synthetic_native_schema_generation_not_assessment"
        assert structured["schema_requested"] is True
        assert structured["schema_conformance_proven"] is False
        assert structured["wire_footprint"] == probe._structured_latency_footprint(calls[3]["format"])
        assert structured["messages"] == 2
        assert structured["content_chars"] == sum(len(m["content"]) for m in calls[3]["messages"])
        assert ("generated_tokens" in structured) is (case == "both_complete")
    else:
        assert report["structured_resident"] == {"status": "not_run"}


def test_structured_latency_uses_canonical_bound_assessment_contract():
    from scripts.ci import ollama_live_cancellation_probe as probe
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput
    from ai_karen_engine.services.response.response_prompt_builder import ResponsePromptBuilder

    messages, schema = probe._structured_latency_request()
    binding = PremiseAssessmentInput(
        "The container holds three sealed packets.",
        ("The container initially holds four sealed packets. One is removed.",),
    )
    assert messages == ResponsePromptBuilder.build_premise_assessment_messages(binding)
    assert schema == binding.to_response_schema()
    assert all(set(message) == {"role", "content"} for message in messages)


def test_structured_latency_footprint_is_bound_to_exact_schema():
    import json
    from jsonschema import Draft202012Validator
    from scripts.ci import ollama_live_cancellation_probe as probe

    _, schema = probe._structured_latency_request()
    props = schema["properties"]
    reference = props["evidence_refs"]["items"]["properties"]
    report = probe._structured_latency_footprint(schema)
    assert report["unbound_projection_admissible"] is False
    assert report["digest_value_utf8_bytes"] == 128
    for label in props["label"]["enum"]:
        payload = {
            "schema_version": props["schema_version"]["const"],
            "input_sha256": props["input_sha256"]["const"],
            "label": label,
            "evidence_refs": [{
                "ordinal": reference["ordinal"]["const"],
                "content_sha256": reference["content_sha256"]["const"],
            }],
        }
        projection = {"label": label, "evidence_ordinals": [0]}
        validator = Draft202012Validator(schema)
        assert validator.is_valid(payload)
        assert not validator.is_valid(projection)
        for key, value in (
            ("canonical_minified_utf8_bytes_by_label", payload),
            ("unbound_projection_utf8_bytes_by_label", projection),
        ):
            assert report[key][label] == len(json.dumps(
                value, ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8"))
    assert props["input_sha256"]["const"] not in str(report)
    assert reference["content_sha256"]["const"] not in str(report)


def test_representative_latency_shape_reuses_canonical_source_and_user_turn():
    from scripts.ci import ollama_live_cancellation_probe as probe
    from ai_karen_engine.core.runtime.prompt.prompt_assembler import _EVIDENCE_FIRST_INSTRUCTION

    messages = probe._representative_latency_messages()
    assert messages == [
        {"role": "system", "content": _EVIDENCE_FIRST_INSTRUCTION},
        {"role": "user", "content": probe._LATENCY_PROMPT},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected", [
    ("complete", "observed"),
    ("timeout_after_content", "deadline_exceeded"),
    ("timeout_after_thinking", "deadline_exceeded"),
    ("missing_terminal", "unavailable"),
    ("foreign_model", "unavailable"),
    ("duplicate_terminal", "unavailable"),
    ("trailing_event", "unavailable"),
    ("oversize", "unavailable"),
    ("malformed", "unavailable"),
    ("empty_content", "unavailable"),
    ("invalid_metrics", "unavailable"),
])
async def test_representative_stream_observes_redacted_bounded_progress(case, expected):
    import json
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    model = "fixture:latest"
    content = {"model": model, "done": False,
               "message": {"role": "assistant", "content": "private-output-marker\u00e9"}}
    thinking = {"model": model, "done": False,
                "message": {"role": "assistant", "content": "",
                            "thinking": "private-thinking-marker"}}
    terminal = _native_latency_payload()
    terminal["message"]["content"] = ""
    if case == "foreign_model":
        terminal["model"] = "foreign"
    if case == "invalid_metrics":
        terminal["eval_count"] = 513

    def line(value):
        return (json.dumps(value) + "\n").encode()

    class Wire(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield line(thinking)
            if case == "timeout_after_thinking":
                raise httpx.ReadTimeout("private-error-marker")
            if case != "empty_content":
                raw = line(content)
                yield raw[:17]
                yield raw[17:]
            if case == "timeout_after_content":
                raise httpx.ReadTimeout("private-error-marker")
            if case == "missing_terminal":
                return
            if case == "oversize":
                yield b"x" * (1024 * 1024 + 1)
                return
            if case == "malformed":
                yield b"not-json\n"
                return
            yield line(terminal)
            if case == "duplicate_terminal":
                yield line(terminal)
            if case == "trailing_event":
                yield line(content)

    def handler(request):
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert payload["options"]["num_predict"] == 512
        return httpx.Response(200, stream=Wire())

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler),
    ) as client:
        result = await probe._measure_native_stream_latency(
            client, model, messages=[{"role": "user", "content": "synthetic"}],
        )
    assert result["status"] == expected
    assert result["thinking_events"] == 1
    assert result["first_thinking_ms"] is not None
    assert result["content_events"] == (0 if case in {"timeout_after_thinking", "empty_content"} else 1)
    assert result["generated_thinking_chars"] == len(thinking["message"]["thinking"])
    assert result["generated_thinking_utf8_bytes"] == len(thinking["message"]["thinking"].encode("utf-8"))
    assert result["generated_content_chars"] == result["content_events"] * len(content["message"]["content"])
    assert result["generated_content_utf8_bytes"] == result["content_events"] * len(content["message"]["content"].encode("utf-8"))
    if result["content_events"]:
        assert result["first_content_ms"] >= result["first_thinking_ms"]
    else:
        assert result["first_content_ms"] is None
    assert ("generated_tokens" in result) is (expected == "observed")
    if expected == "observed":
        assert result["generated_tokens"] == 40
        assert result["stream_events"] == 3
    for private in ("private-output-marker", "private-thinking-marker", "private-error-marker"):
        assert private not in str(result)
