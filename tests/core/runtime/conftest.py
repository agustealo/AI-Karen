"""Shared controlled-HTTP assessment fixture for runtime contract tests.

The fixture exercises the actual engine, original policy admission and
structured transport. It does not certify a real provider or model.
"""

from types import SimpleNamespace

import pytest


async def _assessment_transport_result(monkeypatch, task, candidate, outcome, text):
    """Exercise the canonical engine and HTTP boundary with a mock wire only."""
    import copy
    from dataclasses import replace

    import httpx

    from ai_karen_engine.core.expression.contracts import ExpressionResult
    from ai_karen_engine.core.expression.engines.openai_compatible_engine import OpenAICompatibleEngine
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType

    if outcome in {"uncharged", "fabricated"}:
        if outcome == "fabricated":
            assert await task.execution_admission.meter.reserve_model_execution()
        return ExpressionResult(
            task_id=task.task_id, provider=candidate.provider, model=candidate.model,
            engine_id="local", engine_mode="openai_compatible",
            runtime_engine="custom", response_source="provider_runtime",
            attempts=[], skipped=[], latency_ms=0, degraded=False,
            metadata={"fallback_level": 0, "finish_reason": "stop", "output_truncated": False},
            text=text,
        )

    endpoint = ProviderEndpoint(
        provider_id=candidate.provider, display_name="Fixture endpoint",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url="http://127.0.0.1:11434/v1", default_model=candidate.model,
        capabilities=("chat_completion", "text_generation", "structured_output"),
    )
    registry = SimpleNamespace(
        get_provider_endpoint=lambda provider: endpoint if provider == endpoint.provider_id else None,
        get_provider_status=lambda _: SimpleNamespace(is_available=True),
        resolve_capable_targets=lambda **_: [endpoint],
        canonicalize_provider_id=lambda value: value,
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)

    def respond(request):
        return httpx.Response(200, json={
            "model": candidate.model,
            "choices": [{
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }],
        })

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    engine = OpenAICompatibleEngine()
    engine.engine_id = "local"
    result = await engine.generate(task)
    admission = task.execution_admission
    assert admission.structured_transport_completion is not None
    copied = copy.copy(admission)
    assert copied.consume_structured_completion(task, result) is None
    # A shallow copy retains the completion and expression slots. Rebinding
    # the mutable task must not transfer the original issuer's authority.
    try:
        task.execution_admission = copied
        assert copied.consume_structured_completion(task, result) is None
    finally:
        task.execution_admission = admission
    if outcome == "wrong_model":
        result.model = "other-model"
    elif outcome == "fallback":
        result.degraded = True
        result.metadata["fallback_level"] = 1
    elif outcome == "fallback_source":
        result.response_source = "fallback_provider_runtime"
    elif outcome == "substituted":
        result = replace(result)
    elif outcome == "mutated":
        result.text += " "
    elif outcome == "replayed":
        assert admission.consume_structured_completion(task, result) is not None
        assert admission.consume_structured_completion(task, result) is None
        # Copy created before consumption must not replay the issued result.
        try:
            task.execution_admission = copied
            assert copied.consume_structured_completion(task, result) is None
        finally:
            task.execution_admission = admission
    return result


@pytest.fixture
def assessment_transport_result():
    return _assessment_transport_result
