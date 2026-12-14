from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
from ai_karen_engine.core.expression.settings import (
    DEFAULT_EXECUTION_TIMEOUT_MS,
    ExpressionPolicyConfig,
    ExpressionSettings,
    MAX_EXECUTION_TIMEOUT_MS,
    MIN_EXECUTION_TIMEOUT_MS,
    resolve_default_execution_budget_ms,
    resolve_effective_execution_budget_ms,
    validate_execution_timeout_ms,
)
from ai_karen_engine.core.memory.runtime_gateway import MemoryRuntimeResolution
from ai_karen_engine.core.runtime.ag_ui_event_projection import AGUIEventProjection
from ai_karen_engine.core.runtime.chat_run_lifecycle import (
    ChatRunCoordinator,
    _validated_terminal_error_code,
)
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
    ChatStreamChunk,
    ChatStreamEventType,
)
from ai_karen_engine.core.runtime.chat_runtime_control_plane import (
    DependencyStatus,
    MemorySubsystemProbe,
)
from ai_karen_engine.core.runtime.contracts import (
    AuthorizedExecutionPlan,
    DegradationState,
    ExecutionBudget,
    ExecutionBudgetMeter,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
    RiskLevel,
    RuntimeExecutionMode,
)
from ai_karen_engine.core.runtime.runtime_fallback import build_runtime_fallback
from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease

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


def test_kperf01a_effective_budget_override_validates_and_enforces_ceiling() -> None:
    assert resolve_effective_execution_budget_ms(None, default_ms=120000) == 120000
    assert resolve_effective_execution_budget_ms(0, default_ms=120000) == 0
    assert resolve_effective_execution_budget_ms(1000, default_ms=120000) == 1000
    assert resolve_effective_execution_budget_ms(30000, default_ms=120000) == 30000
    assert (
        resolve_effective_execution_budget_ms(MAX_EXECUTION_TIMEOUT_MS + 60000, default_ms=120000)
        == MAX_EXECUTION_TIMEOUT_MS
    )
    assert resolve_effective_execution_budget_ms(-50, default_ms=120000) == 120000
    assert resolve_effective_execution_budget_ms(True, default_ms=120000) == 120000
    assert resolve_effective_execution_budget_ms("bogus", default_ms=120000) == 120000


def test_kperf01a_authorized_plan_enforces_ceiling_on_direct_decision() -> None:
    runtime = ChatRuntime(composition=MagicMock())
    ctx = ChatExecutionContext(
        request_id="req-1",
        correlation_id="corr-1",
        user_id="11111111-1111-4111-8111-111111111111",
        tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        conversation_id="22222222-2222-4222-8222-222222222222",
        session_id="sess-1",
    )
    request = ChatExecutionRequest(
        context=ctx,
        messages=[{"role": "user", "content": "hello"}],
    )
    decision = ExecutionDecision(
        intent="chat",
        intent_confidence=1.0,
        risk_level=RiskLevel.LOW,
        execution_mode=RuntimeExecutionMode.DIRECT,
        topology=ExecutionTopology.DIRECT,
        time_budget_ms=MAX_EXECUTION_TIMEOUT_MS * 10,
    )
    plan = runtime._build_authorized_plan(request, decision)
    assert plan.budget.max_duration_ms == MAX_EXECUTION_TIMEOUT_MS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "expected"),
    [(None, 90000), (0, 0), (5000, 5000), (600000, MAX_EXECUTION_TIMEOUT_MS),
     (True, 0), (-1, 0), ("90000", 0)],
)
async def test_kperf01c_issuer_commits_duration_and_rejects_widened_plan(
    requested, expected, monkeypatch,
):
    from dataclasses import replace
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime.policy import runtime_policy as policy_module

    monkeypatch.setattr(policy_module, "resolve_default_execution_budget_ms", lambda: 90000)
    issuer = policy_module.RuntimePolicyEnforcer()
    user_id = "11111111-1111-4111-8111-111111111111"
    tenant_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    context = ChatExecutionContext(
        user_id=user_id, tenant_id=tenant_id, session_id="session-1",
        conversation_id="22222222-2222-4222-8222-222222222222",
        request_id="request-1", correlation_id="correlation-1",
        authenticated_user=UserData(user_id=user_id, tenant_id=tenant_id),
    )
    decision = await issuer.evaluate(policy_module.PolicyEvaluationRequest(
        user_id=user_id, tenant_id=tenant_id, session_id=context.session_id,
        correlation_id=context.correlation_id, roles=["admin", "user"],
        max_model_calls=2, requested_duration_ms=requested,
    ))
    assert decision.allowed
    assert decision.runtime_constraints["max_duration_ms"] == expected
    assert decision.authorized_duration_ms == expected
    issuer.bind_chat_model_policy(context=context, decision=decision)
    plan = decision.to_authorized_plan()
    assert plan.budget.max_duration_ms == expected
    assert issuer.verifies_chat_model_policy(context=context, plan=plan)

    # Neither a reload nor a fresh first-bind meter can widen the issuer grant.
    monkeypatch.setattr(policy_module, "resolve_default_execution_budget_ms", lambda: 180000)
    assert decision.to_authorized_plan().budget.max_duration_ms == expected
    widened = replace(plan, budget=replace(plan.budget, max_duration_ms=expected + 1))
    assert not issuer.verifies_chat_model_policy(context=context, plan=widened)
    with pytest.raises(PermissionError, match="runtime_model_execution_authority_invalid"):
        context.bind_runtime_model_authority(widened, ExecutionBudgetMeter(widened.budget))

    meter = ExecutionBudgetMeter(plan.budget)
    context.bind_runtime_model_authority(plan, meter)
    meter.start()
    with pytest.raises(PermissionError, match="runtime_model_execution_authority_invalid"):
        context.bind_runtime_model_authority(plan, ExecutionBudgetMeter(plan.budget))
    if expected == 0:
        assert not await meter.check_duration()
        assert not await meter.consume_model_call()
    decision.runtime_constraints["max_duration_ms"] = expected + 1
    assert not issuer.verifies_chat_model_policy(context=context, plan=plan)


def test_kperf01c_policy_projection_and_chat_plan_cannot_widen_duration():
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.policy.runtime_policy import PolicyDecision

    cognitive = ExecutionDecision(
        intent="chat", intent_confidence=1.0, risk_level=RiskLevel.LOW,
        execution_mode=RuntimeExecutionMode.DIRECT, topology=ExecutionTopology.DIRECT,
        time_budget_ms=120000,
    )
    policy = PolicyDecision(
        decision_id="policy-1", policy_version="fixture", allowed=True,
        runtime_constraints={"max_duration_ms": 25000},
    )
    authorized = RuntimeDecisionPipeline()._apply_execution_policy(cognitive, policy)
    assert authorized.time_budget_ms == 25000
    assert authorized.policy_constraints["max_duration_ms"] == 25000
    from dataclasses import replace

    request = ChatExecutionRequest(
        context=ChatExecutionContext(
            user_id="11111111-1111-4111-8111-111111111111",
            tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            session_id="session-1", request_id="req-1", correlation_id="corr-1",
        ),
        messages=[{"role": "user", "content": "hello"}],
    )
    runtime = ChatRuntime(composition=MagicMock())
    assert runtime._build_authorized_plan(
        request, replace(authorized, time_budget_ms=300000)
    ).budget.max_duration_ms == 25000
    assert runtime._build_authorized_plan(
        request, replace(authorized, time_budget_ms=0)
    ).budget.max_duration_ms == 0


def test_kperf01c_explicit_resource_ceiling_is_preserved():
    from ai_karen_engine.core.runtime.policy.runtime_policy import (
        PolicyDecision, ResourceConstraints,
    )

    decision = PolicyDecision(
        decision_id="policy-1", policy_version="fixture", allowed=True,
        runtime_constraints={"max_duration_ms": 120000, "max_model_calls": 2},
        resource_constraints=ResourceConstraints(max_wall_time_seconds=15),
    )
    assert decision.to_authorized_plan().budget.max_duration_ms == 15000
    decision.runtime_constraints["max_duration_ms"] = True
    assert decision.to_authorized_plan().budget.max_duration_ms == 0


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


@pytest.mark.asyncio
async def test_kperf02_durable_ledger_and_ag_ui_error_codes_agree() -> None:
    repo = MagicMock()
    repo.renew = AsyncMock(return_value=True)
    repo.cancel_requested = AsyncMock(return_value=False)
    repo.finish = AsyncMock(return_value=True)
    coordinator = ChatRunCoordinator(repository=repo)
    lease = ChatRunLease(
        execution_id="exec-1",
        tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        user_id="11111111-1111-4111-8111-111111111111",
        conversation_id="22222222-2222-4222-8222-222222222222",
        transport_run_id="run-1",
        request_id="req-1",
        correlation_id="corr-1",
        lease_token="token-1",
    )

    async def upstream():
        yield ChatStreamChunk(
            type=ChatStreamEventType.CONTENT,
            content="partial ",
            correlation_id="corr-1",
        )
        yield ChatStreamChunk(
            type=ChatStreamEventType.ERROR,
            content="Karen reached the authorized execution time limit before completing the response.",
            correlation_id="corr-1",
            metadata={"error_code": "CHAT_EXECUTION_DEADLINE_EXCEEDED"},
        )

    projection = AGUIEventProjection(thread_id=lease.conversation_id, run_id=lease.transport_run_id)
    projection.begin()
    events = []
    async for chunk in coordinator.stream(upstream(), lease=lease):
        events.extend(projection.project(chunk))

    repo.finish.assert_awaited_once_with(
        lease, status="failed", error_code="CHAT_EXECUTION_DEADLINE_EXCEEDED"
    )
    run_errors = [e for e in events if e.get("type") == "RUN_ERROR"]
    assert len(run_errors) == 1
    assert run_errors[0]["code"] == "CHAT_EXECUTION_DEADLINE_EXCEEDED"


@pytest.mark.asyncio
async def test_kperf02_deadline_exhaustion_blocks_fallback_and_preserves_classification() -> None:
    ctx = ChatExecutionContext(
        request_id="req-1",
        correlation_id="corr-1",
        user_id="11111111-1111-4111-8111-111111111111",
        tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        conversation_id="22222222-2222-4222-8222-222222222222",
        session_id="sess-1",
    )
    request = ChatExecutionRequest(context=ctx, messages=[{"role": "user", "content": "hi"}])
    decision = ExecutionDecision(
        intent="chat",
        intent_confidence=1.0,
        risk_level=RiskLevel.LOW,
        execution_mode=RuntimeExecutionMode.DIRECT,
        topology=ExecutionTopology.DIRECT,
        policy_decision_id="pol-1",
        time_budget_ms=1000,
    )
    budget = ExecutionBudget(max_duration_ms=1000, max_model_calls=2)
    plan = AuthorizedExecutionPlan(
        policy_decision_id="pol-1",
        execution_id="exec-1",
        authorized_user_id=ctx.user_id,
        authorized_tenant_id=ctx.tenant_id,
        authorized_session_id=ctx.session_id,
        topology=ExecutionTopology.DIRECT,
        budget=budget,
        degradation_state=DegradationState(degraded=False),
        degraded_allowed=True,
    )
    meter = ExecutionBudgetMeter(budget=budget)
    runtime = MagicMock()
    runtime._run_simple = AsyncMock()

    result = await build_runtime_fallback(
        runtime=runtime,
        request=request,
        failure=ExecutionDeadlineExceeded("execution_budget_exhausted_duration"),
        correlation_id="corr-1",
        conversation_id=ctx.conversation_id,
        decision=decision,
        authorized_plan=plan,
        meter=meter,
    )
    assert result is None
    runtime._run_simple.assert_not_awaited()


@pytest.mark.asyncio
async def test_kperf02_fallback_memory_revocation_and_deadline_preserve_final_error_code() -> None:
    from tests.core.runtime.test_chat_runtime_stream_contract import (
        _make_decision,
        _make_plan,
        _make_request,
        _make_runtime,
    )

    for fallback_error, expected_code in [
        (RuntimeError("memory_source_revoked_or_unverifiable"), "CHAT_MEMORY_SOURCE_REVOKED"),
        (ExecutionDeadlineExceeded("execution_budget_exhausted_duration"), "CHAT_EXECUTION_DEADLINE_EXCEEDED"),
    ]:
        runtime, _ = _make_runtime()
        request = _make_request()
        decision = _make_decision()
        plan = _make_plan()

        async def primary_fails(*args, **kwargs):
            raise RuntimeError("transient_primary_failure")
            yield  # pragma: no cover

        with (
            patch.object(runtime, "_resolve_gate", new_callable=AsyncMock, return_value=None),
            patch.object(runtime, "_decide", new_callable=AsyncMock, return_value=decision),
            patch.object(runtime, "_build_authorized_plan", return_value=plan),
            patch.object(runtime, "_consume_resolved_memory", new_callable=AsyncMock, return_value={}),
            patch.object(runtime, "_run_simple_stream", side_effect=primary_fails),
            patch(
                "ai_karen_engine.core.runtime.chat_runtime.build_runtime_fallback",
                new_callable=AsyncMock,
                side_effect=fallback_error,
            ),
            patch.object(runtime, "_persist_memory", new_callable=AsyncMock, return_value={}),
            patch.object(runtime, "_record_trajectory_completion"),
            patch.object(runtime, "_record_execution_outcome"),
            patch.object(runtime._emitter, "emit"),
        ):
            chunks = [chunk async for chunk in runtime.execute_stream(request)]

        error_chunks = [c for c in chunks if c.type == ChatStreamEventType.ERROR]
        assert len(error_chunks) == 1
        assert error_chunks[0].metadata["error_code"] == expected_code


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
async def test_kinfra01_memory_subsystem_probe_uses_canonical_readiness_contract() -> None:
    probe_source = (
        ROOT / "src/ai_karen_engine/core/runtime/chat_runtime_control_plane.py"
    ).read_text(encoding="utf-8")
    assert "_neuro_recall" not in probe_source
    assert "_formation_service" not in probe_source

    service = SimpleNamespace(
        readiness_status=lambda: {"ready": True},
        operational_readiness=AsyncMock(return_value={
            "scope": "memory_infrastructure_only",
            "ready": True,
            "checks": {"components": True, "ledger_schema": True, "stm_connection": True},
            "reason": None,
        }),
    )
    with patch(
        "ai_karen_engine.core.memory.runtime_gateway.resolve_memory_runtime",
        new=AsyncMock(return_value=MemoryRuntimeResolution(
            available=True, service=service, reason="ok",
        )),
    ):
        health = await MemorySubsystemProbe().check()
        assert health.status == DependencyStatus.HEALTHY
        assert health.reason is None
        assert health.evidence_scope == "memory_infrastructure_only"
        service.operational_readiness.assert_awaited_once()

        service.operational_readiness.return_value = {
            "scope": "memory_infrastructure_only", "ready": False,
            "checks": {"components": False, "ledger_schema": False, "stm_connection": False},
            "reason": "missing_memory_components:recall_service",
        }
        unhealthy = await MemorySubsystemProbe().check()
        assert unhealthy.status == DependencyStatus.UNHEALTHY
        assert unhealthy.reason == "memory_components_not_ready"

        # A constructed service alone, or a contradictory readiness result,
        # cannot masquerade as observed infrastructure health.
        service.operational_readiness.return_value = {
            "scope": "memory_infrastructure_only", "ready": True,
            "checks": {"components": True, "ledger_schema": False, "stm_connection": True},
            "reason": None,
        }
        assert (await MemorySubsystemProbe().check()).status == DependencyStatus.UNHEALTHY
        service.operational_readiness.side_effect = RuntimeError("private database DSN")
        failure = await MemorySubsystemProbe().check()
        assert failure.status == DependencyStatus.UNHEALTHY
        assert failure.reason == "memory_operational_readiness_unavailable"
        del service.operational_readiness
        assert (await MemorySubsystemProbe().check()).status == DependencyStatus.UNHEALTHY


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_ok,stm_ok,expected", [
    (True, True, None),
    (False, True, "memory_ledger_schema_unavailable"),
    (True, False, "memory_stm_connection_unavailable"),
])
async def test_kinfra02_manager_observes_backing_infrastructure(
    monkeypatch, ledger_ok, stm_ok, expected,
):
    from ai_karen_engine.core.memory.memory_runtime_manager import MemoryRuntimeManager
    from ai_karen_engine.platform.memory.postgres import readiness

    manager = object.__new__(MemoryRuntimeManager)
    manager._neuro_recall = object()
    manager._formation_service = object()
    manager._control_service = object()
    manager._readiness_components = (
        manager._neuro_recall, manager._formation_service, manager._control_service,
    )
    manager._stm = SimpleNamespace(probe_connection_readiness=AsyncMock(return_value=stm_ok))
    ledger = AsyncMock(return_value=ledger_ok)
    monkeypatch.setattr(readiness, "probe_memory_ledger_schema", ledger)
    result = await manager.operational_readiness()
    assert result["ready"] is (expected is None)
    assert result["reason"] == expected
    assert result["scope"] == "memory_infrastructure_only"
    assert "durable_formation" in result["unverified_operations"]
    assert "authorized_recall" in result["unverified_operations"]
    ledger.assert_awaited_once()
    manager._stm.probe_connection_readiness.assert_awaited_once()

    ledger.reset_mock()
    manager._neuro_recall = object()
    replaced = await manager.operational_readiness()
    assert replaced["ready"] is False
    assert replaced["reason"] == "memory_adapter_readiness_unverified"
    ledger.assert_not_awaited()


def test_kperf01b_workload_recommendation_is_scoped_bounded_and_evidence_based(monkeypatch):
    from dataclasses import replace
    from ai_karen_engine.core.model_runtime import workload_latency as workload

    monkeypatch.setattr(workload.time, "monotonic", lambda: 1000.0)
    window = workload.WorkloadLatencyWindow()
    registration = object()
    sample = workload.WorkloadLatencyObservation(
        tenant_id="tenant-a", user_id="user-a", request_id="prior-1",
        provider_id="ollama-local", model_id="model-a", registration=registration,
        transport="text", input_bytes=5000, output_count=800, output_limit=1536,
        elapsed_ms=80000.0, observed_at=999.0,
    )
    args = dict(
        tenant_id="tenant-a", user_id="user-a", request_id="current",
        provider_id="ollama-local", model_id="model-a", registration=registration,
        transport="text", input_bytes=2000, output_limit=1536,
        baseline_ms=120000, endpoint_timeout_ms=180000,
    )
    window.record(sample)
    window.record(sample)  # Multiple receipts from one request are not independent samples.
    window.record(replace(sample, request_id="prior-2"))
    assert window.recommend(**args) is None
    window.record(replace(sample, request_id="prior-3"))
    result = window.recommend(**args)
    assert result is not None
    assert result.sample_count == 3
    assert result.duration_ms == 185000
    assert result.transport_cap_limited
    assert result.source == "scoped_http_workload_v1"

    for mismatch in (
        {"tenant_id": "tenant-b"}, {"user_id": "user-b"},
        {"registration": object()}, {"model_id": "model-b"},
        {"provider_id": "other"}, {"transport": "sse"},
        {"input_bytes": 6000}, {"output_limit": 1600},
        {"request_id": "prior-1"},
    ):
        assert window.recommend(**{**args, **mismatch}) is None
    assert window.recommend(**{**args, "baseline_ms": 300000}).duration_ms == 300000
    assert window.recommend(**{**args, "endpoint_timeout_ms": 120000}).duration_ms == 125000
    monkeypatch.setattr(workload.time, "monotonic", lambda: 1601.0)
    assert window.recommend(**args) is None


def test_kperf01b_invalid_and_short_workload_samples_do_not_increase_budget(monkeypatch):
    from dataclasses import replace
    from ai_karen_engine.core.model_runtime import workload_latency as workload

    monkeypatch.setattr(workload.time, "monotonic", lambda: 1000.0)
    window = workload.WorkloadLatencyWindow()
    registration = object()
    row = workload.WorkloadLatencyObservation(
        tenant_id="tenant", user_id="user", request_id="request",
        provider_id="ollama-local", model_id="model", registration=registration,
        transport="sse", input_bytes=5000, output_count=1, output_limit=1536,
        elapsed_ms=1000.0, observed_at=999.0,
    )
    for i in range(3):
        window.record(replace(row, request_id=f"short-{i}"))
        window.record(replace(row, request_id=f"invalid-{i}", output_count=800, elapsed_ms=float("nan")))
        window.record(replace(row, request_id=f"future-{i}", output_count=800, observed_at=1001.0))
    assert window.recommend(
        tenant_id="tenant", user_id="user", request_id="current",
        provider_id="ollama-local", model_id="model", registration=registration,
        transport="sse", input_bytes=1000, output_limit=1536,
        baseline_ms=120000, endpoint_timeout_ms=180000,
    ) is None
    assert workload.message_content_bytes([{"content": "é"}]) == 2
    assert workload.message_content_bytes([{"content": [{"type": "image"}]}]) is None


def test_kperf01b_pipeline_recommends_only_before_policy_and_preserves_explicit_budget(monkeypatch):
    from dataclasses import replace
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.expression import settings as expression_settings
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.core.model_runtime.workload_latency import WorkloadDurationRecommendation
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline

    settings = ExpressionSettings(policies=ExpressionPolicyConfig(
        default_timeout_ms=120000, adaptive_timeout_enabled=True,
    ))
    monkeypatch.setattr(expression_settings, "get_expression_settings", lambda: settings)
    registry = MagicMock()
    registry.recommend_workload_duration.return_value = WorkloadDurationRecommendation(
        duration_ms=150000, sample_count=3, estimated_transport_ms=145000,
        transport_cap_limited=False,
    )
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: registry)
    ctx = ChatExecutionContext(
        user_id="11111111-1111-4111-8111-111111111111",
        tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        request_id="req", correlation_id="corr", session_id="session",
        authenticated_user=UserData(
            user_id="11111111-1111-4111-8111-111111111111",
            tenant_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        ),
    )
    request = ChatExecutionRequest(
        context=ctx, messages=[{"role": "user", "content": "hello"}],
        preferred_provider="ollama", preferred_model="model", max_tokens=1000,
    )
    cognitive = ExecutionDecision(time_budget_ms=120000)
    recommend = RuntimeDecisionPipeline._recommend_workload_duration
    chosen = recommend(request, cognitive)
    assert chosen.time_budget_ms == 150000
    assert chosen.policy_constraints["workload_duration_recommendation"]["sample_count"] == 3
    assert registry.recommend_workload_duration.call_args.kwargs["tenant_id"] == ctx.tenant_id
    assert registry.recommend_workload_duration.call_args.kwargs["output_limit"] == 1000
    registry.reset_mock()

    assert recommend(replace(request, metadata={"time_budget_ms": 120000}), cognitive).time_budget_ms == 120000
    assert recommend(request, replace(cognitive, time_budget_ms=0)).time_budget_ms == 0
    assert recommend(request, replace(cognitive, reasoning_modes=["verification"])).time_budget_ms == 120000
    settings.policies.adaptive_timeout_enabled = False
    assert recommend(request, cognitive).time_budget_ms == 120000
    registry.recommend_workload_duration.assert_not_called()

def test_kperf01b_wire_observations_follow_registry_identity(monkeypatch):
    import time
    from dataclasses import replace
    from ai_karen_engine.core.expression import settings as expression_settings
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType
    from ai_karen_engine.core.model_runtime.provider_execution import (
        ProviderExecutionResult, _HttpExecutionObservation,
    )
    from ai_karen_engine.platform.observability.context import (
        CorrelationContext, set_correlation_context, reset_correlation_context,
    )

    settings = ExpressionSettings(policies=ExpressionPolicyConfig(adaptive_timeout_enabled=True))
    monkeypatch.setattr(expression_settings, "get_expression_settings", lambda: settings)
    registry = provider_registry_service.ProviderRegistryService()
    monkeypatch.setattr(provider_registry_service, "_provider_registry_service", registry)
    endpoint = ProviderEndpoint(
        provider_id="workload_fixture", display_name="Local test",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url="http://127.0.0.1:1234/v1", tenant_scoped=False,
        timeout_seconds=180,
    )
    registry.register_provider_endpoint(endpoint)
    args = dict(
        tenant_id="tenant-a", user_id="user-a", request_id="next",
        provider_id=endpoint.provider_id, model_id="model", transport="text",
        input_bytes=100, output_limit=1000, baseline_ms=120000,
    )

    def observe(request_id, *, finish_reason="stop", shared=True):
        token = set_correlation_context(CorrelationContext(
            tenant_id="tenant-a", user_id="user-a", request_id=request_id,
        ))
        try:
            observer = _HttpExecutionObservation(endpoint, transport="text", shared=shared)
            observer.handoff(endpoint.base_url)
            observer.started = time.perf_counter() - 80
            observer.response_status = 200
            observer.record_workload_completion(
                ProviderExecutionResult(
                    text="answer", model="model", provider_id=endpoint.provider_id,
                    runtime_engine=endpoint.runtime_engine.value,
                    usage={"completion_tokens": 600}, finish_reason=finish_reason,
                ),
                messages=[{"content": "x" * 200}],
                requested_model="model", max_tokens=1000,
            )
        finally:
            reset_correlation_context(token)

    observe("first")
    observe("second")
    observe("truncated", finish_reason="length")
    observe("personal", shared=False)
    assert registry.recommend_workload_duration(**args) is None
    observe("third")
    recommendation = registry.recommend_workload_duration(**args)
    assert recommendation is not None and recommendation.sample_count == 3
    assert 120000 < recommendation.duration_ms <= 185000

    # A new registration cannot inherit old performance evidence.
    registry.register_provider_endpoint(replace(endpoint, timeout_seconds=181))
    assert registry.recommend_workload_duration(**args) is None
    registry.register_provider_endpoint(endpoint)
    assert registry.recommend_workload_duration(**args) is None
    registry.register_provider_endpoint(replace(endpoint, base_url="https://example.com/v1"))
    assert registry.recommend_workload_duration(**args) is None

def test_kperf01b2c_residency_cohorts_never_mix_known_and_unknown(monkeypatch):
    from dataclasses import replace
    from ai_karen_engine.core.model_runtime import workload_latency as workload

    monkeypatch.setattr(workload.time, "monotonic", lambda: 1000.0)
    window = workload.WorkloadLatencyWindow()
    signature = workload.WorkloadResidencySignature("a" * 64, 100, 50, 4096)
    sample = workload.WorkloadLatencyObservation(
        tenant_id="tenant", user_id="user", request_id="first",
        provider_id="ollama-local", model_id="model", registration=object(),
        transport="text", input_bytes=5000, output_count=800, output_limit=1536,
        elapsed_ms=80000, observed_at=999.0, residency=signature,
    )
    args = dict(
        tenant_id="tenant", user_id="user", request_id="current",
        provider_id="ollama-local", model_id="model", registration=sample.registration,
        transport="text", input_bytes=2000, output_limit=1536,
        baseline_ms=120000, endpoint_timeout_ms=180000, residency=signature,
    )
    for i in range(3):
        window.record(replace(sample, request_id=f"unknown-{i}", residency=None))
    assert window.recommend(**args) is None
    assert window.recommend(**{**args, "residency": None}).source == "scoped_http_workload_v1"

    for i in range(3):
        window.record(replace(sample, request_id=f"known-{i}"))
    result = window.recommend(**args)
    assert result is not None and result.sample_count == 3
    assert result.duration_ms == 185000
    assert result.source == "scoped_http_residency_cohort_v2"
    for changed in (
        replace(signature, manifest_sha256="b" * 64),
        replace(signature, vram_bytes=0),
        replace(signature, size_bytes=120),
        replace(signature, context_length=8192),
    ):
        assert window.recommend(**{**args, "residency": changed}) is None


def test_kperf01b2c_discovery_to_handoff_residency_is_scoped_and_fenced(monkeypatch):
    import time
    from dataclasses import replace
    from ai_karen_engine.core.expression import settings as expression_settings
    from ai_karen_engine.core.model_runtime import provider_registry_service, provider_execution
    from ai_karen_engine.platform.observability.context import (
        CorrelationContext, set_correlation_context, reset_correlation_context,
    )

    config = ExpressionSettings(policies=ExpressionPolicyConfig(adaptive_timeout_enabled=True))
    monkeypatch.setattr(expression_settings, "get_expression_settings", lambda: config)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = provider_registry_service.ProviderRegistryService()
    monkeypatch.setattr(provider_registry_service, "_provider_registry_service", registry)
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    endpoint = replace(endpoint, timeout_seconds=180)
    registry.register_provider_endpoint(endpoint)
    calls = []
    allocation = {"name": "model", "digest": "a" * 64, "size": 100,
                  "size_vram": 50, "context_length": 4096}

    def inventory(url):
        calls.append(url)
        return {"models": [dict(allocation)]}

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", inventory)
    refresh_args = dict(tenant_id="tenant", user_id="user",
                        authorized_discovery_url="http://127.0.0.1:11434")
    lookup = dict(tenant_id="tenant", user_id="user", model_id="model",
                  registration=registry.capture_endpoint_registration(endpoint))
    # Isolated native diagnostics never seed the production recommendation window.
    registry.observe_ollama_model_revisions(endpoint, source="running")
    assert registry.workload_residency_signature(endpoint, **lookup) is None
    registry.refresh_workload_residency(**{**refresh_args, "authorized_discovery_url":
                                          "http://127.0.0.1:11435"})
    assert len(calls) == 1
    registry.refresh_workload_residency(**refresh_args)
    known = registry.workload_residency_signature(endpoint, **lookup)
    assert known is not None and known.vram_bytes == 50
    assert registry.workload_residency_signature(endpoint, **{**lookup, "user_id": "other"}) is None
    assert registry.workload_residency_signature(endpoint, **{**lookup, "tenant_id": "other"}) is None

    args = dict(tenant_id="tenant", user_id="user", request_id="next",
                provider_id="ollama", model_id="model", transport="text",
                input_bytes=100, output_limit=1000, baseline_ms=120000)
    for request_id in ("first", "second", "third"):
        token = set_correlation_context(CorrelationContext(
            tenant_id="tenant", user_id="user", request_id=request_id,
        ))
        try:
            observer = provider_execution._HttpExecutionObservation(
                endpoint, transport="text", shared=True,
            )
            observer.handoff("http://127.0.0.1:11434/v1", model_id="model")
            assert observer.workload_residency == known
            observer.started = time.perf_counter() - 80
            observer.response_status = 200
            observer.record_workload_completion(
                provider_execution.ProviderExecutionResult(
                    text="answer", model="model", provider_id=endpoint.provider_id,
                    runtime_engine=endpoint.runtime_engine.value,
                    usage={"completion_tokens": 600}, finish_reason="stop",
                ), messages=[{"content": "x" * 200}],
                requested_model="model", max_tokens=1000,
            )
        finally:
            reset_correlation_context(token)
    recommendation = registry.recommend_workload_duration(**args)
    assert recommendation is not None
    assert recommendation.source == "scoped_http_residency_cohort_v2"
    assert len(calls) == 2  # No handoff or recommendation network reads.

    allocation["size_vram"] = 100
    registry.refresh_workload_residency(**refresh_args)
    assert registry.recommend_workload_duration(**args) is None
    assert len(calls) == 3

    # Freshness includes the original read and never extends at use.
    now = time.monotonic()
    monkeypatch.setattr(provider_registry_service.time, "monotonic", lambda: now + 31)
    assert registry.workload_residency_signature(endpoint, **lookup) is None
    assert registry.recommend_workload_duration(**args) is None
    registry.refresh_workload_residency(**refresh_args)
    assert registry.workload_residency_signature(endpoint, **lookup) is not None
    registry.register_provider_endpoint(replace(endpoint, timeout_seconds=181))
    assert registry.workload_residency_signature(endpoint, **lookup) is None
    assert registry.recommend_workload_duration(**args) is None

def test_kperf01b2c_duplicate_refresh_and_failure_do_not_publish_stale_residency(monkeypatch):
    from ai_karen_engine.core.expression import settings as expression_settings
    from ai_karen_engine.core.model_runtime import provider_registry_service, provider_execution

    config = ExpressionSettings(policies=ExpressionPolicyConfig(adaptive_timeout_enabled=True))
    monkeypatch.setattr(expression_settings, "get_expression_settings", lambda: config)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    registry = provider_registry_service.ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    assert endpoint is not None
    args = dict(tenant_id="tenant", user_id="user",
                authorized_discovery_url="http://127.0.0.1:11434")
    lookup = dict(tenant_id="tenant", user_id="user", model_id="model",
                  registration=registry.capture_endpoint_registration(endpoint))
    calls = []

    def inventory(url):
        calls.append(url)
        # A concurrent same-scope refresh cannot dispatch another read.
        registry.refresh_workload_residency(**args)
        return {"models": [{"name": "model", "digest": "a" * 64,
                            "size": 100, "size_vram": 0, "context_length": 2048}]}

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", inventory)
    registry.refresh_workload_residency(**args)
    assert len(calls) == 1
    assert registry.workload_residency_signature(endpoint, **lookup) is not None

    def unavailable(url):
        raise RuntimeError("inventory unavailable")

    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", unavailable)
    with pytest.raises(RuntimeError, match="inventory unavailable"):
        registry.refresh_workload_residency(**args)
    assert registry.workload_residency_signature(endpoint, **lookup) is None
    monkeypatch.setattr(provider_execution, "read_provider_inventory_json", inventory)
    registry.refresh_workload_residency(**args)
    assert len(calls) == 2
    assert registry.workload_residency_signature(endpoint, **lookup) is not None

