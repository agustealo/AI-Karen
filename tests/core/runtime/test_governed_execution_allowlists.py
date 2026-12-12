from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.cortex.executive import CortexExecutionDecider

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
    RuntimeExecutionMode,
)
from ai_karen_engine.core.runtime.policy import (
    PolicyEvaluationRequest,
    RuntimePolicyEnforcer,
)
from ai_karen_engine.core.runtime.policy.runtime_policy import PolicyReasonCode, ProviderConstraints


def _request() -> ChatExecutionRequest:
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "Execute the saved task."}],
        context=ChatExecutionContext(
            user_id="user-a",
            tenant_id="tenant-a",
            session_id="task:task-1",
            conversation_id="task:task-1",
            request_id="request-1",
            correlation_id="correlation-1",
            roles=["member"],
        ),
        metadata={
            "requested_agents": ["research-agent", "verification-agent"],
            "agent_delegation": True,
            "force_graph": True,
        },
    )


def _cognitive() -> ExecutionDecision:
    return ExecutionDecision(
        execution_mode=RuntimeExecutionMode.GRAPH,
        graph_required=True,
        topology=ExecutionTopology.MULTI_AGENT,
        intent="saved_task",
        requires_agent_delegation=True,
        tool_requirements=["search"],
        plugin_candidates=["source-verifier"],
        max_steps=4,
        max_model_calls=4,
        policy_constraints={"risk_signals": {}},
    )


@pytest.mark.asyncio
async def test_runtime_policy_authorizes_requested_agents_as_typed_constraints():
    pipeline = RuntimeDecisionPipeline.__new__(RuntimeDecisionPipeline)
    pipeline._policy = RuntimePolicyEnforcer()

    policy = await pipeline._evaluate_execution_policy(_request(), _cognitive())

    assert policy.allowed is True
    # Metadata requests delegation but does not grant specialist execution.
    assert policy.runtime_constraints["agent_delegation"] is True
    assert policy.runtime_constraints["allowed_agents"] == []
    assert policy.runtime_constraints["allowed_tools"] == ["search"]
    assert policy.runtime_constraints["allowed_plugins"] == ["source-verifier"]

    plan = policy.to_authorized_plan()
    assert plan.allowed_agents == []
    assert plan.allowed_tools == ["search"]
    assert plan.allowed_plugins == ["source-verifier"]
    assert plan.authorized_user_id == "user-a"
    assert plan.authorized_tenant_id == "tenant-a"


@pytest.mark.asyncio
async def test_policy_allowlists_survive_decision_and_chat_plan_boundary():
    pipeline = RuntimeDecisionPipeline.__new__(RuntimeDecisionPipeline)
    pipeline._policy = RuntimePolicyEnforcer()
    request = _request()
    cognitive = _cognitive()

    policy = await pipeline._evaluate_execution_policy(request, cognitive)
    decision = pipeline._apply_execution_policy(cognitive, policy)

    # The decision boundary must not turn advisory candidates into grants.
    assert decision.policy_constraints["allowed_agents"] == []
    assert decision.policy_constraints["allowed_tools"] == ["search"]
    assert decision.policy_constraints["allowed_plugins"] == ["source-verifier"]

    runtime = ChatRuntime.__new__(ChatRuntime)
    plan = runtime._build_authorized_plan(request, decision)

    assert plan.allowed_agents == []
    assert plan.allowed_tools == ["search"]
    assert plan.allowed_plugins == ["source-verifier"]
    assert plan.authorized_user_id == "user-a"
    assert plan.authorized_tenant_id == "tenant-a"
    assert plan.authorized_session_id == "task:task-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("delegation_requested", [False, True])
async def test_cortex_delegation_topology_remains_unauthorized(
    delegation_requested: bool,
) -> None:
    # Supply deterministic Intelligence analysis at the existing CORTEX seam;
    # execute the real cognitive decision, not a preconstructed decision.
    decider = CortexExecutionDecider.__new__(CortexExecutionDecider)
    decider._force_graph = False
    analysis = decider._default_analysis()
    analysis["agent_delegation"] = delegation_requested
    decider._analyze_request = AsyncMock(return_value=analysis)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Help me plan a project."}],
        context=_request().context,
    )

    decision = await decider.decide(request)

    decider._analyze_request.assert_awaited_once()
    assert decision.topology == (
        ExecutionTopology.MULTI_AGENT if delegation_requested else ExecutionTopology.DIRECT
    )
    assert decision.execution_mode == (
        RuntimeExecutionMode.GRAPH if delegation_requested else RuntimeExecutionMode.DIRECT
    )
    assert decision.is_graph_required is delegation_requested
    assert decision.requires_agent_delegation is delegation_requested
    assert ("agent_delegation_required" in decision.reason_codes) is delegation_requested
    assert decision.policy_decision_id is None
    assert decision.policy_version == ""
    assert decision.policy_reason_codes == []
    assert decision.memory_write_allowed is False


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["action", "capability", "mixed"])
@pytest.mark.parametrize("claim", [
    "knowledge.calibration.annotation",
    "knowledge.calibration.annotation.execute",
    "knowledge.calibration.annotation.future",
    " KNOWLEDGE.CALIBRATION.ANNOTATION.EXECUTE ",
])
async def test_generic_policy_cannot_mint_calibration_annotation_authority(
    surface: str, claim: str,
) -> None:
    policy = RuntimePolicyEnforcer()
    request = PolicyEvaluationRequest(
        user_id="user-a", tenant_id="tenant-a",
        session_id="session-a", correlation_id="correlation-a",
        action=claim if surface == "action" else "general_assist",
        requested_capabilities=(
            [] if surface == "action" else [claim] if surface == "capability"
            else ["data:read", claim]
        ),
        roles=["admin"], permissions=["admin", claim, "data:read"],
        environment="test", max_model_calls=1,
        provider_constraints=ProviderConstraints(
            eligible_providers=["ollama-local"], local_only=True, external_allowed=False,
        ),
    )

    decision = await policy.evaluate(request)

    assert decision.allowed is False
    assert decision.reason_codes == [PolicyReasonCode.INSUFFICIENT_PERMISSION]
    assert decision.denied_capabilities == ["knowledge.calibration.annotation"]
    assert decision.allowed_capabilities == []
    assert decision.to_authorized_plan().allowed_capabilities == []


@pytest.mark.asyncio
async def test_calibration_reservation_preserves_ordinary_policy_capabilities() -> None:
    decision = await RuntimePolicyEnforcer().evaluate(PolicyEvaluationRequest(
        user_id="user-a", tenant_id="tenant-a",
        requested_capabilities=["data:read"],
    ))
    assert decision.allowed is True
    assert decision.allowed_capabilities == ["data:read"]


@pytest.mark.asyncio
async def test_cortex_calibration_annotation_hint_cannot_grant_authority() -> None:
    pipeline = RuntimeDecisionPipeline.__new__(RuntimeDecisionPipeline)
    pipeline._policy = RuntimePolicyEnforcer()
    cognitive = _cognitive()
    cognitive.required_capabilities = ["knowledge.calibration.annotation.execute"]

    policy = await pipeline._evaluate_execution_policy(_request(), cognitive)
    denied = pipeline._apply_execution_policy(cognitive, policy)

    assert policy.allowed is False
    assert policy.allowed_capabilities == []
    assert policy.reason_codes == [PolicyReasonCode.INSUFFICIENT_PERMISSION]
    assert denied.required_capabilities == []
    assert denied.max_model_calls == 0
    assert denied.tool_requirements == []
    assert denied.plugin_candidates == []
    assert denied.memory_write_allowed is False
