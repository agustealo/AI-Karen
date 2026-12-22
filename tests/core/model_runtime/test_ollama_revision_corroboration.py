"""KIS-05D: controlled HTTP/inventory, real admission, no model qualification."""
import os
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.expression.contracts import ExpressionTask
from ai_karen_engine.core.expression.engines.openai_compatible_engine import OpenAICompatibleEngine
from ai_karen_engine.core.model_runtime import provider_registry_service
from ai_karen_engine.core.model_runtime.governed_model_admission import GovernedToolModelAdmission
from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
    OllamaRevisionEvidenceError, corroborate_consumed_ollama_revision,
    require_matching_installed_revision,
)
from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
from ai_karen_engine.core.runtime.policy.runtime_policy import (
    PolicyEvaluationRequest, RuntimePolicyEnforcer,
)


MODEL = "fixture:latest"
DIGEST = "a" * 64
INVENTORY_READ = "ai_karen_engine.core.model_runtime.provider_execution.read_provider_inventory_json"


class OllamaRevisionCorroborationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://localhost:11434/v1"}))
        self.registry = ProviderRegistryService()
        self.endpoint = self.registry.get_provider_endpoint("ollama-local")
        self.enterContext(patch.object(provider_registry_service, "_provider_registry_service", self.registry))

    def read(self, source="installed", *, model=MODEL, digest=DIGEST, missing=False):
        rows = [] if missing else [{"name": model, "digest": digest}]
        with patch(INVENTORY_READ, return_value={"models": rows}):
            return self.registry.observe_ollama_model_revisions(self.endpoint, source=source)

    def match(self, before, after, endpoint=None):
        return require_matching_installed_revision(
            self.registry, before, after, endpoint=endpoint or self.endpoint, model=MODEL,
        )

    def test_installed_reads_require_exact_fresh_registry_issued_identity(self):
        before, after = self.read(), self.read()
        self.assertEqual(self.match(before, after), DIGEST)
        for fault, candidate in (
            ("missing", self.read(missing=True)),
            ("missing_digest", self.read(digest=None)),
            ("different_digest", self.read(digest="b" * 64)),
            ("foreign_model", self.read(model="other")),
            ("wrong_source", self.read("running")),
            ("copy", replace(after)),
            ("same_observation", before),
        ):
            with self.subTest(fault=fault), self.assertRaises(OllamaRevisionEvidenceError):
                self.match(before, candidate)
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.match(after, before)
        foreign_registry = ProviderRegistryService()
        self.assertFalse(foreign_registry.verifies_revision_inventory_observation(before))
        self.assertFalse(self.registry.verifies_revision_inventory_observation(replace(after)))
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.match(before, after, replace(self.endpoint, base_url="http://localhost:11435/v1"))
        with patch.object(time, "monotonic", return_value=time.monotonic() + 31):
            self.assertFalse(self.registry.verifies_revision_inventory_observation(before))
            with self.assertRaises(OllamaRevisionEvidenceError):
                self.match(before, after)
        self.registry.register_provider_endpoint(replace(self.endpoint, default_model="other"))
        self.registry.register_provider_endpoint(self.endpoint)
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.match(before, after)

    async def make_consumed_transport(self, *, consume=True):
        """Use actual policy, engine and canonical transport with controlled HTTP."""
        issuer = RuntimePolicyEnforcer()
        context = ChatExecutionContext(
            user_id="user", tenant_id="tenant", session_id="session",
            request_id="request", correlation_id="correlation",
            authenticated_user=UserData(
                user_id="user", tenant_id="tenant", roles=["user"], permissions=[],
                is_active=True, is_verified=True,
            ),
        )
        decision = await issuer.evaluate(PolicyEvaluationRequest(
            user_id=context.user_id, tenant_id=context.tenant_id,
            session_id=context.session_id, correlation_id=context.correlation_id,
            max_model_calls=1,
        ))
        self.assertTrue(decision.allowed)
        plan = decision.to_authorized_plan()
        meter = ExecutionBudgetMeter(plan.budget)
        issuer.bind_chat_model_policy(context=context, decision=decision)
        context.bind_runtime_model_authority(plan, meter)
        meter.start()
        admission = GovernedToolModelAdmission(
            plan=plan, meter=meter, user_id=context.user_id, tenant_id=context.tenant_id,
            session_id=context.session_id, policy_decision_id=plan.policy_decision_id,
            request_id=context.request_id, correlation_id=context.correlation_id,
            authenticated_context=context,
        )
        task = ExpressionTask(
            task_id="task", kind="chat", messages=[{"role": "user", "content": "Synthetic fixture."}],
            response_mode="text", required_capabilities=[], forbidden_capabilities=[],
            preferred_provider=self.endpoint.provider_id, preferred_model=MODEL,
            max_tokens=64, temperature=0.0, request_id=context.request_id,
            correlation_id=context.correlation_id, execution_admission=admission,
            remaining_execution_ms=meter.remaining_duration_ms,
            response_schema={"type": "object", "properties": {"value": {"type": "string"}},
                             "required": ["value"], "additionalProperties": False},
        )
        def respond(request):
            return httpx.Response(200, json={
                "model": MODEL,
                "choices": [{"message": {"role": "assistant", "content": '{"value":"fixture"}'},
                             "finish_reason": "stop"}],
            })
        original_client = httpx.AsyncClient
        with patch.object(httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(
            transport=httpx.MockTransport(respond), **kwargs,
        )):
            engine = OpenAICompatibleEngine()
            engine.engine_id = "local"
            result = await engine.generate(task)
        completion = admission.structured_transport_completion
        self.assertIsNotNone(completion)
        self.assertEqual(meter.model_calls, 1)
        if consume:
            self.assertIs(admission.consume_structured_completion(task, result), completion)
        return completion, result

    def corroborate(self, before, after, running, completion, result):
        return corroborate_consumed_ollama_revision(
            self.registry, before, after, running, endpoint=self.endpoint, model=MODEL,
            completion=completion, result=result,
        )

    async def test_consumed_wire_corroboration_is_not_executed_revision_attestation(self):
        before = self.read()
        premature_after = self.read()
        completion, result = await self.make_consumed_transport()
        after, running = self.read(), self.read("running")
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(before, premature_after, running, completion, result)
        observed = self.corroborate(before, after, running, completion, result)
        self.assertEqual(observed.observed_manifest_sha256, DIGEST)
        self.assertIs(observed.executed_model_revision_proven, False)
        self.assertEqual(completion.admission.meter.model_calls, 1)
        for fault, sample, receipt, expression in (
            ("missing_loaded", self.read("running", missing=True), completion, result),
            ("different_loaded_digest", self.read("running", digest="d" * 64), completion, result),
            ("wrong_source", self.read(), completion, result),
            ("forged_loaded", replace(running), completion, result),
            ("wire_destination", running, replace(completion, wire_base_url="http://localhost:11435/v1"), result),
            ("wire_registration", running, replace(completion, wire_registration=object()), result),
            ("missing_wire_registration", running, replace(completion, wire_registration=None), result),
            ("before_dispatch", running, replace(completion, wire_started_monotonic=before.observed_monotonic - 1), result),
            ("after_observation", running, replace(completion, wire_completed_monotonic=running.observed_monotonic + 1), result),
            ("copied_completion", running, replace(completion), result),
            ("copied_result", running, completion, replace(result)),
        ):
            with self.subTest(fault=fault), self.assertRaises(OllamaRevisionEvidenceError):
                self.corroborate(before, after, sample, receipt, expression)
        # A genuine inventory read started after the actual wire handoff is not
        # a pre-dispatch observation, even with a matching manifest.
        late = self.read()
        later_after, later_running = self.read(), self.read("running")
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(late, later_after, later_running, completion, result)
        # A genuine loaded read that precedes the post-execution tags read fails.
        early_running = self.read("running")
        later_after = self.read()
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(before, later_after, early_running, completion, result)
        with patch.object(time, "monotonic", return_value=time.monotonic() + 31):
            with self.assertRaises(OllamaRevisionEvidenceError):
                self.corroborate(before, after, running, completion, result)

    async def test_unconsumed_or_mutated_result_cannot_corroborate(self):
        before = self.read()
        completion, result = await self.make_consumed_transport(consume=False)
        after, running = self.read(), self.read("running")
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(before, after, running, completion, result)
        self.assertIs(completion.admission.consume_structured_completion(completion.task, result), completion)
        result.text += " "
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(before, after, running, completion, result)

    async def test_inventory_read_overlapping_wire_is_not_a_pre_dispatch_fence(self):
        completion, result = await self.make_consumed_transport()
        start = completion.wire_started_monotonic - 1
        finish = (completion.wire_started_monotonic + completion.wire_completed_monotonic) / 2
        ticks = [start]
        def read(_):
            ticks[0] = finish
            return {"models": [{"name": MODEL, "digest": DIGEST}]}
        with patch.object(time, "monotonic", side_effect=lambda: ticks[0]), patch(
            INVENTORY_READ, side_effect=read,
        ):
            overlapping = self.registry.observe_ollama_model_revisions(self.endpoint)
        after, running = self.read(), self.read("running")
        self.assertLess(overlapping.observed_monotonic, completion.wire_started_monotonic)
        self.assertGreaterEqual(overlapping.read_completed_monotonic, completion.wire_started_monotonic)
        with self.assertRaises(OllamaRevisionEvidenceError):
            self.corroborate(overlapping, after, running, completion, result)
