"""KHERMES-01: real local HTTP fixture, existing registry and transport.

The fixture proves the wire contract and denial behavior, not a live Hermes
installation, remote model qualification or signed-in browser acceptance.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, mock

from ai_karen_engine.config import llm_provider_config as config
from ai_karen_engine.core.model_runtime import provider_execution as execution
from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType
from ai_karen_engine.core.model_runtime.provider_policy import evaluate_provider_policy
from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService
from ai_karen_engine.core.model_runtime.runtime_engine import EndpointKind, Locality, RuntimeEngine

TOKEN = "fixture-not-a-real-hermes-token"
MODEL = "fixture/Hermes-model"


class _ProxyFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, status, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self):
        authorization = self.headers.get("Authorization")
        return authorization == "Bearer " + TOKEN or (
            self.server.accept_any_bearer and bool(authorization)
        )

    def do_GET(self):
        self.server.gets.append(self.headers.get("Authorization"))
        if not self._allowed():
            self._reply(401, {"error": "unauthorized"})
        elif self.path != "/v1/models":
            self._reply(404, {"error": "unexpected endpoint"})
        else:
            self._reply(200, {"data": [{"id": item} for item in self.server.models]})

    def do_POST(self):
        if not self._allowed():
            self._reply(401, {"error": "unauthorized"})
            return
        if self.path != "/v1/chat/completions":
            self._reply(404, {"error": "unexpected endpoint"})
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(payload)
        model = self.server.observed_model or payload["model"]
        if payload["stream"]:
            def frame(delta, finish=None):
                return "data: " + json.dumps({
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }) + "\n\n"
            body = frame({"role": "assistant", "content": "fixture reply"})
            body += frame({}, "stop")
            if self.server.complete_stream:
                body += "data: [DONE]\n\n"
            self._reply(200, body.encode(), "text/event-stream")
        else:
            self._reply(200, {
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "fixture reply"}, "finish_reason": "stop"}],
            })


class TestHermesProxyProvider(TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _ProxyFixture)
        self.server.gets = []
        self.server.posts = []
        self.server.models = [MODEL, MODEL]
        self.server.observed_model = None
        self.server.complete_stream = True
        self.server.accept_any_bearer = False
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.enterContext(mock.patch.dict(os.environ, {
            "KARI_HERMES_PROXY_BASE_URL": self.url,
            "HERMES_PROXY_TOKEN": TOKEN,
        }))
        os.environ.pop("KARI_HERMES_PROXY_ENABLED", None)
        self.directory = self.enterContext(TemporaryDirectory())
        self.manager = config.LLMProviderConfigManager(config_dir=Path(self.directory))
        self.enterContext(mock.patch.object(config, "get_provider_config_manager", return_value=self.manager))
        self.registry = ProviderRegistryService()
        self.enterContext(mock.patch(
            "ai_karen_engine.core.model_runtime.provider_registry_service.get_provider_registry_service",
            return_value=self.registry,
        ))

    def enable(self):
        self.manager.set_chat_controls("hermes_proxy", provider_enabled=True, chat_enabled=True)
        endpoint = self.registry.get_provider_endpoint("hermes_proxy")
        self.assertIsNotNone(endpoint)
        return endpoint

    def text(self, endpoint, **kwargs):
        return asyncio.run(execution.execute_provider_endpoint(
            endpoint, messages=[{"role": "user", "content": "synthetic harmless test"}],
            model=kwargs.pop("model", MODEL), max_tokens=20, temperature=0,
            timeout_ms=5000, **kwargs,
        ))

    def stream(self, endpoint, **kwargs):
        async def collect():
            return [event async for event in execution.stream_provider_endpoint(
                endpoint, messages=[{"role": "user", "content": "synthetic harmless test"}],
                model=MODEL, max_tokens=20, temperature=0, timeout_ms=5000, **kwargs,
            )]
        return asyncio.run(collect())

    def test_default_off_and_upgrade_config(self):
        saved = self.manager.get_provider("hermes_proxy")
        self.assertFalse(saved.enabled)
        self.assertFalse(saved.chat_enabled)
        self.assertEqual(saved.models, [])
        self.assertIsNone(saved.default_model)
        self.assertIsNone(self.registry.get_provider_endpoint("hermes_proxy"))
        self.assertEqual(self.server.gets, [])

    def test_exact_local_destination_and_external_classification(self):
        endpoint = self.enable()
        self.assertEqual(endpoint.kind, EndpointKind.CLOUD_PROVIDER)
        self.assertEqual(endpoint.locality, Locality.CLOUD)
        self.assertEqual(endpoint.runtime_engine, RuntimeEngine.REMOTE_API)
        self.assertTrue(endpoint.tenant_scoped)
        self.assertFalse(endpoint.fallback_eligible)
        self.assertFalse(endpoint.supports_embeddings)
        self.assertNotIn("structured_output", endpoint.capabilities)
        self.assertNotIn("tool_calling", endpoint.capabilities)
        self.assertTrue(execution.provider_endpoint_requires_external_permission(endpoint))
        self.assertFalse(evaluate_provider_policy("hermes_proxy", external_enabled=False).allowed)
        self.assertTrue(evaluate_provider_policy("hermes_proxy", external_enabled=True).allowed)
        self.assertIsNone(self.registry.get_personal_model_provider_endpoint("hermes_proxy"))

    def test_proxy_token_is_not_direct_nous_key_and_endpoint_mutation_denied(self):
        self.enable()
        self.assertEqual(self.manager.get_api_key("hermes_proxy"), TOKEN)
        self.assertEqual(self.manager.credential_secret_name("nous"), "NOUS_API_KEY")
        with self.assertRaisesRegex(ValueError, "installation-managed"):
            self.manager.update_provider("hermes_proxy", {
                "endpoint": replace(self.manager.get_provider("hermes_proxy").endpoint,
                                    base_url="https://untrusted.example/v1"),
            })
        self.assertEqual(self.registry.get_provider_endpoint("hermes_proxy").base_url, self.url)
        for bad in (
            "http://169.254.169.254:8645/v1", "https://example.org:8645/v1",
            "http://localhost:8645/v1?leak=1", "http://user@localhost:8645/v1",
            "http://localhost:8645/v1/", "http://localhost:8645/api",
        ):
            with self.subTest(bad=bad), mock.patch.dict(os.environ, {"KARI_HERMES_PROXY_BASE_URL": bad}):
                self.assertIsNone(config.approved_hermes_proxy_base_url())
                self.assertIsNone(self.registry.get_provider_endpoint("hermes_proxy"))

    def test_authenticated_inventory_has_negative_controls(self):
        self.assertEqual(execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN), [MODEL])
        self.assertEqual(self.server.gets, [None, "Bearer karen-proxy-negative-control", "Bearer " + TOKEN])
        self.assertEqual(self.server.posts, [])
        self.server.gets.clear()
        self.server.accept_any_bearer = True
        with self.assertRaisesRegex(execution.ProviderExecutionError, "authentication_unverified"):
            execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN)
        self.assertEqual(len(self.server.gets), 2)

    def test_missing_token_and_invalid_inventory_fail_closed(self):
        with self.assertRaisesRegex(execution.ProviderExecutionError, "connection_not_configured"):
            execution.discover_hermes_proxy_model_ids(self.url, api_key=None)
        self.assertEqual(self.server.gets, [])
        for model in ("auto", "malformed model", TOKEN):
            with self.subTest(model=model):
                self.server.models = [model]
                with self.assertRaisesRegex(execution.ProviderExecutionError, "inventory_invalid_model"):
                    execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN)

    def test_portal_alias_pointers_are_excluded_not_published(self):
        aliases = [
            "~anthropic/claude-sonnet-latest",
            "~google/gemini-helium-latest",
            "~deepseek/deepseek-flash-latest:tee",
        ]
        self.server.models = [MODEL, *aliases]
        self.assertEqual(
            execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN),
            [MODEL],
        )

    def test_alias_shape_preserves_denials(self):
        # A token echo inside an otherwise valid alias id still fails closed.
        self.server.models = ["~anthropic/claude-sonnet-latest" + TOKEN]
        with self.assertRaisesRegex(execution.ProviderExecutionError, "inventory_invalid_model"):
            execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN)
        self.server.models = ["~malformed model"]
        with self.assertRaisesRegex(execution.ProviderExecutionError, "inventory_invalid_model"):
            execution.discover_hermes_proxy_model_ids(self.url, api_key=TOKEN)

    def test_real_http_text_and_sse_preserve_observed_identity(self):
        endpoint = self.enable()
        result = self.text(endpoint)
        self.assertEqual((result.provider_id, result.model, result.runtime_engine), ("hermes_proxy", MODEL, "remote_api"))
        self.assertEqual(result.text, "fixture reply")
        events = self.stream(endpoint)
        self.assertEqual([event.kind for event in events], ["delta", "complete"])
        self.assertEqual(events[-1].result.model, MODEL)
        self.assertEqual(events[-1].result.provider_id, "hermes_proxy")
        self.assertEqual([payload["stream"] for payload in self.server.posts], [False, True])
        self.assertEqual([payload["model"] for payload in self.server.posts], [MODEL, MODEL])

    def test_local_only_default_model_and_unregistered_alias_never_wire(self):
        endpoint = self.enable()
        for call in (lambda: self.text(endpoint, local_only=True), lambda: self.stream(endpoint, local_only=True)):
            with self.assertRaisesRegex(execution.ProviderExecutionError, "private_evidence_local_only"):
                call()
        with self.assertRaisesRegex(execution.ProviderExecutionError, "model_selection_required"):
            self.text(endpoint, model=None)
        alias = ProviderEndpoint("custom", "Not Hermes", ProviderEndpointType.OPENAI_COMPATIBLE, base_url=self.url)
        self.assertTrue(execution.provider_endpoint_requires_external_permission(alias))
        with self.assertRaisesRegex(execution.ProviderExecutionError, "registered_identity"):
            self.text(alias)
        self.assertEqual(self.server.posts, [])

    def test_revoke_or_disable_committed_config_rejects_stale_endpoint(self):
        endpoint = self.enable()
        self.manager.set_chat_controls("hermes_proxy", provider_enabled=False)
        self.assertIsNone(self.registry.get_provider_endpoint("hermes_proxy"))
        with self.assertRaisesRegex(execution.ProviderExecutionError, "credential_unavailable"):
            self.text(endpoint)
        self.assertEqual(self.server.posts, [])

    def test_wrong_model_and_incomplete_stream_do_not_certify_success(self):
        endpoint = self.enable()
        self.server.observed_model = "wrong-model"
        with self.assertRaisesRegex(execution.ProviderExecutionError, "requested_model_mismatch"):
            self.text(endpoint)
        with self.assertRaisesRegex(execution.ProviderExecutionError, "requested_model_mismatch"):
            self.stream(endpoint)
        self.server.observed_model = None
        self.server.complete_stream = False
        with self.assertRaisesRegex(execution.ProviderExecutionError, "stream_incomplete"):
            self.stream(endpoint)
