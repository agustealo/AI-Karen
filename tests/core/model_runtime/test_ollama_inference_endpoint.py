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
    assert report["structured_fixture_version"] == "closed_quantity_v2"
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
        "At the end of the interval, the container holds exactly three sealed packets.",
        ("At the start of the interval, the container holds exactly four sealed packets. "
         "Exactly one is removed, none are added, and no other changes occur during the interval.",),
    )
    assert probe._STRUCTURED_LATENCY_FIXTURE_VERSION == "closed_quantity_v2"
    assert messages == ResponsePromptBuilder.build_premise_assessment_messages(binding)
    assert schema == binding.to_response_schema()
    legacy = PremiseAssessmentInput(
        "The container holds three sealed packets.",
        ("The container initially holds four sealed packets. One is removed.",),
    )
    assert binding.input_sha256 != legacy.input_sha256
    assert schema != legacy.to_response_schema()
    compact_messages, _ = probe._compact_latency_request()
    assert compact_messages[1] == messages[1]
    assert compact_messages[0]["content"].split("Return only JSON")[0] == messages[0]["content"].split("Return only JSON")[0]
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


@pytest.mark.parametrize("raw,expected", [
    ('{"label":"supported","evidence_ordinals":[0]}', (True, True)),
    ('{"label":"contradicted","evidence_ordinals":[0]}', (True, False)),
    ('{"label":"insufficient_evidence","evidence_ordinals":[0]}', (True, False)),
    ('{"label":"supported","evidence_ordinals":[false]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[0.0]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[1]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[0,0]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[0],"private":"marker"}', (False, False)),
    ('{"label":"contradicted","label":"supported","evidence_ordinals":[0]}', (False, False)),
    ('{"label":"supported","evidence_ordinals":[0]', (False, False)),
    ('{"label":"truth","evidence_ordinals":[0]}', (False, False)),
])
def test_compact_diagnostic_projection_is_strict_and_not_canonical(raw, expected):
    from scripts.ci import ollama_live_cancellation_probe as probe
    from ai_karen_engine.services.response.response_validator import ResponseValidator

    assert probe._inspect_compact_latency_projection(raw) == expected
    assert ResponseValidator.inspect_premise_assessment(
        raw, probe._structured_latency_binding(),
    ).proposal is None


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_reason", ["stop", "length", None])
async def test_compact_diagnostic_never_claims_canonical_conformance(terminal_reason):
    import json
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    canonical, _ = probe._structured_latency_request()
    messages, schema = probe._compact_latency_request()
    assert canonical[1] == messages[1]
    assert messages[0]["content"].startswith(canonical[0]["content"].split("Return only JSON")[0])
    raw = '{"label":"supported","evidence_ordinals":[0]}'
    terminal = _native_latency_payload()
    terminal["message"]["content"] = ""
    terminal["done_reason"] = terminal_reason
    events = [{"model": "fixture:latest", "done": False,
               "message": {"role": "assistant", "content": raw}}]
    if terminal_reason is not None:
        events.append(terminal)

    def handler(request):
        payload = json.loads(request.content)
        assert payload["messages"] == messages
        assert payload["format"] == schema
        assert payload["options"]["num_predict"] == 512
        return httpx.Response(200, content="\n".join(json.dumps(event) for event in events).encode())

    async with httpx.AsyncClient(base_url="http://127.0.0.1:11434",
                                 transport=httpx.MockTransport(handler)) as client:
        result = await probe._measure_native_stream_latency(
            client, "fixture:latest", messages=messages, response_schema=schema,
            assessment_binding=probe._structured_latency_binding(), compact_projection=True,
        )
        with pytest.raises(probe.LiveInferenceProofError, match="native_compact_fixture_unverified"):
            await probe._measure_native_stream_latency(
                client, "fixture:latest", messages=canonical, response_schema=schema,
                assessment_binding=probe._structured_latency_binding(), compact_projection=True,
            )
    assert result["status"] == ("unavailable" if terminal_reason is None else "observed")
    assert result.get("schema_conformance_proven", False) is False
    assert result.get("diagnostic_projection_valid", False) is (terminal_reason == "stop")
    assert result.get("synthetic_expected_label_matched", False) is (terminal_reason == "stop")
    assert result["generated_content_utf8_bytes"] == len(raw.encode())
    assert raw not in str(result)


@pytest.mark.asyncio
async def test_local_laboratory_diagnostic_admission_and_ci_mutual_exclusion(monkeypatch, tmp_path):
    import json
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    manifest = "e" * 64
    for var in (
        "GITHUB_ACTIONS",
        "RUNNER_ENVIRONMENT",
        "KAREN_CI_OLLAMA_LATENCY_PROOF",
        "KAREN_CI_OLLAMA_SCHEDULING_PROOF",
        "KAREN_LOCAL_OLLAMA_DIAGNOSTIC",
        "KAREN_LOCAL_OLLAMA_BACKEND",
        "KAREN_LOCAL_OLLAMA_EXPECTED_PID",
        "KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER",
        "KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE",
    ):
        monkeypatch.delenv(var, raising=False)

    # Without opt-in, structured cost mode remains rejected.
    with pytest.raises(probe.LiveInferenceProofError, match="isolated_latency_diagnostic_not_authorized"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "unauth.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )

    # Local lab opt-in is strictly prohibited inside GitHub Actions.
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_DIAGNOSTIC", "enabled")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_diagnostic_prohibited_in_ci"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "ci-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )

    # Mixing local lab and CI scheduling or CI latency env flags is rejected as ambiguous.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_diagnostic_prohibited_in_ci"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "generic-ci-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )
    monkeypatch.delenv("CI", raising=False)
    for conflicting in ("KAREN_CI_OLLAMA_SCHEDULING_PROOF", "KAREN_CI_OLLAMA_LATENCY_PROOF"):
        monkeypatch.setenv(conflicting, "enabled")
        with pytest.raises(probe.LiveInferenceProofError, match="ambiguous_diagnostic_execution_environment"):
            await probe.diagnose_latency(
                base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
                timeout_seconds=30, report_path=tmp_path / f"ambiguous-{conflicting}.json",
                expected_manifest=manifest, structured_cost_mode="compact",
                semantic_case_id="quantity_support",
            )
        monkeypatch.delenv(conflicting, raising=False)

    # Direct Python invocation in local-lab mode refuses default host Ollama port 11434.
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_refuses_default_ollama_port"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11434/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "default-port-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )

    # Direct Python invocation in local-lab mode fails closed if backend is missing or unknown.
    for bad_backend in (None, "", "unknown", "host"):
        if bad_backend is None:
            monkeypatch.delenv("KAREN_LOCAL_OLLAMA_BACKEND", raising=False)
        else:
            monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", bad_backend)
        with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_backend_unverified"):
            await probe.diagnose_latency(
                base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
                timeout_seconds=30, report_path=tmp_path / f"bad-backend-{bad_backend}.json",
                expected_manifest=manifest, structured_cost_mode="compact",
                semantic_case_id="quantity_support",
            )

    # Direct native invocation without expected PID fails closed (never skips ownership check).
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "native")
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", raising=False)
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_listener_ownership_unverified"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "missing-pid-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )

    # Direct native invocation rejects mismatched or dead expected listener PID.
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", "99999999")
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_listener_ownership_unverified"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "dead-pid-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", raising=False)

    # Direct Docker invocation without expected container or image identity fails closed.
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "docker")
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER", raising=False)
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE", raising=False)
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_container_ownership_unverified"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "missing-container-block.json",
            expected_manifest=manifest, structured_cost_mode="compact",
            semantic_case_id="quantity_support",
        )

    # Clean local laboratory execution succeeds with verified native PID + lsof ownership.
    import os
    import subprocess
    monkeypatch.delenv("KAREN_CI_OLLAMA_SCHEDULING_PROOF", raising=False)
    my_pid = str(os.getpid())
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "native")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", my_pid)
    container_id = "1" * 64
    image_id = "sha256:" + "2" * 64

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:1] == ["lsof"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"p{my_pid}\nf10\nn127.0.0.1:11435\n", stderr="")
        if cmd[:3] == ["docker", "inspect", "--type"]:
            payload = [{
                "Id": container_id,
                "Image": image_id,
                "State": {"Running": True},
                "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "11435"}]}},
            }]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(f"unexpected subprocess command: {cmd}")

    monkeypatch.setattr(probe.subprocess, "run", fake_subprocess_run)
    resident = False
    raw = '{"label":"supported","evidence_ordinals":[0]}'

    def handler(request):
        nonlocal resident
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "fixture:latest", "model": "fixture:latest", "digest": manifest},
            ]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [
                {"name": "fixture:latest", "size": 123}
            ] if resident else []})
        if request.url.path == "/api/generate":
            resident = False
            return httpx.Response(200, json={})
        payload = json.loads(request.content)
        resident = True
        if payload.get("stream"):
            terminal = _native_latency_payload()
            terminal["message"]["content"] = ""
            events = [
                {"model": "fixture:latest", "done": False, "message": {"role": "assistant", "content": raw}},
                terminal,
            ]
            return httpx.Response(200, content="\n".join(json.dumps(e) for e in events).encode())
        return httpx.Response(200, json=_native_latency_payload())

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        probe.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    report_path = tmp_path / "local-lab.json"
    report = await probe.diagnose_latency(
        base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
        timeout_seconds=30, report_path=report_path, expected_manifest=manifest,
        structured_cost_mode="compact", semantic_case_id="quantity_support",
    )
    assert report["execution_environment"] == "local_laboratory_not_ci_acceptance"
    assert report["endpoint_ownership_scope"] == "boundary_lsof_pid_check_not_atomic_socket_lease"
    assert report["ci_hosted_provenance"] is False
    assert report["ci_acceptance_eligible"] is False
    assert report["governed_execution_proven"] is False
    assert report["production_qualification"] is False
    assert report["execution_platform"]["system"]
    assert report["execution_platform"]["machine"]
    assert report["structured_resident"]["status"] == "observed"
    assert report["structured_resident"]["observed_label"] == "supported"
    assert report["structured_resident"]["synthetic_expected_label_matched"] is True

    # Hosted CI admission remains functional and stamps hosted provenance.
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_DIAGNOSTIC", raising=False)
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_BACKEND", raising=False)
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", raising=False)
    monkeypatch.setenv("KAREN_CI_OLLAMA_LATENCY_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_OLLAMA_SCHEDULING_PROOF", "enabled")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    ci_report = await probe.diagnose_latency(
        base_url="http://127.0.0.1:11434/v1", model="fixture:latest",
        timeout_seconds=30, report_path=tmp_path / "ci-lab.json", expected_manifest=manifest,
        structured_cost_mode="compact", semantic_case_id="quantity_support",
    )
    assert ci_report["execution_environment"] == "github_hosted_ci"
    assert ci_report["hardware_classification"] == "hosted_reference"
    assert ci_report["ci_hosted_provenance"] is True
    assert ci_report["ci_acceptance_eligible"] is False
    assert ci_report["comparable_reference_budget"] is True

    # Hosted CI cannot select non-subset calibration cases like direct_support in compact mode.
    with pytest.raises(ValueError, match="native_semantic_case_not_selected"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11434/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "ci-full12-block.json", expected_manifest=manifest,
            structured_cost_mode="compact", semantic_case_id="direct_support",
        )

    # Local laboratory Docker mode requires verified container ID, image ID, and loopback port mapping.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    monkeypatch.delenv("KAREN_CI_OLLAMA_SCHEDULING_PROOF", raising=False)
    monkeypatch.delenv("KAREN_CI_OLLAMA_LATENCY_PROOF", raising=False)
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_DIAGNOSTIC", "enabled")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "docker")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER", container_id)
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE", image_id)
    local_12 = await probe.diagnose_latency(
        base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
        timeout_seconds=30, report_path=tmp_path / "local-full12.json", expected_manifest=manifest,
        structured_cost_mode="compact", semantic_case_id="direct_support",
    )
    assert local_12["semantic_case_id"] == "direct_support"
    assert local_12["semantic_expected_label"] == "supported"
    assert local_12["revision_consistent"] is True
    assert local_12["endpoint_ownership_scope"] == "boundary_docker_container_inspect_not_atomic_socket_lease"
    assert local_12["structured_resident"]["status"] == "observed"
    assert local_12["structured_resident"]["observed_label"] == "supported"
    assert local_12["structured_resident"]["synthetic_expected_label_matched"] is True
    assert local_12["execution_environment"] == "local_laboratory_not_ci_acceptance"
    assert local_12["hardware_classification"] in {"local_cpu", "local_virtualized", "local_accelerated"}
    assert local_12["comparable_reference_budget"] is True


@pytest.mark.asyncio
async def test_local_lab_direct_ownership_blocks_alternate_port_replacement_and_unverified_unload(
    monkeypatch, tmp_path,
):
    import json
    import os
    import subprocess
    import httpx
    from scripts.ci import ollama_live_cancellation_probe as probe

    manifest = "f" * 64
    my_pid = str(os.getpid())
    container_id = "a" * 64
    image_id = "sha256:" + "b" * 64
    for var in (
        "GITHUB_ACTIONS", "CI", "RUNNER_ENVIRONMENT",
        "KAREN_CI_OLLAMA_LATENCY_PROOF", "KAREN_CI_OLLAMA_SCHEDULING_PROOF",
        "KAREN_LOCAL_OLLAMA_ALLOW_DEFAULT_PORT",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_DIAGNOSTIC", "enabled")

    # 1. Unrelated native daemon on alternate port 11435 (different PID in lsof).
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "native")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", my_pid)
    monkeypatch.setattr(
        probe.subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="p999999\nf10\nn127.0.0.1:11435\n", stderr=""),
    )
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_listener_ownership_unverified"):
        probe._verify_local_lab_endpoint_ownership("http://127.0.0.1:11435/v1")

    # 2. Docker ownership rejects wrong image, stopped container, non-loopback host IP, or wrong port.
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "docker")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER", container_id)
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE", image_id)
    bad_containers = [
        {"Id": container_id, "Image": "sha256:" + "0" * 64, "State": {"Running": True},
         "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "11435"}]}}},
        {"Id": container_id, "Image": image_id, "State": {"Running": False},
         "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "11435"}]}}},
        {"Id": container_id, "Image": image_id, "State": {"Running": True},
         "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "0.0.0.0", "HostPort": "11435"}]}}},
        {"Id": container_id, "Image": image_id, "State": {"Running": True},
         "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "11436"}]}}},
        {"Id": "c" * 64, "Image": image_id, "State": {"Running": True},
         "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "11435"}]}}},
    ]
    for bad in bad_containers:
        monkeypatch.setattr(
            probe.subprocess, "run",
            lambda cmd, payload=bad, **kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([payload]), stderr=""),
        )
        with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_container_ownership_unverified"):
            probe._verify_local_lab_endpoint_ownership("http://127.0.0.1:11435/v1")

    # 3. Mid-run listener replacement before explicit unload aborts BEFORE /api/generate is sent.
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_BACKEND", "native")
    monkeypatch.setenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", my_pid)
    lsof_calls = 0
    seen_routes: list[str] = []

    def replacing_lsof(cmd, **kw):
        nonlocal lsof_calls
        lsof_calls += 1
        # Passes authorize (1) and pre-manifest (2), then replaced before _unload (3).
        owner = my_pid if lsof_calls <= 2 else "999999"
        return subprocess.CompletedProcess(cmd, 0, stdout=f"p{owner}\nf10\nn127.0.0.1:11435\n", stderr="")

    def handler(request):
        seen_routes.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "fixture:latest", "model": "fixture:latest", "digest": manifest},
            ]})
        raise AssertionError(f"unexpected route after listener replacement: {request.url.path}")

    monkeypatch.setattr(probe.subprocess, "run", replacing_lsof)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        probe.httpx, "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    report_path = tmp_path / "replaced-before-unload.json"
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_listener_ownership_unverified"):
        await probe.diagnose_latency(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=report_path, expected_manifest=manifest,
            structured_cost_mode="compact", semantic_case_id="quantity_support",
        )
    assert seen_routes == ["/api/tags"]
    assert "/api/generate" not in seen_routes
    saved = json.loads(report_path.read_text())
    assert saved["diagnostic_status"] == "ownership_unverified"
    assert saved["revision_consistent"] is False

    # 4. Cancellation/unload run() also refuses unverified endpoint in local-lab mode.
    monkeypatch.delenv("KAREN_LOCAL_OLLAMA_EXPECTED_PID", raising=False)
    with pytest.raises(probe.LiveInferenceProofError, match="local_laboratory_listener_ownership_unverified"):
        await probe.run(
            base_url="http://127.0.0.1:11435/v1", model="fixture:latest",
            timeout_seconds=30, report_path=tmp_path / "run-unverified.json",
        )


