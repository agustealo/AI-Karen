from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
from ai_karen_engine.core.expression.settings import (
    DEFAULT_EXECUTION_TIMEOUT_MS,
    ExpressionPolicyConfig,
    ExpressionSettings,
    MAX_EXECUTION_TIMEOUT_MS,
    MIN_EXECUTION_TIMEOUT_MS,
    resolve_default_execution_budget_ms,
    validate_execution_timeout_ms,
)
from ai_karen_engine.core.memory.runtime_gateway import MemoryRuntimeResolution
from ai_karen_engine.core.runtime.chat_run_lifecycle import _validated_terminal_error_code
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatStreamChunk,
    ChatStreamEventType,
)
from ai_karen_engine.core.runtime.chat_runtime_control_plane import (
    DependencyStatus,
    MemorySubsystemProbe,
)

ROOT = Path(__file__).resolve().parents[3]


def test_kperf01a_validate_execution_timeout_bounds() -> None:
    assert validate_execution_timeout_ms(MIN_EXECUTION_TIMEOUT_MS) == MIN_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(MAX_EXECUTION_TIMEOUT_MS) == MAX_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(90000) == 90000
    assert validate_execution_timeout_ms(0) == DEFAULT_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(-10) == DEFAULT_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(MIN_EXECUTION_TIMEOUT_MS - 1) == DEFAULT_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(MAX_EXECUTION_TIMEOUT_MS + 1) == DEFAULT_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms(True) == DEFAULT_EXECUTION_TIMEOUT_MS
    assert validate_execution_timeout_ms("invalid") == DEFAULT_EXECUTION_TIMEOUT_MS


def test_kperf01a_resolve_default_execution_budget_uses_expression_policy() -> None:
    settings = ExpressionSettings(
        policies=ExpressionPolicyConfig(default_timeout_ms=150000),
    )
    assert resolve_default_execution_budget_ms(settings) == 150000


def test_kperf02_classify_stream_generation_failure_preserves_typed_codes() -> None:
    deadline_code, deadline_msg = ChatRuntime._classify_stream_generation_failure(
        ExecutionDeadlineExceeded("execution_budget_exhausted_duration")
    )
    assert deadline_code == "CHAT_EXECUTION_DEADLINE_EXCEEDED"
    assert "time limit" in deadline_msg

    timeout_code, _ = ChatRuntime._classify_stream_generation_failure(
        TimeoutError("provider_stream_deadline_exceeded")
    )
    assert timeout_code == "CHAT_PROVIDER_TIMEOUT"

    ctx_code, _ = ChatRuntime._classify_stream_generation_failure(
        RuntimeError("context_length exceeded")
    )
    assert ctx_code == "CHAT_CONTEXT_LIMIT_EXCEEDED"

    revoked_code, _ = ChatRuntime._classify_stream_generation_failure(
        RuntimeError("memory_source_revoked_or_unverifiable")
    )
    assert revoked_code == "CHAT_MEMORY_SOURCE_REVOKED"

    generic_code, _ = ChatRuntime._classify_stream_generation_failure(
        RuntimeError("unexpected failure")
    )
    assert generic_code == "CHAT_GENERATION_FAILED"


def test_kperf02_coordinator_validates_and_preserves_terminal_error_code() -> None:
    typed = ChatStreamChunk(
        type=ChatStreamEventType.ERROR,
        content="timeout",
        correlation_id="corr-1",
        metadata={"error_code": "CHAT_EXECUTION_DEADLINE_EXCEEDED"},
    )
    assert _validated_terminal_error_code(typed) == "CHAT_EXECUTION_DEADLINE_EXCEEDED"

    invalid = ChatStreamChunk(
        type=ChatStreamEventType.ERROR,
        content="bad",
        correlation_id="corr-1",
        metadata={"error_code": "not-valid"},
    )
    assert _validated_terminal_error_code(invalid) == "CHAT_RUNTIME_ERROR"

    missing = ChatStreamChunk(
        type=ChatStreamEventType.ERROR,
        content="missing",
        correlation_id="corr-1",
        metadata={},
    )
    assert _validated_terminal_error_code(missing) == "CHAT_RUNTIME_ERROR"


def test_kinfra01_no_stale_redis_imports_in_repaired_modules() -> None:
    repaired_files = [
        ROOT / "src/ai_karen_engine/core/runtime/chat_runtime_control_plane.py",
        ROOT / "src/ai_karen_engine/api_routes/monitoring/health.py",
        ROOT / "src/ai_karen_engine/core/cortex/rbac_validator.py",
        ROOT / "src/ai_karen_engine/core/runtime/maintenance/data_cleanup_service.py",
        ROOT / "src/ai_karen_engine/server/app.py",
    ]
    for path in repaired_files:
        text = path.read_text(encoding="utf-8")
        assert "ai_karen_engine.core.memory.redis_connection_manager" not in text
        assert "ai_karen_engine.platform.memory.redis.redis_connection_manager" in text


@pytest.mark.asyncio
async def test_kinfra01_memory_subsystem_probe_uses_canonical_gateway() -> None:
    ready_service = SimpleNamespace(
        control_service=object(),
        _neuro_recall=object(),
        _formation_service=object(),
    )
    with patch(
        "ai_karen_engine.core.memory.runtime_gateway.resolve_memory_runtime",
        new=AsyncMock(
            return_value=MemoryRuntimeResolution(
                available=True, service=ready_service, reason="ok"
            )
        ),
    ):
        health = await MemorySubsystemProbe().check()
        assert health.status == DependencyStatus.HEALTHY
        assert health.reason is None

    with patch(
        "ai_karen_engine.core.memory.runtime_gateway.resolve_memory_runtime",
        new=AsyncMock(
            return_value=MemoryRuntimeResolution(
                available=False, service=None, reason="memory_runtime_unavailable"
            )
        ),
    ):
        unhealthy = await MemorySubsystemProbe().check()
        assert unhealthy.status == DependencyStatus.UNHEALTHY
        assert unhealthy.reason == "memory_runtime_unavailable"

@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5000, 5000), (300000, 300000), ("90000", 90000),
        (" 90000 ", 90000), (90000.5, 120000), (90000.0, 120000),
        (float("inf"), 120000), (float("-inf"), 120000), (float("nan"), 120000),
        (True, 120000), (False, 120000), (None, 120000),
        ("+90000", 120000), ("90_000", 120000), ("90000.0", 120000),
        ("９００００", 120000), ("9" * 5000, 120000), (10**5000, 120000),
        ([], 120000), ({}, 120000),
    ],
    ids=[f"case-{i}" for i in range(20)],
)
def test_kperf01a_timeout_rejects_noninteger_and_unbounded_inputs(value, expected):
    assert validate_execution_timeout_ms(value) == expected


@pytest.mark.parametrize("fallback", [True, 0, 300001, 90000.5, "90000", None])
def test_kperf01a_timeout_fallback_cannot_escape_bounds(fallback):
    assert validate_execution_timeout_ms(None, fallback=fallback) == DEFAULT_EXECUTION_TIMEOUT_MS


def test_kperf01a_timeout_preserves_valid_fallback_and_redacts_invalid_value(caplog):
    assert validate_execution_timeout_ms("private-config-secret", fallback=90000) == 90000
    assert "private-config-secret" not in caplog.text


def test_kperf01a_timeout_never_invokes_arbitrary_integer_conversion():
    class Unexpected:
        def __int__(self):
            raise AssertionError("conversion must not be invoked")

    assert validate_execution_timeout_ms(Unexpected()) == DEFAULT_EXECUTION_TIMEOUT_MS
