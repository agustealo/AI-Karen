"""Live, isolated Identity Vault plugin credential proof with enforced tenant RLS.

Only runs against /karen_plugin_vault_test; this dedicated database is disposable.
It applies canonical Identity Vault migrations 7/8 then the plugin slot migration
and proves real encryption, no-readback, CAS, revocation and audit rollback.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ai_karen_engine.core.security.encryption_utils import decrypt_data
from ai_karen_engine.services.identity_vault.credential_vault_service import (
    CredentialVaultService,
    PluginCredentialConflict,
)


@pytest.mark.asyncio
async def test_live_plugin_secret_enrollment_rotation_revoke_and_audit_rollback(monkeypatch):
    dsn = os.getenv("PLUGIN_VAULT_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Dedicated PLUGIN_VAULT_TEST_DATABASE_URL is not configured")
    if urlparse(dsn).path != "/karen_plugin_vault_test":
        pytest.fail("Plugin Vault test must use /karen_plugin_vault_test")

    pg_dsn = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    raw = await asyncpg.connect(pg_dsn)
    role = "plugin_vault_test_" + uuid.uuid4().hex[:12]
    engine = None
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    plugin_id, field_key = "vault-test", "api_key"
    repo_root = Path(__file__).resolve().parents[2]
    try:
        await raw.execute("CREATE TABLE IF NOT EXISTS public.tenants (id uuid PRIMARY KEY)")
        migrations = (
            "20260827070000_07_identity_vault.sql",
            "20260827080000_08_identity_vault_tenant_scope.sql",
            "20261114050000_53_plugin_vault_binding.sql",
        )
        for filename in migrations:
            await raw.execute(
                (repo_root / "supabase/migrations" / filename).read_text(encoding="utf-8")
            )
        await raw.execute(
            "INSERT INTO public.tenants(id) VALUES($1),($2)",
            tenant_a, tenant_b,
        )
        await raw.execute(f'CREATE ROLE "{role}" NOLOGIN')
        await raw.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        await raw.execute(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON '
            f'public.identity_providers, public.credentials, '
            f'public.credential_secrets, public.credential_audit_events, '
            f'public.plugin_credential_slots TO "{role}"'
        )

        engine = create_async_engine(
            pg_dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
            pool_size=5,
            max_overflow=0,
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def scoped_session():
            async with factory() as session:
                # All repository operations run under this non-superuser.
                await session.execute(text(f'SET LOCAL ROLE "{role}"'))
                try:
                    yield session
                finally:
                    # Vault commits writes itself. Roll back any read-only transaction.
                    await session.rollback()

        vault = CredentialVaultService()
        vault._session_scope = scoped_session

        def write_args(secret, revision, tenant=tenant_a):
            return {
                "tenant_id": tenant,
                "actor_user_id": "plugin-admin",
                "plugin_id": plugin_id,
                "field_key": field_key,
                "secret_value": secret,
                "expected_revision": revision,
                "correlation_id": "test-correlation",
            }

        missing = await vault.list_plugin_credential_status(
            tenant_id=tenant_a,
            plugin_id=plugin_id,
            field_keys=frozenset({field_key}),
        )
        assert missing[field_key] == {
            "configured": False, "status": "missing", "revision": 0,
        }
        saved = await vault.write_plugin_credential(**write_args("test-secret-a", 0))
        assert saved == {"configured": True, "status": "active", "revision": 1}

        status_a = await vault.list_plugin_credential_status(
            tenant_id=tenant_a, plugin_id=plugin_id, field_keys=frozenset({field_key}),
        )
        status_b = await vault.list_plugin_credential_status(
            tenant_id=tenant_b, plugin_id=plugin_id, field_keys=frozenset({field_key}),
        )
        assert status_a[field_key]["status"] == "active"
        assert status_b[field_key]["status"] == "missing"
        assert "test-secret-a" not in str(status_a)

        secret_row = await raw.fetchrow(
            "SELECT secret.encrypted_value FROM public.credential_secrets AS secret "
            "JOIN public.plugin_credential_slots AS slot ON "
            "slot.tenant_id = secret.tenant_id AND slot.credential_id = secret.credential_id "
            "WHERE slot.tenant_id = $1 AND slot.plugin_id = $2 AND slot.field_key = $3",
            tenant_a, plugin_id, field_key,
        )
        assert secret_row is not None
        assert secret_row["encrypted_value"] != "test-secret-a"
        assert decrypt_data(secret_row["encrypted_value"].encode("ascii")) == "test-secret-a"

        # FORCE RLS holds even if a direct query omits the application's tenant filter.
        async with scoped_session() as session:
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :id, true)"),
                {"id": str(tenant_b)},
            )
            forbidden = await session.execute(text(
                "SELECT plugin_id FROM public.plugin_credential_slots "
                "WHERE tenant_id = CAST(:tenant AS uuid)"
            ), {"tenant": str(tenant_a)})
            assert forbidden.scalars().all() == []

        # Two concurrent writers observed the same revision. Only one can commit.
        outcomes = await asyncio.gather(
            vault.write_plugin_credential(**write_args("test-secret-b", 1)),
            vault.write_plugin_credential(**write_args("test-secret-c", 1)),
            return_exceptions=True,
        )
        assert len([entry for entry in outcomes if isinstance(entry, dict) and entry.get("revision") == 2]) == 1
        assert len([entry for entry in outcomes if isinstance(entry, PluginCredentialConflict)]) == 1

        original = await raw.fetchval(
            "SELECT encrypted_value FROM public.credential_secrets AS secret "
            "JOIN public.plugin_credential_slots AS slot "
            "ON slot.tenant_id=secret.tenant_id AND slot.credential_id=secret.credential_id "
            "WHERE slot.tenant_id=$1 AND slot.plugin_id=$2 AND slot.field_key=$3",
            tenant_a, plugin_id, field_key,
        )

        # Prevent audited persistence: no false success, no vault mutation survives.
        await raw.execute(
            f'REVOKE INSERT ON public.credential_audit_events FROM "{role}"'
        )
        with pytest.raises(Exception, match="permission denied"):
            await vault.write_plugin_credential(
                **write_args("this-must-roll-back", 2)
            )
        await raw.execute(
            f'GRANT INSERT ON public.credential_audit_events TO "{role}"'
        )
        assert await raw.fetchval(
            "SELECT encrypted_value FROM public.credential_secrets AS secret "
            "JOIN public.plugin_credential_slots AS slot "
            "ON slot.tenant_id=secret.tenant_id AND slot.credential_id=secret.credential_id "
            "WHERE slot.tenant_id=$1 AND slot.plugin_id=$2 AND slot.field_key=$3",
            tenant_a, plugin_id, field_key,
        ) == original

        receipt = await vault.revoke_plugin_credential(
            tenant_id=tenant_a,
            actor_user_id="plugin-admin",
            plugin_id=plugin_id,
            field_key=field_key,
            expected_revision=2,
            correlation_id="revoke-correlation",
        )
        assert receipt == {"configured": False, "status": "revoked", "revision": 3}
        assert await raw.fetchval(
            "SELECT count(*) FROM public.credential_secrets AS secret "
            "JOIN public.plugin_credential_slots AS slot "
            "ON slot.tenant_id=secret.tenant_id AND slot.credential_id=secret.credential_id "
            "WHERE slot.tenant_id=$1 AND slot.plugin_id=$2 AND slot.field_key=$3",
            tenant_a, plugin_id, field_key,
        ) == 0
        with pytest.raises(PluginCredentialConflict):
            await vault.revoke_plugin_credential(
                tenant_id=tenant_a, actor_user_id="plugin-admin",
                plugin_id=plugin_id, field_key=field_key,
                expected_revision=2, correlation_id="replay",
            )

        renewed = await vault.write_plugin_credential(
            **write_args("test-secret-after-revocation", 3)
        )
        assert renewed == {"configured": True, "status": "active", "revision": 4}
        audit = await raw.fetch(
            "SELECT event_type, action, audit_metadata FROM public.credential_audit_events "
            "WHERE tenant_id=$1 ORDER BY timestamp, id",
            tenant_a,
        )
        operations = {row["action"] for row in audit}
        assert "plugin_credential_created" in operations
        assert "plugin_credential_rotated" in operations
        assert "plugin_credential_revoked" in operations
        assert "this-must-roll-back" not in str(audit)
        assert "test-secret-after-revocation" not in str(audit)
        assert all(
            set(
                json.loads(row["audit_metadata"])
                if isinstance(row["audit_metadata"], str)
                else row["audit_metadata"]
            ) <= {"plugin_id", "field_key"}
            for row in audit
        )
        assert all(
            (
                json.loads(row["audit_metadata"])
                if isinstance(row["audit_metadata"], str)
                else row["audit_metadata"]
            ).get("plugin_id") == plugin_id
            for row in audit
        )

        # Host-only personal key candidate proof runs in the same disposable
        # PostgreSQL database, under the same restricted tenant role. This
        # metadata read must never decrypt, grant execution, or use another
        # tenant's credential.
        from ai_karen_engine.auth.models import UserData
        from ai_karen_engine.core.runtime.chat_runtime_contract import (
            ChatExecutionContext,
        )
        from ai_karen_engine.core.security.encryption_utils import encrypt_data

        owner = "personal-owner"
        provider_uuid = uuid.uuid4()
        credential_a = uuid.uuid4()
        credential_b = uuid.uuid4()
        await raw.execute(
            "INSERT INTO public.identity_providers "
            "(id, tenant_id, provider_id, display_name, provider_type, "
            "config, supported_capabilities, enabled, is_system) "
            "VALUES ($1, $2, 'openai', 'Registered OpenAI', 'api_key', "
            "$3::json, '[]'::json, true, true)",
            provider_uuid, tenant_a,
            json.dumps({"managed_for": "model_api_key"}),
        )
        await raw.execute(
            "INSERT INTO public.credentials "
            "(id, tenant_id, name, provider_id, status, "
            "credential_type, created_by) "
            "VALUES ($1, $2, 'Test personal key', $3, 'active', "
            "'model_api_key', $4)",
            credential_a, tenant_a, provider_uuid, owner,
        )
        await raw.execute(
            "INSERT INTO public.credential_secrets "
            "(id, tenant_id, credential_id, secret_type, encrypted_value) "
            "VALUES ($1, $2, $3, 'api_key', $4)",
            uuid.uuid4(), tenant_a, credential_a,
            encrypt_data("non-production-personal-test-key").decode("ascii"),
        )

        def owner_context(tenant_id):
            return ChatExecutionContext(
                user_id=owner, tenant_id=str(tenant_id),
                request_id="candidate-integration",
                session_id="candidate-session",
                correlation_id="candidate-correlation",
                authenticated_user=UserData(
                    user_id=owner, tenant_id=str(tenant_id),
                    is_active=True, is_verified=True,
                ),
            )

        owner_a = owner_context(tenant_a)
        owner_b = owner_context(tenant_b)
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) == credential_a
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_b, provider_id="openai",
        ) is None
        await raw.execute(
            "INSERT INTO public.credentials "
            "(id, tenant_id, name, provider_id, status, "
            "credential_type, created_by) "
            "VALUES ($1, $2, 'Second personal key', $3, 'active', "
            "'model_api_key', $4)",
            credential_b, tenant_a, provider_uuid, owner,
        )
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) is None
        assert await vault.revoke_owned_credential(
            credential_b, tenant_a, owner, reason="integration_test",
        ) is True
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) == credential_a
        await raw.execute(
            "UPDATE public.identity_providers SET enabled = false "
            "WHERE id = $1 AND tenant_id = $2",
            provider_uuid, tenant_a,
        )
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) is None
        await raw.execute(
            "UPDATE public.identity_providers SET enabled = true, "
            "config = $3::json WHERE id = $1 AND tenant_id = $2",
            provider_uuid, tenant_a,
            json.dumps({"managed_for": "plugin_credentials"}),
        )
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) is None
        await raw.execute(
            "UPDATE public.identity_providers SET config = $3::json "
            "WHERE id = $1 AND tenant_id = $2",
            provider_uuid, tenant_a,
            json.dumps({"managed_for": "model_api_key"}),
        )
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) == credential_a
        # A persisted owner opt-in must match the exact model. It remains
        # consent metadata, not authorization to read the encrypted key.
        from ai_karen_engine.database.models.identity_vault import (
            CredentialSecretCreate,
        )

        consented_model = "gpt-4o-mini"
        assert await vault.set_owned_personal_model_chat_consent(
            credential_id=credential_a,
            tenant_id=tenant_a,
            user_id=owner,
            model_id=consented_model,
            enabled=True,
            correlation_id="live-consent-enabled",
        ) is True
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
            consented_model_id=consented_model,
        ) == credential_a
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
            consented_model_id="some-other-model",
        ) is None
        stored_metadata = await raw.fetchval(
            "SELECT credential_metadata FROM public.credentials "
            "WHERE id = $1 AND tenant_id = $2", credential_a, tenant_a,
        )
        if isinstance(stored_metadata, str):
            stored_metadata = json.loads(stored_metadata)
        assert stored_metadata["personal_model_chat_consent"] == {
            "enabled": True, "model_id": consented_model,
        }

        # Explicit opt-out must clear stored consent without re-provisioning.
        assert await vault.set_owned_personal_model_chat_consent(
            credential_id=credential_a,
            tenant_id=tenant_a,
            user_id=owner,
            model_id=None,
            enabled=False,
            correlation_id="live-consent-disabled",
        ) is True
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
            consented_model_id=consented_model,
        ) is None

        # A newly rotated secret must not inherit the previous selection.
        assert await vault.set_owned_personal_model_chat_consent(
            credential_id=credential_a,
            tenant_id=tenant_a,
            user_id=owner,
            model_id=consented_model,
            enabled=True,
            correlation_id="live-consent-before-rotation",
        ) is True
        rotated = await vault.rotate_owned_credential(
            credential_a,
            [CredentialSecretCreate(
                secret_type="api_key",
                encrypted_value="non-production-rotated-model-test-key",
            )],
            tenant_a, owner,
        )
        assert rotated is not None
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
            consented_model_id=consented_model,
        ) is None
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) == credential_a
        rotated_metadata = await raw.fetchval(
            "SELECT credential_metadata FROM public.credentials "
            "WHERE id = $1 AND tenant_id = $2", credential_a, tenant_a,
        )
        if isinstance(rotated_metadata, str):
            rotated_metadata = json.loads(rotated_metadata)
        assert "personal_model_chat_consent" not in rotated_metadata

        await raw.execute(
            "UPDATE public.credentials "
            "SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
            "WHERE id = $1 AND tenant_id = $2",
            credential_a, tenant_a,
        )
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai",
        ) is None
        assert await raw.fetchval(
            "SELECT count(*) FROM public.credential_audit_events "
            "WHERE tenant_id = $1 AND action = 'personal_model_credential_resolved'",
            tenant_a,
        ) == 0

        # KPROV: qualify the actual locator catalog and original policy-to-Vault
        # release boundary against the same restricted role and disposable DB.
        # Only session verification and runtime configuration are controlled;
        # no HTTP provider call or live authenticated browser is claimed.
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from ai_karen_engine.config import runtime, llm_provider_config
        from ai_karen_engine.core.expression import settings
        from ai_karen_engine.core.model_runtime import provider_registry_service
        from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
        from ai_karen_engine.core.runtime.policy.runtime_policy import (
            PolicyEvaluationRequest, RuntimePolicyEnforcer,
        )
        from ai_karen_engine.services.identity_vault import credential_vault_service

        low_key, high_key = sorted((uuid.uuid4(), uuid.uuid4()))
        synthetic_key = "non-production-catalog-proof-key"
        for locator in (low_key, high_key):
            await raw.execute(
                "INSERT INTO public.credentials "
                "(id, tenant_id, name, provider_id, status, credential_type, created_by) "
                "VALUES ($1, $2, 'Catalog proof key', $3, 'active', 'model_api_key', $4)",
                locator, tenant_a, provider_uuid, owner,
            )
            await raw.execute(
                "INSERT INTO public.credential_secrets "
                "(id, tenant_id, credential_id, secret_type, encrypted_value) "
                "VALUES ($1, $2, $3, 'api_key', $4)",
                uuid.uuid4(), tenant_a, locator,
                encrypt_data(synthetic_key).decode("ascii"),
            )

        async def consent(locator, enabled):
            assert await vault.set_owned_personal_model_chat_consent(
                credential_id=locator, tenant_id=tenant_a, user_id=owner,
                model_id=consented_model if enabled else None,
                enabled=enabled, correlation_id="catalog-consent-proof",
            ) is True

        async def exact(locator, context=owner_a):
            return await vault.find_unambiguous_owned_model_key_candidate(
                context=context, provider_id="openai", consented_model_id=consented_model,
                expected_credential_id=locator,
            )

        async def catalog(context=owner_a, *, limit=50, after=None):
            return await vault.list_owned_consented_model_key_candidates(
                context=context, limit=limit, after=after,
            )

        await consent(high_key, True)
        # The first scanned key has no consent, yet the cursor must advance.
        first_page, cursor = await catalog(limit=1)
        assert first_page == [] and cursor == low_key
        assert type(cursor) is uuid.UUID
        second_page, terminal = await catalog(limit=1, after=cursor)
        assert second_page == [(high_key, "openai", consented_model)] and terminal is None
        assert type(second_page[0][0]) is uuid.UUID
        assert await catalog(owner_b) == ([], None)
        foreign_owner = ChatExecutionContext(
            user_id="other-personal-owner", tenant_id=str(tenant_a),
            request_id="foreign-candidate", session_id="foreign-session",
            correlation_id="foreign-candidate",
            authenticated_user=UserData(
                user_id="other-personal-owner", tenant_id=str(tenant_a),
                is_active=True, is_verified=True, roles=["user"],
            ),
        )
        assert await catalog(foreign_owner) == ([], None)
        assert await exact(high_key, foreign_owner) is None
        assert await exact(high_key, owner_b) is None
        assert await exact(low_key) is None
        await consent(low_key, True)
        assert await catalog() == ([
            (low_key, "openai", consented_model),
            (high_key, "openai", consented_model),
        ], None)
        assert await exact(low_key) == low_key
        exact_high = await exact(high_key)
        assert exact_high == high_key and type(exact_high) is uuid.UUID
        assert await vault.find_unambiguous_owned_model_key_candidate(
            context=owner_a, provider_id="openai", consented_model_id=consented_model,
        ) is None

        async def resolution_count():
            return await raw.fetchval(
                "SELECT count(*) FROM public.credential_audit_events "
                "WHERE tenant_id=$1 AND action='personal_model_credential_resolved'",
                tenant_a,
            )

        assert await resolution_count() == 0
        with monkeypatch.context() as controlled:
            controlled.setattr(runtime, "local_only_mode_enabled", lambda: False)
            controlled.setattr(runtime, "production_environment_declared", lambda: False)
            controlled.setattr(runtime, "get_runtime_settings", lambda:
                               runtime.RuntimeSettings(environment=runtime.Environment.LOCAL))
            controlled.setattr(settings, "get_expression_settings", lambda: SimpleNamespace(
                policies=SimpleNamespace(allow_external_engines=True,
                                         require_admin_for_external=True,
                                         allow_personal_external_engines=True),
            ))
            provider_config = SimpleNamespace(enabled=True, chat_enabled=True, chat_model_visibility={})
            controlled.setattr(llm_provider_config, "get_provider_config_manager",
                               lambda: SimpleNamespace(get_provider=lambda _id: provider_config))
            controlled.setattr(provider_registry_service, "get_provider_registry_service",
                               lambda: SimpleNamespace(
                                   get_personal_model_provider_endpoint=lambda provider: SimpleNamespace(
                                       provider_id=provider, enabled=True, fallback_eligible=False)))
            controlled.setattr(credential_vault_service, "get_credential_vault_service", lambda: vault)
            controlled.setattr(ChatExecutionContext, "revalidate_runtime_attachment_session", AsyncMock())

            async def issue(locator):
                ctx = owner_context(tenant_a)
                ctx.authenticated_user.roles = ["user"]
                ctx.correlation_id = "vault-proof-" + uuid.uuid4().hex
                ctx.request_id = ctx.correlation_id
                issuer = RuntimePolicyEnforcer()
                decision = await issuer.evaluate_personal_model_chat(
                    context=ctx, request=PolicyEvaluationRequest(
                        user_id=ctx.user_id, tenant_id=ctx.tenant_id,
                        session_id=ctx.session_id, correlation_id=ctx.correlation_id,
                        action="general_assist", max_model_calls=1, requested_duration_ms=30000,
                    ), provider_id="openai", model_id=consented_model,
                    expected_credential_id=locator,
                )
                plan = decision.to_authorized_plan()
                meter = ExecutionBudgetMeter(plan.budget)
                ctx.bind_runtime_model_authority(plan, meter)
                assert plan.provider_constraints["personal_model_credential"]["credential_id"] == str(locator)
                return dict(context=ctx, plan=plan, meter=meter, max_tokens=16,
                            credential_id=locator, provider_id="openai", model_id=consented_model)

            # An original, valid grant must not survive an owner opt-out.
            before_opt_out = await issue(low_key)
            await consent(low_key, False)
            assert await exact(low_key) is None
            assert await catalog() == ([(high_key, "openai", consented_model)], None)
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**before_opt_out)
            with pytest.raises(PermissionError, match="personal_model_chat_admission_denied"):
                await issue(low_key)
            assert await resolution_count() == 0

            # Restoring identical consent never resurrects an earlier grant.
            await consent(low_key, True)
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**before_opt_out)
            assert await resolution_count() == 0

            # Rotation removes consent before the old issued plan can use the replacement key.
            before_rotation = await issue(low_key)
            assert await vault.rotate_owned_credential(
                low_key, [CredentialSecretCreate(secret_type="api_key",
                                                  encrypted_value="non-production-rotated-catalog-key")],
                tenant_a, owner,
            ) is not None
            assert await exact(low_key) is None
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**before_rotation)
            assert await resolution_count() == 0

            # Even re-consenting the same locator/model after rotation must deny
            # the old unused grant; the replacement remains eligible for NEW issuance.
            await consent(low_key, True)
            assert await exact(low_key) == low_key
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**before_rotation)
            assert await resolution_count() == 0

            # A different still-consented key cannot replace a revoked locator.
            before_revoke = await issue(low_key)
            assert await vault.revoke_owned_credential(low_key, tenant_a, owner, reason="catalog_proof") is True
            assert await exact(low_key) is None
            assert await catalog() == ([(high_key, "openai", consented_model)], None)
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**before_revoke)
            assert await resolution_count() == 0

            # Positive control: the remaining explicitly authorized synthetic
            # key is returned only after a durable audit; the same meter cannot replay.
            valid = await issue(high_key)
            assert await vault.resolve_authorized_personal_model_key(**valid) == synthetic_key
            assert await resolution_count() == 1
            with pytest.raises(PermissionError, match="Personal model credential execution denied"):
                await vault.resolve_authorized_personal_model_key(**valid)
            assert await resolution_count() == 1
            receipt = await raw.fetchval(
                "SELECT audit_metadata FROM public.credential_audit_events "
                "WHERE tenant_id=$1 AND action='personal_model_credential_resolved'",
                tenant_a,
            )
            if isinstance(receipt, str):
                receipt = json.loads(receipt)
            assert receipt == {
                "provider_id": "openai", "model_id": consented_model,
                "execution_id": valid["plan"].execution_id,
                "policy_decision_id": valid["plan"].policy_decision_id,
            }
            assert synthetic_key not in str(receipt)

        # KTELEGRAM-V2-02C: verify the actual channel snapshot boundary
        # with the same restricted role and canonical migrated Vault schema.
        channel_provider, channel_credential = uuid.uuid4(), uuid.uuid4()
        await raw.execute(
            "INSERT INTO public.identity_providers "
            "(id, tenant_id, provider_id, display_name, provider_type, config, enabled) "
            "VALUES ($1, $2, 'telegram-bot', 'Test Telegram', 'api_key', '{}'::json, true)",
            channel_provider, tenant_a,
        )
        await raw.execute(
            "INSERT INTO public.credentials "
            "(id, tenant_id, name, provider_id, status, credential_type, created_by) "
            "VALUES ($1, $2, 'Test channel', $3, 'active', 'channel', $4)",
            channel_credential, tenant_a, channel_provider, owner,
        )
        initial_bundle = {
            "bot_token": "test-only-bot-token",
            "webhook_secret": "test-only-signing-secret",
        }
        for kind, value in initial_bundle.items():
            await raw.execute(
                "INSERT INTO public.credential_secrets "
                "(id, tenant_id, credential_id, secret_type, encrypted_value) "
                "VALUES ($1, $2, $3, $4, $5)",
                uuid.uuid4(), tenant_a, channel_credential, kind,
                encrypt_data(value).decode("ascii"),
            )
        snapshot_args = {
            "tenant_id": tenant_a,
            "actor_user_id": owner,
            "installation_id": "telegram-bot",
            "credential_handle": f"vault://{channel_credential}",
            "required_secret_types": frozenset(initial_bundle),
        }
        original_snapshot = await vault.resolve_channel_credential_snapshot(**snapshot_args)
        assert dict(original_snapshot.secrets) == initial_bundle

        # Pause the actual read at its audit boundary. NOWAIT probes on
        # another physical PostgreSQL connection prove both parent locks are
        # held, without relying on timing or sleep-based assertions.
        audit_entered, audit_release = asyncio.Event(), asyncio.Event()
        original_audit = vault._audit

        async def paused_audit(*args, **kwargs):
            audit_entered.set()
            await audit_release.wait()
            await original_audit(*args, **kwargs)

        vault._audit = paused_audit
        pending = asyncio.create_task(
            vault.resolve_channel_credential_snapshot(**snapshot_args)
        )
        try:
            await asyncio.wait_for(audit_entered.wait(), timeout=10)
            assert not pending.done()
            for table, identity in (
                ("credentials", channel_credential),
                ("identity_providers", channel_provider),
            ):
                with pytest.raises(asyncpg.LockNotAvailableError):
                    await raw.fetchval(
                        f"SELECT id FROM public.{table} WHERE id=$1 FOR UPDATE NOWAIT",
                        identity,
                    )
        finally:
            audit_release.set()
            try:
                locked_snapshot = await asyncio.wait_for(pending, timeout=10)
            finally:
                vault._audit = original_audit
        assert locked_snapshot.version == original_snapshot.version
        assert dict(locked_snapshot.secrets) == initial_bundle

        # Rotation through the real canonical Vault mutator must change
        # the observed generation even when the bot token is unchanged.
        rotated_bundle = {
            **initial_bundle,
            "webhook_secret": "test-only-rotated-signing-secret",
        }
        result = await vault.rotate_credential(
            channel_credential,
            [
                CredentialSecretCreate(secret_type=kind, encrypted_value=value)
                for kind, value in rotated_bundle.items()
            ],
            tenant_a, owner,
        )
        assert result is not None
        rotated_snapshot = await vault.resolve_channel_credential_snapshot(**snapshot_args)
        assert rotated_snapshot.version != original_snapshot.version
        assert dict(rotated_snapshot.secrets) == rotated_bundle
        assert (
            await vault.resolve_channel_credential_snapshot(**snapshot_args)
        ).version == rotated_snapshot.version

        with pytest.raises(PermissionError):
            await vault.resolve_channel_credential_snapshot(
                **{**snapshot_args, "tenant_id": tenant_b}
            )
        await raw.execute(
            "UPDATE public.identity_providers SET enabled=false WHERE id=$1",
            channel_provider,
        )
        with pytest.raises(PermissionError):
            await vault.resolve_channel_credential_snapshot(**snapshot_args)
        await raw.execute(
            "UPDATE public.identity_providers SET enabled=true WHERE id=$1",
            channel_provider,
        )

        await raw.execute(
            f'REVOKE INSERT ON public.credential_audit_events FROM "{role}"'
        )
        try:
            with pytest.raises(Exception, match="permission denied"):
                await vault.resolve_channel_credential_snapshot(**snapshot_args)
        finally:
            await raw.execute(
                f'GRANT INSERT ON public.credential_audit_events TO "{role}"'
            )
        assert dict(
            (await vault.resolve_channel_credential_snapshot(**snapshot_args)).secrets
        ) == rotated_bundle

    finally:
        if engine is not None:
            await engine.dispose()
        try:
            await raw.execute(f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{role}"')
            await raw.execute(f'REVOKE USAGE ON SCHEMA public FROM "{role}"')
            await raw.execute(f'DROP ROLE IF EXISTS "{role}"')
        finally:
            await raw.close()
