"""Provider-reported native Ollama terminal timing, not HTTP wall-clock inference.

Pure projection for already-observed native responses. No network calls,
execution authority, model selection, residency assumptions or durable state.
Compatibility HTTP responses must not be treated as native timing receipts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MAX_NATIVE_TIMING_VALUE = 10**15


class NativeTimingEvidenceError(ValueError):
    """Unverified terminal identity or bounded timing data."""


@dataclass(frozen=True, slots=True)
class OllamaNativeTimingObservation:
    total_ns: int
    load_ns: int
    prefill_ns: int
    generation_ns: int
    prompt_count: int
    generated_count: int
    finish_reason: Literal["stop", "length"]

    def to_diagnostics(self) -> dict[str, int | float | str | None]:
        """Existing diagnostic field names and units; no raw response content."""
        return {
            "total_duration_ms": round(self.total_ns / 1_000_000, 3),
            "load_duration_ms": round(self.load_ns / 1_000_000, 3),
            "prompt_eval_duration_ms": round(self.prefill_ns / 1_000_000, 3),
            "eval_duration_ms": round(self.generation_ns / 1_000_000, 3),
            "prompt_tokens": self.prompt_count,
            "generated_tokens": self.generated_count,
            "finish_reason": self.finish_reason,
            "prompt_tokens_per_second": (
                round(self.prompt_count * 1_000_000_000 / self.prefill_ns, 3)
                if self.prefill_ns > 0 else None
            ),
            "generation_tokens_per_second": (
                round(self.generated_count * 1_000_000_000 / self.generation_ns, 3)
                if self.generation_ns > 0 else None
            ),
        }


def parse_ollama_native_timing(
    payload: object, *, model: str, max_output_tokens: int,
    content_observed: bool = False,
) -> OllamaNativeTimingObservation:
    """Validate exact model and terminal evidence before accepting timings.

    For streaming, the owning transport must already have verified observed
    assistant content, event order and completion. A terminal length limit
    may be useful diagnostic evidence, but is not a successful complete answer.
    Zero duration means rate unavailable, not infinite throughput.
    """
    if not isinstance(payload, dict):
        raise NativeTimingEvidenceError("native_latency_terminal_unverified")
    message = payload.get("message")
    finish = payload.get("done_reason")
    if not (
        isinstance(model, str) and model
        and payload.get("model") == model and payload.get("done") is True
        and finish in ("stop", "length")
        and isinstance(message, dict) and message.get("role") == "assistant"
        and isinstance(message.get("content"), str)
        and (content_observed is True or message["content"].strip())
        and payload.get("error") is None
    ):
        raise NativeTimingEvidenceError("native_latency_terminal_unverified")
    keys = ("total_duration", "load_duration", "prompt_eval_duration",
            "eval_duration", "prompt_eval_count", "eval_count")
    if (
        type(max_output_tokens) is not int or max_output_tokens <= 0
        or any(type(payload.get(key)) is not int or not 0 <= payload[key] <= MAX_NATIVE_TIMING_VALUE
               for key in keys)
        or not 0 < payload["eval_count"] <= max_output_tokens
        or any(payload[key] > payload["total_duration"] for key in keys[1:4])
    ):
        raise NativeTimingEvidenceError("native_latency_metrics_unverified")
    return OllamaNativeTimingObservation(
        total_ns=payload["total_duration"], load_ns=payload["load_duration"],
        prefill_ns=payload["prompt_eval_duration"], generation_ns=payload["eval_duration"],
        prompt_count=payload["prompt_eval_count"], generated_count=payload["eval_count"],
        finish_reason=finish,
    )
