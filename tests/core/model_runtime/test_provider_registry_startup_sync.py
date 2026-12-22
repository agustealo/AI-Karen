"""Startup publication of persisted provider endpoints (PROV-REG-01).

A provider enabled through the admin surface must exist in the canonical
registry after the next process start, without a request probing it first.
Projection stays fail-closed: only records the execution path already accepts
are published, and disabling a provider retires its registration.
"""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from ai_karen_engine.config import llm_provider_config as config

# Bind the resolver's module-level config-manager reference before any test
# patches it: the resolver imports the accessor at module import time, so a
# patch active during its first import would be captured permanently.
from ai_karen_engine.config import provider_execution_resolver  # noqa: F401
from ai_karen_engine.core.model_runtime.provider_registry_service import (
    ProviderRegistryService,
)

TOKEN = "fixture-startup-registration-token"
BASE = "http://127.0.0.1:8645/v1"


class TestPersistedProviderStartupRegistration(TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {
            "KARI_HERMES_PROXY_BASE_URL": BASE,
            "HERMES_PROXY_TOKEN": TOKEN,
        }))
        os.environ.pop("KARI_HERMES_PROXY_ENABLED", None)
        self.manager = config.LLMProviderConfigManager(config_dir=Path(self.directory))
        self.enterContext(mock.patch.object(
            config, "get_provider_config_manager", return_value=self.manager,
        ))
        self.registry = ProviderRegistryService()

    def _ids(self):
        return {endpoint.provider_id for endpoint in self.registry.list_provider_endpoints()}

    def test_enabled_persisted_provider_is_registered_without_a_probe(self):
        self.manager.set_chat_controls("hermes_proxy", provider_enabled=True, chat_enabled=True)
        self.assertNotIn("hermes_proxy", self._ids())

        synced = self.registry.sync_persisted_provider_endpoints()

        self.assertIn("hermes_proxy", {endpoint.provider_id for endpoint in synced})
        endpoint = self.registry.get_provider_endpoint("hermes_proxy")
        self.assertIsNotNone(endpoint)
        self.assertEqual(endpoint.base_url, BASE)
        self.assertEqual(endpoint.api_key_env, config.HERMES_PROXY_TOKEN_ENV)

    def test_disabled_or_uncredentialed_providers_are_not_published(self):
        synced = {endpoint.provider_id for endpoint in self.registry.sync_persisted_provider_endpoints()}
        self.assertNotIn("hermes_proxy", synced)
        if not self.manager.is_provider_configured("openai"):
            self.assertNotIn("openai", synced)

    def test_disable_retires_the_published_registration(self):
        self.manager.set_chat_controls("hermes_proxy", provider_enabled=True, chat_enabled=True)
        self.registry.sync_persisted_provider_endpoints()
        self.assertIn("hermes_proxy", self._ids())

        self.manager.set_chat_controls("hermes_proxy", provider_enabled=False)
        self.registry.sync_persisted_provider_endpoints()

        self.assertNotIn("hermes_proxy", self._ids())
