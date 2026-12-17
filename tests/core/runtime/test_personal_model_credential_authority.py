"""Personal model API keys require host-verified grants, not request hints."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.contracts import ExecutionTopology
from ai_karen_engine.core.runtime.policy.runtime_policy import (
    PolicyEvaluationRequest,
    PolicyReasonCode,
    ProviderConstraints,
    RuntimePolicyEnforcer,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claimed_permissions",
    [
        [],
        ["model.personal_key.execute"],
        ["admin", "model.personal_key.execute"],
    ],
)
async def test_untrusted_policy_request_cannot_mint_personal_model_key_grant(
    claimed_permissions: list[str],
) -> None:
    decision = await RuntimePolicyEnforcer().evaluate(
        PolicyEvaluationRequest(
            user_id="user-1",
            tenant_id="tenant-1",
            session_id="session-1",
            permissions=claimed_permissions,
            requested_capabilities=["network_access", "model.personal_key.execute"],
            provider_constraints=ProviderConstraints(
                eligible_providers=["openai"],
                forbidden_providers=[],
                local_only=False,
                external_allowed=True,
            ),
        )
    )
    assert decision.allowed is False
    assert decision.reason_codes == [PolicyReasonCode.INSUFFICIENT_PERMISSION]
    assert decision.denied_capabilities == ["model.personal_key.execute"]
    assert "model.personal_key.execute" not in decision.to_authorized_plan().allowed_capabilities


@pytest.mark.asyncio
async def test_ordinary_policy_capability_remains_available() -> None:
    decision = await RuntimePolicyEnforcer().evaluate(
        PolicyEvaluationRequest(
            user_id="user-1",
            tenant_id="tenant-1",
            requested_capabilities=["network_access"],
        )
    )
    assert decision.allowed is True
    assert decision.to_authorized_plan().allowed_capabilities == ["network_access"]


def test_cognitive_decision_cannot_inject_personal_key_into_chat_plan() -> None:
    context = ChatExecutionContext(
        user_id="user-1",
        tenant_id="tenant-1",
        session_id="session-1",
        correlation_id="corr-1",
    )
    request = ChatExecutionRequest(messages=[], context=context)
    decision = SimpleNamespace(
        time_budget_ms=1000,
        max_model_calls=1,
        tool_requirements=[],
        max_steps=1,
        execution_mode=SimpleNamespace(value="normal"),
        policy_reason_codes=[],
        risk_level=SimpleNamespace(value="low"),
        required_capabilities=["network_access", "model.personal_key.execute"],
        memory_write_allowed=False,
        policy_constraints={
            "allowed_tools": [],
            "allowed_plugins": [],
            "allowed_agents": [],
            "personal_model_credential": {
                "provider_id": "openai",
                "model_id": "selected",
                "credential_id": "untrusted",
            },
        },
        plugin_candidates=[],
        policy_decision_id="policy-1",
        topology=ExecutionTopology.DIRECT,
        memory_scope="session",
        reasoning_modes=[],
        workflow_id=None,
        intent="chat",
        reason_codes=[],
    )
    plan = ChatRuntime._build_authorized_plan(None, request, decision)
    assert plan.allowed_capabilities == ["network_access"]
    assert plan.provider_constraints == {}
    assert plan.matches_execution_scope(
        user_id="user-1", tenant_id="tenant-1", session_id="session-1"
    )

@pytest.fixture
def personal_admission(monkeypatch):
    from uuid import uuid4
    from unittest.mock import AsyncMock

    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.config import runtime, llm_provider_config
    from ai_karen_engine.core.expression import settings
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.services.identity_vault import credential_vault_service

    principal = UserData(user_id=str(uuid4()), tenant_id=str(uuid4()), roles=["user"])
    context = ChatExecutionContext(
        user_id=principal.user_id, tenant_id=principal.tenant_id, session_id="session",
        request_id="request", correlation_id="correlation", authenticated_user=principal,
    )
    request = PolicyEvaluationRequest(
        user_id=context.user_id, tenant_id=context.tenant_id,
        session_id=context.session_id, correlation_id=context.correlation_id,
        action="general_assist", max_model_calls=2,
        requested_duration_ms=1000, roles=["super_admin"],
        permissions=["admin"], requested_capabilities=["network_access"],
    )
    policies = SimpleNamespace(
        allow_external_engines=True, require_admin_for_external=True,
        allow_personal_external_engines=True,
    )
    config = SimpleNamespace(enabled=True, chat_enabled=True, chat_model_visibility={})
    candidate = AsyncMock(return_value=uuid4())
    session = AsyncMock()
    monkeypatch.setattr(runtime, "local_only_mode_enabled", lambda: False)
    monkeypatch.setattr(runtime, "production_environment_declared", lambda: False)
    monkeypatch.setattr(runtime, "get_runtime_settings", lambda: runtime.RuntimeSettings(environment=runtime.Environment.LOCAL))
    monkeypatch.setattr(settings, "get_expression_settings", lambda: SimpleNamespace(policies=policies))
    monkeypatch.setattr(llm_provider_config, "get_provider_config_manager",
                        lambda: SimpleNamespace(get_provider=lambda _id: config))
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service",
                        lambda: SimpleNamespace(get_personal_model_provider_endpoint=lambda provider: SimpleNamespace(
                            provider_id=provider, enabled=True, fallback_eligible=False)))
    async def snapshot(**kwargs):
        locator = await candidate(**kwargs)
        return (locator, "2026-01-01T00:00:00.000000+00:00") if locator is not None else None

    monkeypatch.setattr(credential_vault_service, "get_credential_vault_service",
                        lambda: SimpleNamespace(find_unambiguous_owned_model_key_candidate=candidate,
                                                read_owned_model_key_authorization_snapshot=snapshot))
    monkeypatch.setattr(ChatExecutionContext, "revalidate_runtime_attachment_session", session)
    return SimpleNamespace(
        context=context, request=request, policies=policies, config=config,
        candidate=candidate, session=session, issuer=RuntimePolicyEnforcer(),
    )


async def _admit_personal(fixture):
    return await fixture.issuer.evaluate_personal_model_chat(
        context=fixture.context, request=fixture.request, provider_id="openai", model_id="selected",
    )


@pytest.mark.asyncio
async def test_personal_admission_commits_exact_credential_in_original_policy(personal_admission):
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

    f = personal_admission
    decision = await _admit_personal(f)
    f.session.assert_awaited_once()
    f.candidate.assert_awaited_once_with(
        context=f.context, provider_id="openai", consented_model_id="selected",
    )
    plan = decision.to_authorized_plan()
    assert plan.provider_constraints["personal_model_credential"] == {
        "credential_id": str(f.candidate.return_value), "provider_id": "openai", "model_id": "selected",
    }
    assert plan.provider_constraints["personal_model_credential_revision"] == "2026-01-01T00:00:00.000000+00:00"
    assert plan.budget.max_model_calls == 1
    assert plan.budget.max_tool_calls == plan.budget.max_reasoning_steps == 0
    assert plan.budget.max_duration_ms == 1000
    assert f.issuer.verifies_chat_model_policy(context=f.context, plan=plan)
    meter = ExecutionBudgetMeter(plan.budget)
    f.context.bind_runtime_model_authority(plan, meter)
    assert f.context.original_runtime_model_plan(meter) is plan
    with pytest.raises(PermissionError):
        await _admit_personal(f)
    f.candidate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "no_consent", "disabled", "hidden", "external_disabled", "personal_disabled",
    "wrong_actor", "tool", "attachment", "forbidden", "high_risk",
    "forged_capability", "revoked_session",
])
async def test_personal_admission_rejects_unqualified_or_untrusted_requests(personal_admission, case):
    f = personal_admission
    if case == "no_consent":
        f.candidate.return_value = None
    elif case == "disabled":
        f.config.chat_enabled = False
    elif case == "hidden":
        f.config.chat_model_visibility = {"selected": False}
    elif case == "external_disabled":
        f.policies.allow_external_engines = False
    elif case == "personal_disabled":
        f.policies.allow_personal_external_engines = False
    elif case == "wrong_actor":
        f.request.user_id = "another-user"
    elif case == "tool":
        f.request.execution_topology = {"tool_requirements": ["search"]}
    elif case == "attachment":
        f.request.attachment_references = [{"id": "private"}]
    elif case == "forbidden":
        f.request.forbidden_capabilities = ["network_access"]
    elif case == "high_risk":
        f.request.risk_signals = {"score": 0.9}
    elif case == "forged_capability":
        f.request.requested_capabilities.append("model.personal_key.execute")
    elif case == "revoked_session":
        f.session.side_effect = PermissionError("revoked")
    with pytest.raises(PermissionError):
        await _admit_personal(f)
    assert "_runtime_policy_issuance" not in vars(f.context)
    if case not in {"no_consent", "high_risk"}:
        f.candidate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["key", "revision", "model", "provider", "fallback", "capability", "budget"])
async def test_issuer_rejects_substituted_personal_plan_before_initial_binding(personal_admission, change):
    from uuid import uuid4

    f = personal_admission
    decision = await _admit_personal(f)
    plan = decision.to_authorized_plan()
    if change == "key":
        plan.provider_constraints["personal_model_credential"]["credential_id"] = str(uuid4())
    elif change == "revision":
        plan.provider_constraints["personal_model_credential_revision"] = "substituted"
    elif change == "model":
        plan.provider_constraints["model"] = "different"
    elif change == "provider":
        plan.provider_constraints["provider"] = "different"
    elif change == "fallback":
        plan.provider_constraints["eligible_providers"].append("different")
    elif change == "capability":
        plan.allowed_capabilities.remove("model.personal_key.execute")
    elif change == "budget":
        plan.budget.max_model_calls = 2
    assert not f.issuer.verifies_chat_model_policy(context=f.context, plan=plan)
    assert f.issuer.verifies_chat_model_policy(context=f.context, plan=decision.to_authorized_plan())


@pytest.mark.asyncio
async def test_generic_issuer_cannot_attach_personal_credential_claim(personal_admission):
    f = personal_admission
    decision = await f.issuer.evaluate(f.request)
    f.issuer.bind_chat_model_policy(context=f.context, decision=decision)
    plan = decision.to_authorized_plan()
    plan.provider_constraints["personal_model_credential"] = {
        "provider_id": "openai", "model_id": "selected", "credential_id": "forged",
    }
    assert not f.issuer.verifies_chat_model_policy(context=f.context, plan=plan)
    f.candidate.assert_not_awaited()

@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", [False, True])
async def test_canonical_gateway_dispatches_only_issued_personal_transport(personal_admission, monkeypatch, stream, failure):
    from unittest.mock import AsyncMock, MagicMock
    from ai_karen_engine.core.expression.contracts import ExpressionTask
    from ai_karen_engine.core.expression.gateway import ExpressionGateway
    from ai_karen_engine.core.expression.settings import ExpressionSettings
    from ai_karen_engine.core.expression.engines import openai_compatible_engine as engine_module
    from ai_karen_engine.core.model_runtime import provider_registry_service
    from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
    from ai_karen_engine.core.model_runtime.provider_execution import ProviderExecutionError, ProviderExecutionResult
    from ai_karen_engine.core.expression.errors import EngineUnavailableError
    from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType
    from ai_karen_engine.core.model_runtime.runtime_engine import EndpointKind, EndpointProtocol, RuntimeEngine, Locality
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

    f = personal_admission
    decision = await _admit_personal(f)
    plan = decision.to_authorized_plan()
    meter = ExecutionBudgetMeter(plan.budget)
    f.context.bind_runtime_model_authority(plan, meter)
    admission = GovernedToolModelAdmission(
        plan=plan, meter=meter, user_id=f.context.user_id, tenant_id=f.context.tenant_id,
        session_id=f.context.session_id, policy_decision_id=plan.policy_decision_id,
        request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        authenticated_context=f.context,
    )
    endpoint = ProviderEndpoint(
        provider_id="openai", display_name="OpenAI",
        endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
        base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
        kind=EndpointKind.CLOUD_PROVIDER, protocol=EndpointProtocol.OPENAI_COMPATIBLE,
        runtime_engine=RuntimeEngine.REMOTE_API, locality=Locality.CLOUD,
        fallback_eligible=False, tenant_scoped=True, supports_streaming=True,
        capabilities=("chat_completion", "text_generation", "streaming"),
        metadata={"configuration_owner": "llm_provider_config"},
    )
    shared = MagicMock(side_effect=AssertionError("personal plan must not select a shared endpoint"))
    personal = MagicMock(return_value=endpoint)
    monkeypatch.setattr(provider_registry_service, "get_provider_registry_service",
                        lambda: SimpleNamespace(get_provider_endpoint=shared,
                            get_personal_model_provider_endpoint=personal))
    async def external_permission():
        return f.issuer.authorize_external_provider_execution(
            context=f.context, plan=plan, expression_policies=f.policies,
        )
    sink = AsyncMock() if stream else None
    task = ExpressionTask(
        task_id="personal-chat", kind="chat", messages=[{"role": "user", "content": "Hello"}],
        response_mode="text", required_capabilities=list(plan.allowed_capabilities),
        forbidden_capabilities=[], preferred_provider="openai", preferred_model="selected",
        max_tokens=32, temperature=0.1, timeout_ms=1000,
        request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        execution_admission=admission, remaining_execution_ms=meter.remaining_duration_ms,
        authorize_external_engine_attempt=external_permission, token_sink=sink,
    )
    # Direct shared admission cannot spend this plan, even for the same target.
    with pytest.raises(PermissionError, match="personal_model_shared_transport_denied"):
        await admission.reserve_transport(endpoint, model="selected", max_tokens=32)
    assert meter.model_calls == 0
    with pytest.raises(PermissionError, match="personal_model_shared_transport_denied"):
        await admission.reserve_local_embedding(model="selected")
    assert meter.model_calls == 0

    receipt = ProviderExecutionResult(
        text="Verified personal reply.", model="selected", provider_id="openai",
        runtime_engine=RuntimeEngine.REMOTE_API.value, finish_reason="stop",
    )
    calls = []
    async def transport_once(target, **kwargs):
        grant = kwargs["personal_model_grant"]
        assert target is endpoint and grant.context is f.context
        assert grant.plan is plan and grant.meter is meter
        assert grant.credential_id == f.candidate.return_value
        assert grant.model_id == kwargs["model"] == "selected"
        calls.append(grant)
        # Controlled transport double represents the Vault's one reservation.
        assert await meter.reserve_model_execution(external=True, output_token_limit=kwargs["max_tokens"])
        if failure:
            raise ProviderExecutionError("provider_test_unavailable")
        return receipt

    async def stream_once(target, **kwargs):
        result = await transport_once(target, **kwargs)
        yield SimpleNamespace(kind="delta", delta=result.text)
        yield SimpleNamespace(kind="complete", result=result)

    monkeypatch.setattr(engine_module, "execute_provider_endpoint", transport_once)
    monkeypatch.setattr(engine_module, "stream_provider_endpoint", stream_once)
    settings = ExpressionSettings()
    settings.policies.allow_external_engines = True
    settings.policies.require_admin_for_external = True
    settings.policies.allow_personal_external_engines = True
    settings.engines["cloud"].enabled = True
    gateway = ExpressionGateway(settings)
    if failure:
        with pytest.raises(EngineUnavailableError, match="provider_test_unavailable"):
            await gateway.generate(task)
        assert meter.model_calls == 1 and len(calls) == 1
        personal.assert_called_once_with("openai")
        shared.assert_not_called()
        if sink is not None:
            sink.assert_not_awaited()
        return
    result = await gateway.generate(task)
    assert result.text == receipt.text and result.provider == "openai"
    assert result.model == "selected" and result.metadata["fallback_level"] == 0
    assert meter.model_calls == 1 and len(calls) == 1
    personal.assert_called_once_with("openai")
    shared.assert_not_called()
    if sink is not None:
        sink.assert_awaited_once_with(receipt.text)
    # A changed target is not a preference override and cannot reach transport.
    task.preferred_model = "different"
    with pytest.raises(PermissionError):
        await gateway.generate(task)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_personal_gateway_does_not_fallback_when_cloud_engine_disabled(personal_admission, monkeypatch):
    from unittest.mock import MagicMock
    from ai_karen_engine.core.expression import gateway as gateway_module
    from ai_karen_engine.core.expression.contracts import ExpressionTask
    from ai_karen_engine.core.expression.errors import EngineUnavailableError
    from ai_karen_engine.core.expression.settings import ExpressionSettings
    from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

    f = personal_admission
    decision = await _admit_personal(f)
    plan = decision.to_authorized_plan()
    meter = ExecutionBudgetMeter(plan.budget)
    f.context.bind_runtime_model_authority(plan, meter)
    admission = GovernedToolModelAdmission(
        plan=plan, meter=meter, user_id=f.context.user_id, tenant_id=f.context.tenant_id,
        session_id=f.context.session_id, policy_decision_id=plan.policy_decision_id,
        request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        authenticated_context=f.context,
    )
    task = ExpressionTask(
        task_id="personal-chat", kind="chat", messages=[], response_mode="text",
        required_capabilities=list(plan.allowed_capabilities), forbidden_capabilities=[],
        preferred_provider="openai", preferred_model="selected", max_tokens=32, temperature=0.1,
        timeout_ms=1000, request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        execution_admission=admission, remaining_execution_ms=meter.remaining_duration_ms,
    )
    forbidden_engine = MagicMock(side_effect=AssertionError("no alternate engine"))
    monkeypatch.setattr(gateway_module, "get_engine", forbidden_engine)
    settings = ExpressionSettings()
    settings.engines["cloud"].enabled = False
    with pytest.raises(EngineUnavailableError):
        await gateway_module.ExpressionGateway(settings).generate(task)
    forbidden_engine.assert_not_called()
    assert meter.model_calls == 0

@pytest.mark.asyncio
async def test_explicit_personal_selection_uses_original_issuer_not_cognitive_claim(personal_admission):
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonalModelAdmissionDenied

    f = personal_admission
    pipeline = RuntimeDecisionPipeline(policy=f.issuer)
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}], context=f.context,
        preferred_provider="openai", preferred_model="selected", model_connection_scope="personal",
    )
    cognitive = ExecutionDecision(
        intent="general_assist", required_capabilities=["network_access"],
        max_model_calls=2, max_steps=0, time_budget_ms=1000,
    )
    policy = await pipeline._evaluate_execution_policy(request, cognitive)
    selected = pipeline._apply_execution_policy(cognitive, policy)
    plan = ChatRuntime._build_authorized_plan(None, request, selected)
    meter = ExecutionBudgetMeter(plan.budget)
    f.context.bind_runtime_model_authority(plan, meter)
    assert plan.provider_constraints["personal_model_credential"]["credential_id"] == str(f.candidate.return_value)
    assert plan.degraded_allowed is False
    assert f.issuer.authorize_external_provider_execution(
        context=f.context, plan=plan, expression_policies=f.policies,
    )
    f.policies.allow_personal_external_engines = False
    assert not f.issuer.authorize_external_provider_execution(
        context=f.context, plan=plan, expression_policies=f.policies,
    )
    with pytest.raises(PersonalModelAdmissionDenied):
        await pipeline._evaluate_execution_policy(request, cognitive)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing_model", "not_enabled", "production", "local_only", "attachment", "search", "wrong_topology"])
async def test_personal_selection_denies_without_generic_policy_fallback(personal_admission, monkeypatch, case):
    from unittest.mock import AsyncMock
    from ai_karen_engine.config import runtime
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonalModelAdmissionDenied

    f = personal_admission
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}], context=f.context,
        preferred_provider="openai", preferred_model="selected", model_connection_scope="personal",
    )
    cognitive = ExecutionDecision(intent="general_assist", max_model_calls=1)
    if case == "missing_model":
        request.preferred_model = None
    elif case == "not_enabled":
        f.policies.allow_personal_external_engines = False
    elif case == "production":
        monkeypatch.setattr(runtime, "production_environment_declared", lambda: True)
    elif case == "local_only":
        monkeypatch.setattr(runtime, "local_only_mode_enabled", lambda: True)
    elif case == "attachment":
        request.attachment_references = [{"id": "attachment"}]
    elif case == "search":
        request.search_retrieval_options = object()
    elif case == "wrong_topology":
        cognitive.topology = ExecutionTopology.WORKFLOW
    generic = AsyncMock(side_effect=AssertionError("personal denial must not evaluate shared plan"))
    monkeypatch.setattr(f.issuer, "evaluate", generic)
    pipeline = RuntimeDecisionPipeline(policy=f.issuer)
    with pytest.raises(PersonalModelAdmissionDenied):
        await pipeline._evaluate_execution_policy(request, cognitive)
    generic.assert_not_awaited()
    f.candidate.assert_not_awaited()


@pytest.mark.asyncio
async def test_personal_opt_in_never_authorizes_shared_external_plan(personal_admission):
    from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

    f = personal_admission
    decision = await f.issuer.evaluate(f.request)
    f.issuer.bind_chat_model_policy(context=f.context, decision=decision)
    plan = decision.to_authorized_plan()
    meter = ExecutionBudgetMeter(plan.budget)
    f.context.bind_runtime_model_authority(plan, meter)
    assert f.policies.require_admin_for_external is True
    assert not f.issuer.authorize_external_provider_execution(
        context=f.context, plan=plan, expression_policies=f.policies,
    )
    f.candidate.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["match", "substitution", "unavailable", "string", "zero"])
async def test_personal_issuer_requires_exact_expected_credential(personal_admission, case):
    from uuid import UUID, uuid4

    f = personal_admission
    expected = f.candidate.return_value
    if case == "substitution":
        f.candidate.return_value = uuid4()
    elif case == "unavailable":
        f.candidate.return_value = None
    elif case == "string":
        expected = str(expected)
    elif case == "zero":
        expected = UUID(int=0)
    kwargs = dict(
        context=f.context, request=f.request, provider_id="openai",
        model_id="selected", expected_credential_id=expected,
    )
    if case == "match":
        decision = await f.issuer.evaluate_personal_model_chat(**kwargs)
        plan = decision.to_authorized_plan()
        assert plan.provider_constraints["personal_model_credential"] == {
            "credential_id": str(expected), "provider_id": "openai", "model_id": "selected",
        }
        assert f.issuer.verifies_chat_model_policy(context=f.context, plan=plan)
        assert plan.budget.max_model_calls == 1
        assert plan.budget.max_tool_calls == plan.budget.max_reasoning_steps == 0
    else:
        with pytest.raises(PermissionError, match="personal_model_chat_admission_denied"):
            await f.issuer.evaluate_personal_model_chat(**kwargs)
        assert "_runtime_policy_issuance" not in vars(f.context)
        assert "_runtime_model_authority" not in vars(f.context)
    if case in {"string", "zero"}:
        f.session.assert_not_awaited()
        f.candidate.assert_not_awaited()
    else:
        f.candidate.assert_awaited_once_with(
            context=f.context, provider_id="openai", consented_model_id="selected",
            expected_credential_id=expected,
        )



@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "valid", "missing_binding", "foreign_lease", "wrong_model", "shared_substitution",
    "replacement_credential", "revoked", "changed_lease_after_issuance",
])
async def test_personal_pipeline_binds_original_issuer_to_durable_lease(personal_admission, monkeypatch, case):
    from dataclasses import replace
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonalModelAdmissionDenied
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
    from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease, ChatRunModelSelection

    f = personal_admission
    f.context.conversation_id = str(uuid4())
    credential = f.candidate.return_value
    selection = ChatRunModelSelection("personal", "openai", "selected", credential)
    lease = ChatRunLease(
        execution_id=str(uuid4()), lease_token=str(uuid4()),
        tenant_id=f.context.tenant_id, user_id=f.context.user_id,
        conversation_id=f.context.conversation_id, transport_run_id="run",
        request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        submission_id="draft-v1-1", model_selection=selection,
    )
    if case == "missing_binding":
        lease = replace(lease, model_selection=None)
    elif case == "foreign_lease":
        lease = replace(lease, user_id=str(uuid4()))
    elif case == "replacement_credential":
        f.candidate.return_value = uuid4()
    elif case == "revoked":
        f.candidate.return_value = None
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}], context=f.context,
        preferred_provider="openai", preferred_model="other" if case == "wrong_model" else "selected",
        model_connection_scope="shared" if case == "shared_substitution" else "personal",
        runtime_run_lease=lease,
    )
    generic = AsyncMock(side_effect=AssertionError("must not substitute shared policy"))
    monkeypatch.setattr(f.issuer, "evaluate", generic)
    pipeline = RuntimeDecisionPipeline(policy=f.issuer)
    cognitive = ExecutionDecision(
        intent="general_assist", required_capabilities=["network_access"],
        max_model_calls=2, max_steps=0, time_budget_ms=1000,
    )
    if case in {"valid", "changed_lease_after_issuance"}:
        decision = await pipeline._evaluate_execution_policy(request, cognitive)
        selected = pipeline._apply_execution_policy(cognitive, decision)
        f.candidate.assert_awaited_once_with(
            context=f.context, provider_id="openai", consented_model_id="selected",
            expected_credential_id=credential,
        )
        if case == "changed_lease_after_issuance":
            request.runtime_run_lease = replace(lease, model_selection=replace(selection, credential_id=uuid4()))
            with pytest.raises(PersonalModelAdmissionDenied):
                ChatRuntime._build_authorized_plan(None, request, selected)
        else:
            plan = ChatRuntime._build_authorized_plan(None, request, selected)
            assert plan.provider_constraints["personal_model_credential"]["credential_id"] == str(credential)
            assert plan.degraded_allowed is False
    else:
        with pytest.raises(PersonalModelAdmissionDenied):
            await pipeline._evaluate_execution_policy(request, cognitive)
        assert "_runtime_policy_issuance" not in vars(f.context)
        if case not in {"replacement_credential", "revoked"}:
            f.candidate.assert_not_awaited()
    generic.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "empty", "loaded", "context_denied", "history_rejected", "history_failed",
    "not_found", "foreign_owner", "memory_read", "memory_write", "forged_capability",
])
async def test_full_personal_decision_pipeline_preserves_owned_conversation_only(
    personal_admission, monkeypatch, case,
):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    from ai_karen_engine.core.runtime.chat_runtime_contract import PersonalModelAdmissionDenied
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import TranscriptHistoryResult
    from ai_karen_engine.core.runtime.decision_pipeline import RuntimeDecisionPipeline
    from ai_karen_engine.core.runtime.evidence_resolver import RuntimeEvidenceResolver
    from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
    from ai_karen_engine.core.runtime.policy.runtime_policy import PolicyDecision
    from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease, ChatRunModelSelection

    f = personal_admission
    f.context.conversation_id = str(uuid4())
    credential = f.candidate.return_value
    selection = ChatRunModelSelection("personal", "openai", "selected", credential)
    lease = ChatRunLease(
        execution_id=str(uuid4()), lease_token=str(uuid4()),
        tenant_id=f.context.tenant_id, user_id=f.context.user_id,
        conversation_id=f.context.conversation_id, transport_run_id="run",
        request_id=f.context.request_id, correlation_id=f.context.correlation_id,
        submission_id="draft-v1-1", model_selection=selection,
    )
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "Hello"}], context=f.context,
        preferred_provider="openai", preferred_model="selected",
        model_connection_scope="personal", runtime_run_lease=lease,
    )
    history_state = {
        "history_rejected": "rejected", "history_failed": "failed",
        "not_found": "not_found", "loaded": "loaded",
    }.get(case, "empty")
    history = AsyncMock(return_value=TranscriptHistoryResult(
        status=history_state, conversation_id=f.context.conversation_id,
    ))
    owner = AsyncMock(side_effect=PermissionError("foreign") if case == "foreign_owner" else None)
    gateway = SimpleNamespace(load_history=history, require_owned_conversation=owner)
    monkeypatch.setattr(conversation_runtime_gateway, "get_conversation_runtime_gateway", lambda: gateway)
    cognitive = ExecutionDecision(
        intent="general_assist", required_capabilities=["network_access"],
        max_model_calls=2, max_steps=0, time_budget_ms=1000,
    )
    if case == "memory_read":
        cognitive.memory_recall_required = True
    elif case == "memory_write":
        cognitive.policy_constraints["memory_write_requested"] = True
    elif case == "forged_capability":
        cognitive.required_capabilities.append("model.personal_key.execute")
    original_evaluate = f.issuer.evaluate

    async def context_only(policy_request):
        assert policy_request.action == "context.resolve"
        assert policy_request.requested_capabilities == ["conversation.read"]
        if case == "context_denied":
            return PolicyDecision(
                decision_id="deny-context", policy_version="v2", allowed=False,
                denied_capabilities=["conversation.read"],
            )
        return await original_evaluate(policy_request)

    context_policy = AsyncMock(side_effect=context_only)
    monkeypatch.setattr(f.issuer, "evaluate", context_policy)
    pipeline = RuntimeDecisionPipeline(
        cortex=SimpleNamespace(decide=AsyncMock(return_value=cognitive)),
        policy=f.issuer, evidence_resolver=RuntimeEvidenceResolver(conversation_gateway=gateway),
    )
    if case in {"empty", "loaded"}:
        decision = await pipeline.decide(request)
        plan = ChatRuntime._build_authorized_plan(None, request, decision)
        assert "conversation.read" in plan.allowed_capabilities
        assert "memory.write" not in plan.allowed_capabilities
        assert "memory.read" not in plan.allowed_capabilities
        assert plan.budget.max_model_calls == 1
        assert plan.degraded_allowed is False
        assert plan.provider_constraints["personal_model_credential"]["credential_id"] == str(credential)
        owner.assert_awaited_once_with(f.context)
        f.candidate.assert_awaited_once_with(
            context=f.context, provider_id="openai", consented_model_id="selected",
            expected_credential_id=credential,
        )
    else:
        with pytest.raises(PersonalModelAdmissionDenied):
            await pipeline.decide(request)
        f.candidate.assert_not_awaited()
        assert "_runtime_policy_issuance" not in vars(f.context)
    if case in {"memory_read", "memory_write"}:
        context_policy.assert_not_awaited()
        history.assert_not_awaited()
    else:
        context_policy.assert_awaited_once()
        if case == "context_denied":
            history.assert_not_awaited()
        else:
            history.assert_awaited_once()


@pytest.mark.parametrize("case,expected", [
    ("eligible", True), ("disabled", False), ("chat_disabled", False),
    ("model_hidden", False), ("fallback", False), ("wrong_provider", False),
])
def test_personal_target_eligibility_reuses_config_and_registry(personal_admission, monkeypatch, case, expected):
    from ai_karen_engine.core.model_runtime import provider_registry_service
    f = personal_admission
    if case == "disabled":
        f.config.enabled = False
    elif case == "chat_disabled":
        f.config.chat_enabled = False
    elif case == "model_hidden":
        f.config.chat_model_visibility["selected"] = False
    if case in {"fallback", "wrong_provider"}:
        monkeypatch.setattr(provider_registry_service, "get_provider_registry_service", lambda: SimpleNamespace(
            get_personal_model_provider_endpoint=lambda provider: SimpleNamespace(
                provider_id="other" if case == "wrong_provider" else provider,
                enabled=True, fallback_eligible=case == "fallback",
            ),
        ))
    assert f.issuer.personal_model_target_eligible("openai", "selected") is expected
    f.candidate.assert_not_awaited()
    f.session.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["enabled", "disabled", "revoked_session", "policy_changed"])
async def test_personal_connection_catalog_projects_only_eligible_owner_locators(personal_admission, monkeypatch, case):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from ai_karen_engine.services.identity_vault import credential_vault_service

    f = personal_admission
    first, hidden, invalid, cursor = (uuid4() for _ in range(4))
    f.config.chat_model_visibility["hidden"] = False
    if case == "disabled":
        f.policies.allow_personal_external_engines = False
    if case == "revoked_session":
        f.session.side_effect = PermissionError("revoked")
    async def read_page(**kwargs):
        if case == "policy_changed":
            f.policies.allow_personal_external_engines = False
        return [(first, "openai", "selected"), (hidden, "openai", "hidden"),
                (invalid, "openai", "AUTO")], cursor
    read = AsyncMock(side_effect=read_page)
    monkeypatch.setattr(credential_vault_service, "get_credential_vault_service", lambda: SimpleNamespace(
        list_owned_consented_model_key_candidates=read,
        find_unambiguous_owned_model_key_candidate=f.candidate,
    ))
    if case == "revoked_session":
        with pytest.raises(PermissionError):
            await f.issuer.read_personal_model_connections(context=f.context, limit=10)
    else:
        receipt = await f.issuer.read_personal_model_connections(context=f.context, limit=10)
        assert receipt == ({
            "policy_enabled": True, "connections": [{"scope": "personal", "provider": "openai",
                "model": "selected", "credential_id": str(first)}],
            "next_cursor": str(cursor), "runtime_authorized": False,
        } if case == "enabled" else {
            "policy_enabled": False, "connections": [], "next_cursor": None, "runtime_authorized": False,
        })
    if case in {"disabled", "revoked_session"}:
        read.assert_not_awaited()
    else:
        read.assert_awaited_once_with(context=f.context, limit=10, after=None)
    f.session.assert_awaited_once()
    f.candidate.assert_not_awaited()
    assert "_runtime_policy_issuance" not in vars(f.context)
