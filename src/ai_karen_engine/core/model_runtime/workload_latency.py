"""Bounded, scoped observations for advisory chat-duration recommendations.

No hardware, residency, native prefill, or token-generation timing is inferred
from compatibility HTTP measurements. The registry owns this transient window;
it is not a new model registry, health authority, durable store, or grant.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from threading import Lock

from ai_karen_engine.core.expression.settings import MAX_EXECUTION_TIMEOUT_MS

# Versioned estimator constants, not execution-policy authority.
WINDOW_SECONDS = 600
MAX_OBSERVATIONS = 256
MIN_MATCHING_REQUESTS = 3
MAX_EXTRAPOLATION = 4
HEADROOM = 1.25
FINALIZATION_RESERVE_MS = 5000


@dataclass(frozen=True, slots=True)
class WorkloadResidencySignature:
    """Reported allocation at an inventory boundary, not execution placement."""

    manifest_sha256: str
    size_bytes: int
    vram_bytes: int
    context_length: int


@dataclass(frozen=True, slots=True)
class WorkloadLatencyObservation:
    tenant_id: str
    user_id: str
    request_id: str
    provider_id: str
    model_id: str
    registration: object
    transport: str
    input_bytes: int
    output_count: int
    output_limit: int
    elapsed_ms: float
    observed_at: float
    residency: WorkloadResidencySignature | None = None


@dataclass(frozen=True, slots=True)
class WorkloadDurationRecommendation:
    duration_ms: int
    sample_count: int
    estimated_transport_ms: int
    transport_cap_limited: bool
    source: str = "scoped_http_workload_v1"


def message_content_bytes(messages) -> int | None:
    """Count only text sizes, never retain content or infer tokenizer counts."""
    if not isinstance(messages, (list, tuple)):
        return None
    total = 0
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            return None
        try:
            total += len(message["content"].encode("utf-8"))
        except UnicodeError:
            return None
        if total > 2_000_000:
            return None
    return total or None


class WorkloadLatencyWindow:
    """Process-local bounded operational evidence; no persistence or I/O."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._samples: deque[WorkloadLatencyObservation] = deque(maxlen=MAX_OBSERVATIONS)

    def record(self, sample: WorkloadLatencyObservation) -> None:
        if (
            not all(isinstance(value, str) and value for value in (
                sample.tenant_id, sample.user_id, sample.request_id,
                sample.provider_id, sample.model_id,
            ))
            or sample.registration is None
            or sample.transport not in {"text", "sse"}
            or (sample.residency is not None and type(sample.residency) is not WorkloadResidencySignature)
            or type(sample.input_bytes) is not int
            or not 0 < sample.input_bytes <= 2_000_000
            or type(sample.output_count) is not int
            or type(sample.output_limit) is not int
            or not 0 < sample.output_count <= sample.output_limit <= 131072
            or type(sample.elapsed_ms) not in {float, int}
            or not math.isfinite(sample.elapsed_ms)
            or not 0 < sample.elapsed_ms <= MAX_EXECUTION_TIMEOUT_MS
            or type(sample.observed_at) not in {float, int}
            or not math.isfinite(sample.observed_at)
        ):
            return
        now = time.monotonic()
        if not 0 <= now - sample.observed_at <= WINDOW_SECONDS:
            return
        with self._lock:
            self._samples = deque(
                (row for row in self._samples if 0 <= now - row.observed_at <= WINDOW_SECONDS),
                maxlen=MAX_OBSERVATIONS,
            )
            self._samples.append(sample)

    def recommend(
        self, *, tenant_id: str, user_id: str, request_id: str,
        provider_id: str, model_id: str, registration: object,
        transport: str, input_bytes: int, output_limit: int,
        baseline_ms: int, endpoint_timeout_ms: int,
        residency: WorkloadResidencySignature | None = None,
    ) -> WorkloadDurationRecommendation | None:
        if (
            not all(isinstance(value, str) and value for value in (
                tenant_id, user_id, request_id, provider_id, model_id,
            ))
            or registration is None
            or transport not in {"text", "sse"}
            or type(input_bytes) is not int or not 0 < input_bytes <= 2_000_000
            or type(output_limit) is not int or not 0 < output_limit <= 131072
            or type(baseline_ms) is not int or not 0 < baseline_ms <= MAX_EXECUTION_TIMEOUT_MS
            or type(endpoint_timeout_ms) is not int or endpoint_timeout_ms <= 0
        ):
            return None
        now = time.monotonic()
        with self._lock:
            # Expired evidence cannot contribute to a new recommendation.
            self._samples = deque(
                (row for row in self._samples if 0 <= now - row.observed_at <= WINDOW_SECONDS),
                maxlen=MAX_OBSERVATIONS,
            )
            rows = tuple(self._samples)
        # Only same-principal, same-registration, same-model observations.
        # Raw request text is a lower bound on the assembled wire prompt.
        # Do not extrapolate from smaller inputs or very short completions.
        per_request: dict[str, float] = {}
        for row in rows:
            if (
                row.tenant_id != tenant_id or row.user_id != user_id
                or row.request_id == request_id or row.provider_id != provider_id
                or row.model_id != model_id or row.registration is not registration
                or row.transport != transport or row.residency != residency
                or row.input_bytes < input_bytes
                or row.output_limit < output_limit
                or row.output_count * MAX_EXTRAPOLATION < output_limit
            ):
                continue
            estimate = row.elapsed_ms * max(1.0, output_limit / row.output_count)
            per_request[row.request_id] = max(per_request.get(row.request_id, 0.0), estimate)
        if len(per_request) < MIN_MATCHING_REQUESTS:
            return None
        predicted = math.ceil(max(per_request.values()) * HEADROOM)
        transport_ms = min(predicted, endpoint_timeout_ms, MAX_EXECUTION_TIMEOUT_MS)
        duration = min(MAX_EXECUTION_TIMEOUT_MS, max(
            baseline_ms, transport_ms + FINALIZATION_RESERVE_MS,
        ))
        return WorkloadDurationRecommendation(
            duration_ms=duration, sample_count=len(per_request),
            estimated_transport_ms=transport_ms,
            transport_cap_limited=predicted > endpoint_timeout_ms,
            source=("scoped_http_residency_cohort_v2" if residency is not None
                    else "scoped_http_workload_v1"),
        )
