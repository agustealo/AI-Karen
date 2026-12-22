"""KIS-05C: reserved semantic extraction cannot use ordinary inference."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ai_karen_engine.core.expression.contracts import ExpressionTask
from ai_karen_engine.core.expression.engines.openai_compatible_engine import OpenAICompatibleEngine
from ai_karen_engine.core.expression.errors import ExecutionAdmissionRejected
from ai_karen_engine.core.expression.gateway import ExpressionGateway
from ai_karen_engine.core.model_runtime.model_capabilities import (
    CapabilityQualificationStatus, ModelCapability, ModelCapabilityQualification,
)
from ai_karen_engine.core.model_runtime.model_qualification_authority import (
    SearchSemanticExtractionUnqualified, require_qualified_search_model,
)
from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType
from ai_karen_engine.core.model_runtime.provider_execution import (
    execute_provider_endpoint, execute_structured_provider_endpoint, stream_provider_endpoint,
)
from ai_karen_engine.core.runtime.policy.runtime_policy import (
    PolicyEvaluationRequest, PolicyReasonCode, RuntimePolicyEnforcer,
)
from ai_karen_engine.services.response.response_contracts import (
    SEMANTIC_EXTRACTION_SYSTEM, semantic_extraction_response_schema,
)


def task(**overrides):
    return ExpressionTask(**{
        "task_id": "task", "kind": "chat", "response_mode": "text",
        "messages": [{"role": "user", "content": "Hello"}],
        "required_capabilities": [], "forbidden_capabilities": [],
        **overrides,
    })


class SearchModelQualificationAuthorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_generic_policy_denies_reserved_action_capability_and_mixed_claims(self):
        policy = RuntimePolicyEnforcer()
        for claim in ("search_semantic_extraction", "SEARCH.SEMANTIC_EXTRACTION.execute",
                      "karen.search.semantic_extraction@v1.0.0",
                      "search_semantic_extraction_calibration_v1"):
            for surface in ("action", "capability", "mixed"):
                with self.subTest(claim=claim, surface=surface):
                    result = await policy.evaluate(PolicyEvaluationRequest(
                        user_id="user", tenant_id="tenant", roles=["admin"],
                        permissions=["admin", "data:read", claim],
                        action=claim if surface == "action" else "general_assist",
                        requested_capabilities=([] if surface == "action" else
                            [claim] if surface == "capability" else ["data:read", claim]),
                    ))
                    self.assertFalse(result.allowed)
                    self.assertEqual(result.reason_codes, [PolicyReasonCode.INSUFFICIENT_PERMISSION])
                    self.assertEqual(result.allowed_capabilities, [])
        ordinary = await policy.evaluate(PolicyEvaluationRequest(
            user_id="user", tenant_id="tenant", requested_capabilities=["data:read"],
        ))
        self.assertTrue(ordinary.allowed)
        self.assertEqual(ordinary.allowed_capabilities, ["data:read"])

    async def test_gateway_denies_before_routing_and_direct_engine_contact(self):
        gateway = ExpressionGateway()
        record = ModelCapabilityQualification(
            model_id="model", capability=ModelCapability.SEARCH_SEMANTIC_EXTRACTION,
            status=CapabilityQualificationStatus.QUALIFIED, model_digest="a" * 64,
            evidence_version="search_semantic_extraction_calibration_v1",
            total_cases=13, passed_cases=13, evidence_inventory_sha256="b" * 64,
        )
        cases = (
            task(response_schema=semantic_extraction_response_schema()),
            task(kind="search.semantic_extraction"),
            task(required_capabilities=["search_semantic_extraction"]),
            task(required_provider_capabilities=["search_semantic_extraction"]),
            task(metadata={"execution_mode": "search_semantic_extraction_calibration"}),
            task(response_schema=semantic_extraction_response_schema(),
                 metadata={"qualification": record, "executed_model_digest": record.model_digest}),
            task(execution_admission=SimpleNamespace(plan=SimpleNamespace(
                allowed_capabilities=["search.semantic_extraction.execute"],
            ))),
            task(messages=[{"role": "system", "content": SEMANTIC_EXTRACTION_SYSTEM}]),
        )
        with patch.object(gateway, "_generate", new_callable=AsyncMock) as route:
            for candidate in cases:
                with self.subTest(candidate=candidate.kind, metadata=candidate.metadata), self.assertRaisesRegex(
                    ExecutionAdmissionRejected, "semantic_extraction_unqualified",
                ):
                    await gateway.generate(candidate)
            route.assert_not_awaited()
        with self.assertRaisesRegex(ExecutionAdmissionRejected, "semantic_extraction_unqualified"):
            await OpenAICompatibleEngine().generate(cases[0])

    async def test_transport_denies_schema_or_pinned_prompt_before_wire(self):
        endpoint = ProviderEndpoint(
            provider_id="local", display_name="Local",
            endpoint_type=ProviderEndpointType.OPENAI_COMPATIBLE,
            base_url="http://localhost:11434/v1", supports_streaming=True,
            capabilities=("structured_output", "tools"), default_model="model",
        )
        kwargs = dict(endpoint=endpoint, model="model", max_tokens=64, temperature=0.0)
        with patch(
            "ai_karen_engine.core.model_runtime.provider_execution._post_chat_completions",
            new_callable=AsyncMock,
        ) as wire:
            for schema in (
                semantic_extraction_response_schema(),
                {"allOf": [semantic_extraction_response_schema()]},
                {"properties": {"schema_version": {"enum": ["search_semantic_extraction_v1"]}}},
            ):
                with self.subTest(schema=schema), self.assertRaisesRegex(
                    SearchSemanticExtractionUnqualified, "semantic_extraction_unqualified",
                ):
                    await execute_provider_endpoint(
                        **kwargs, messages=[], response_schema=schema,
                    )
            messages = [{"role": "system", "content": SEMANTIC_EXTRACTION_SYSTEM}]
            with self.assertRaises(SearchSemanticExtractionUnqualified):
                await execute_provider_endpoint(**kwargs, messages=messages)
            with self.assertRaises(SearchSemanticExtractionUnqualified):
                await execute_structured_provider_endpoint(**kwargs, messages=messages, tools=[])
            with self.assertRaises(SearchSemanticExtractionUnqualified):
                async for _ in stream_provider_endpoint(**kwargs, messages=messages, timeout_ms=1000):
                    self.fail("reserved prompt emitted a provider event")
            wire.assert_not_awaited()

    def test_unrelated_structured_response_and_user_text_do_not_claim_permission(self):
        schema = {"type": "object", "properties": {
            "schema_version": {"const": "research_assessment_v1"},
        }}
        require_qualified_search_model(task=task(response_schema=schema))
        require_qualified_search_model(messages=[
            {"role": "user", "content": SEMANTIC_EXTRACTION_SYSTEM},
            {"role": "system", "content": "Answer the user."},
        ])
        cyclic = {}
        cyclic["schema"] = cyclic
        require_qualified_search_model(response_schema=cyclic)
