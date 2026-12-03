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
        )
