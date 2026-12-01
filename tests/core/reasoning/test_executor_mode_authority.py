from __future__ import annotations

import asyncio

import pytest

from ai_karen_engine.core.reasoning.contracts import (
    ReasoningAssessment,
    ReasoningBudget,
    ReasoningHypothesis,
    ReasoningRequest,
    ReasoningResult,
    ReasoningStatus,
)
from ai_karen_engine.core.reasoning.executor import ReasoningExecutor
from ai_karen_engine.core.reasoning.strategy import ReasoningStrategyEngine
from ai_karen_engine.core.runtime.contracts import (
    AuthorizedExecutionPlan,
    ExecutionBudget,
    ExecutionContext,
    ExecutionTopology,
)


class RecordingStrategy(ReasoningStrategyEngine):
    def __init__(
        self,
        strategy_id: str,
        capabilities: list[str],
        *,
        supports_model_calls: bool = False,
        supports_tools: bool = False,
    ) -> None:
        self.strategy_id = strategy_id
        self.capabilities = list(capabilities)
        self.supports_model_calls = supports_model_calls
        self.supports_tools = supports_tools
        self.calls = 0
        self.observed_model_budget: int | None = None

    async def execute(self, request, context, evidence, budget):
        self.calls += 1
        self.observed_model_budget = budget.max_model_calls
        return ReasoningResult(
            reasoning_id="",
            disposition="complete",
            conclusion=self.strategy_id,
            hypotheses=[
                ReasoningHypothesis(
                    hypothesis_id=f"{self.strategy_id}-1",
                    statement=self.strategy_id,
                    confidence=0.8,
                    provenance="test",
                )
            ],
            evidence=evidence,
            assumptions=[],
            unknowns=[],
            contradictions=[],
            assessment=ReasoningAssessment(confidence=0.8),
            evidence_needs=[],
            suggested_next_actions=[],
            status=ReasoningStatus.COMPLETED.value,
            diagnostics={
                "model_calls": 2 if self.supports_model_calls else 0,
                "tool_requests": 1 if self.supports_tools else 0,
            },
            memory_candidates=[],
        )


def make_request(*modes: str) -> ReasoningRequest:
    return ReasoningRequest(
        request_id="req-1",
        correlation_id="corr-1",
        tenant_id="tenant-a",
        user_id="user-a",
        conversation_id="conv-a",
        objective="evaluate",
        reasoning_modes=list(modes),
        evidence=[],
        constraints={},
        policy_decision_id="policy-1",
        budget=ReasoningBudget(
            max_reasoning_steps=5,
            max_model_calls=5,
            max_tool_requests=2,
            max_refinement_iterations=2,
            max_duration_ms=5000,
            max_input_tokens=1024,
            max_output_tokens=512,
        ),
        metadata={},
    )


def make_plan(*modes: str) -> AuthorizedExecutionPlan:
    return AuthorizedExecutionPlan(
        execution_id="exec-1",
        policy_decision_id="policy-1",
        topology=ExecutionTopology.REASONING,
        allowed_capabilities=["reasoning"],
        reasoning_modes=list(modes),
        budget=ExecutionBudget(
            max_duration_ms=4000,
            max_model_calls=3,
            max_reasoning_steps=4,
            max_tool_calls=1,
            max_input_tokens=900,
            max_output_tokens=400,
        ),
    )


def make_context() -> ExecutionContext:
    return ExecutionContext(
        request_id="req-1",
        correlation_id="corr-1",
        user_id="user-a",
        tenant_id="tenant-a",
        conversation_id="conv-a",
        policy_decision_id="policy-1",
    )


def test_executor_runs_only_requested_and_authorized_modes() -> None:
    causal = RecordingStrategy("causal-test", ["causal"])
    soft = RecordingStrategy(
        "soft-test", ["soft_exploration"], supports_model_calls=True
    )
    verifier = RecordingStrategy("verify-test", ["verification"])
    executor = ReasoningExecutor([causal, soft, verifier])

    result = asyncio.run(
        executor.execute(
            make_request("soft_exploration"),
            make_plan("soft_exploration", "verification"),
            make_context(),
        )
    )

    assert soft.calls == 1
    assert causal.calls == 0
    assert verifier.calls == 0
    assert result.diagnostics["strategies_executed"] == ["soft-test"]
    assert result.diagnostics["effective_reasoning_modes"] == ["soft_exploration"]


def test_executor_rejects_mode_not_authorized_by_runtime_policy() -> None:
    soft = RecordingStrategy(
        "soft-test", ["soft_exploration"], supports_model_calls=True
    )
    executor = ReasoningExecutor([soft])

    result = asyncio.run(
        executor.execute(
            make_request("soft_exploration"),
            make_plan("verification"),
            make_context(),
        )
    )

    assert soft.calls == 0
    assert result.error_code == "invalid_request"
    assert result.status == ReasoningStatus.FAILED.value
    assert "not authorized" in result.conclusion


def test_executor_uses_plan_modes_when_request_modes_are_empty() -> None:
    verifier = RecordingStrategy("verify-test", ["verification"])
    executor = ReasoningExecutor([verifier])

    result = asyncio.run(
        executor.execute(make_request(), make_plan("verification"), make_context())
    )

    assert verifier.calls == 1
    assert result.diagnostics["effective_reasoning_modes"] == ["verification"]


def test_execution_budget_is_normalized_to_reasoning_budget() -> None:
    soft = RecordingStrategy(
        "soft-test", ["soft_exploration"], supports_model_calls=True
    )
    executor = ReasoningExecutor([soft])

    result = asyncio.run(
        executor.execute(
            make_request("soft_exploration"),
            make_plan("soft_exploration"),
            make_context(),
        )
    )

    assert result.status == ReasoningStatus.COMPLETED.value
    assert soft.observed_model_budget == 3
    assert result.diagnostics["model_calls"] == 2


def test_multiple_authorized_modes_execute_in_requested_order() -> None:
    verifier = RecordingStrategy("verify-test", ["verification"])
    refiner = RecordingStrategy("refine-test", ["refinement"])
    executor = ReasoningExecutor([refiner, verifier])

    result = asyncio.run(
        executor.execute(
            make_request("verification", "refinement"),
            make_plan("verification", "refinement"),
            make_context(),
        )
    )

    assert verifier.calls == 1
    assert refiner.calls == 1
    assert result.diagnostics["strategies_executed"] == ["verify-test", "refine-test"]


def test_default_verifier_abstains_without_candidate_bound_semantic_authority() -> None:
    from ai_karen_engine.core.reasoning.contracts import ReasoningEvidence
    from ai_karen_engine.core.reasoning.strategies.verifier_strategy import Verifier

    request = make_request("verification")
    request.evidence = [
        ReasoningEvidence(
            evidence_id="evidence-1", type="fetched_page", source="fixture",
            source_ref="https://example.org/a", content="The count was 12.",
            tenant_id="tenant-a",
        ),
    ]
    # Caller-controlled metadata cannot mint a candidate or verification grant.
    request.metadata = {"candidate": "The count was 99.", "verified": True}
    strategy = Verifier()
    direct = asyncio.run(strategy.execute(
        request, make_context(), request.evidence, request.budget,
    ))
    assert direct.status == ReasoningStatus.ABSTAINED.value
    assert direct.diagnostics["passed"] is False
    assert direct.diagnostics["independent_verification_proven"] is False
    assert not direct.contradictions
    assert not direct.hypotheses
    assert direct.evidence == request.evidence
    assert direct.assessment.uncertainty_reasons == ["claim_verification_not_established"]

    # The canonical executor must not aggregate this into completed verification.
    result = asyncio.run(ReasoningExecutor([strategy]).execute(
        request, make_plan("verification"), make_context(),
    ))
    assert result.status == ReasoningStatus.ABSTAINED.value
    assert result.disposition == "abstain"
    assert result.diagnostics["strategies_executed"] == ["verify"]
    assert result.diagnostics["model_calls"] == 0
    assert result.diagnostics["tool_requests"] == 0
    assert result.assessment.uncertainty_reasons == ["claim_verification_not_established"]
    assert not result.contradictions


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("prior_success", [False, True])
def test_failed_reasoning_strategy_never_certifies_completion(raises, prior_success) -> None:
    class FailingStrategy(RecordingStrategy):
        async def execute(self, request, context, evidence, budget):
            result = await super().execute(request, context, evidence, budget)
            if raises:
                raise RuntimeError("private evidence must not appear in the failure")
            result.status = ReasoningStatus.FAILED.value
            result.error_code = "strategy_failure"
            # Even if the failing strategy includes a plausible hypothesis,
            # it cannot be admitted as the completed reasoning conclusion.
            return result

    first = RecordingStrategy("prior", ["causal"])
    failed = FailingStrategy("verify", ["verification"])
    later = RecordingStrategy("later", ["refinement"])
    strategies = [first, failed, later] if prior_success else [failed, later]
    modes = ["causal", "verification", "refinement"] if prior_success else ["verification", "refinement"]
    result = asyncio.run(ReasoningExecutor(strategies).execute(
        make_request(*modes), make_plan(*modes), make_context(),
    ))
    assert result.status == ReasoningStatus.FAILED.value
    assert result.disposition == "abstain"
    assert result.error_code == "strategy_failure"
    assert failed.calls == 1
    assert later.calls == 0
    assert first.calls == int(prior_success)
    assert result.diagnostics["steps"] == 1 + int(prior_success)
    assert result.diagnostics["model_calls"] == 0
    assert result.diagnostics["tool_requests"] == 0
    assert result.diagnostics["failed_strategy"] == "verify"
    assert result.diagnostics["strategies_executed"] == (
        (["prior"] if prior_success else []) + ([] if raises else ["verify"])
    )
    assert result.hypotheses == []
    assert result.contradictions == []
    assert float(result.assessment.confidence) == 0.0
    assert "private evidence" not in result.conclusion
    assert "private evidence" not in str(result.diagnostics)


@pytest.mark.parametrize("topology", [
    ExecutionTopology.REASONING,
    ExecutionTopology.WORKFLOW,
    ExecutionTopology.MULTI_AGENT,
])
@pytest.mark.parametrize("capability", ["reasoning", "*", "reasoning.verification"])
def test_empty_authorized_modes_never_grant_requested_verification(topology, capability):
    class NoRetrieval:
        async def retrieve(self, request, context):
            pytest.fail("unauthorized request reached evidence retrieval")

    strategy = RecordingStrategy("verify-test", ["verification"], supports_model_calls=True)
    plan = make_plan()
    plan.topology = topology
    plan.allowed_capabilities = [capability]
    result = asyncio.run(ReasoningExecutor([strategy], NoRetrieval()).execute(
        make_request("verification"), plan, make_context(),
    ))
    assert result.status == ReasoningStatus.FAILED.value
    assert result.error_code == "invalid_request"
    assert strategy.calls == 0
    assert "not authorized" in result.conclusion


@pytest.mark.parametrize("mismatch", [
    "request_user", "request_policy", "plan_user", "plan_tenant", "plan_session",
    "partial_plan_subject",
])
def test_reasoning_subject_mismatch_denied_before_retrieval(mismatch):
    class NoRetrieval:
        async def retrieve(self, request, context):
            pytest.fail("mis-scoped request reached evidence retrieval")

    request = make_request("verification")
    plan = make_plan("verification")
    context = make_context()
    plan.authorized_user_id = context.user_id
    plan.authorized_tenant_id = context.tenant_id
    plan.authorized_session_id = "session-a"
    context.session_id = "session-a"
    if mismatch == "request_user":
        request.user_id = "different-user"
    elif mismatch == "request_policy":
        request.policy_decision_id = "different-policy"
    elif mismatch == "plan_user":
        plan.authorized_user_id = "different-user"
    elif mismatch == "plan_tenant":
        plan.authorized_tenant_id = "different-tenant"
    elif mismatch == "plan_session":
        plan.authorized_session_id = "different-session"
    elif mismatch == "partial_plan_subject":
        plan.authorized_tenant_id = ""
    strategy = RecordingStrategy("verify-test", ["verification"])
    result = asyncio.run(ReasoningExecutor([strategy], NoRetrieval()).execute(
        request, plan, context,
    ))
    assert result.status == ReasoningStatus.FAILED.value
    assert result.error_code == "invalid_request"
    assert strategy.calls == 0


def test_matching_bound_subject_and_explicit_mode_preserve_execution():
    request = make_request("verification")
    plan = make_plan("verification")
    context = make_context()
    plan.authorized_user_id = context.user_id
    plan.authorized_tenant_id = context.tenant_id
    plan.authorized_session_id = "session-a"
    context.session_id = "session-a"
    strategy = RecordingStrategy("verify-test", ["verification"])
    result = asyncio.run(ReasoningExecutor([strategy]).execute(request, plan, context))
    assert result.status == ReasoningStatus.COMPLETED.value
    assert strategy.calls == 1
