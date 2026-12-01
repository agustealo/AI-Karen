"""Supabase platform picks current env keys without exposing privileged credentials."""
from ai_karen_engine.integrations.supabase_client import SupabasePlatformClient


def test_current_supabase_env_takes_precedence(monkeypatch):
    monkeypatch.setenv("SUPABASE_PROJECT_URL", "https://current.supabase.co")
    monkeypatch.setenv("SUPABASE_URL", "https://legacy.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "old_anon_test")
    client = SupabasePlatformClient()
    client.initialize()
    assert client.url == "https://current.supabase.co"
    assert client.key == "sb_secret_test"
    assert "sb_secret_test" not in str(client.health_metadata())


def test_legacy_configuration_is_still_accepted_during_migration(monkeypatch):
    for name in ("SUPABASE_PROJECT_URL", "SUPABASE_SECRET_KEY", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://legacy.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "old_anon_test")
    client = SupabasePlatformClient()
    client.initialize()
    assert client.url == "https://legacy.supabase.co"
    assert client.key == "old_anon_test"


def test_supabase_health_reports_credential_source_without_key_material(monkeypatch):
    monkeypatch.setenv("SUPABASE_PROJECT_URL", "https://current.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_sensitive_test")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_public_test")
    client = SupabasePlatformClient()
    client.initialize()
    health = client.health_metadata()
    assert health["credential_source"] == "SUPABASE_SECRET_KEY"
    assert "sb_secret_sensitive_test" not in str(health)
    assert "sb_publishable_public_test" not in str(health)
    client.reset()
    assert client.health_metadata()["credential_source"] is None


def test_supabase_legacy_warning_tracks_effective_selection_only(monkeypatch, caplog):
    monkeypatch.setenv("SUPABASE_PROJECT_URL", "https://current.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_modern")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "old_anon_secret_value")
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    client = SupabasePlatformClient()
    with caplog.at_level("WARNING"):
        client.initialize()
    assert client.health_metadata()["credential_source"] == "SUPABASE_PUBLISHABLE_KEY"
    assert "legacy key source" not in caplog.text
    assert "old_anon_secret_value" not in caplog.text

    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY")
    with caplog.at_level("WARNING"):
        client.initialize()
    assert client.health_metadata()["credential_source"] == "SUPABASE_ANON_KEY"
    assert "legacy key source: SUPABASE_ANON_KEY" in caplog.text
    assert "old_anon_secret_value" not in caplog.text

def test_private_storage_tls_policy_rejects_incomplete_and_foreign_origin(monkeypatch):
    import certifi
    import pytest
    from ai_karen_engine.config.artifact_storage import StorageTLSPolicy

    origin = "https://storage.example.test:8443"
    monkeypatch.setenv("KAREN_SUPABASE_STORAGE_TLS_ORIGIN", origin)
    monkeypatch.delenv("KAREN_SUPABASE_STORAGE_TLS_CA_FILE", raising=False)
    with pytest.raises(ValueError, match="origin and CA"):
        StorageTLSPolicy.from_environment(origin)
    monkeypatch.setenv("KAREN_SUPABASE_STORAGE_TLS_CA_FILE", certifi.where())
    with pytest.raises(ValueError, match="does not match"):
        StorageTLSPolicy.from_environment("https://other.example.test:8443")
    policy = StorageTLSPolicy.from_environment(origin)
    assert policy is not None
    for foreign in ("http://storage.example.test:8443", "https://storage.example.test:8444",
                    "https://other.example.test:8443", "https://user@storage.example.test:8443"):
        with pytest.raises(ValueError):
            policy.require_destination(foreign)
    policy.require_destination(origin + "/storage/v1/object/sign/artifacts/content")
    with pytest.raises(ValueError):
        policy.require_destination("https://storage.example.test:0")
    context = policy.verify_for_origin(origin)
    context.check_hostname = False
    with pytest.raises(ValueError, match="certificate checks"):
        policy.verify_for_origin(origin)
    with pytest.raises(ValueError, match="certificate checks"):
        policy.require_destination(origin)


import pytest


@pytest.mark.parametrize("private_ca", [False, True])
def test_storage_tls_real_sdk_uses_origin_bound_http_client(monkeypatch, private_ca):
    import ssl
    import certifi
    import httpx
    import pytest
    import supabase  # Load the pinned SDK before instrumenting its HTTP transport.
    from ai_karen_engine.integrations import supabase_client as module

    assert callable(supabase.create_client)
    origin = "https://storage.example.test:8443"
    if private_ca:
        monkeypatch.setenv("KAREN_SUPABASE_STORAGE_TLS_ORIGIN", origin)
        monkeypatch.setenv("KAREN_SUPABASE_STORAGE_TLS_CA_FILE", certifi.where())
    else:
        monkeypatch.delenv("KAREN_SUPABASE_STORAGE_TLS_ORIGIN", raising=False)
        monkeypatch.delenv("KAREN_SUPABASE_STORAGE_TLS_CA_FILE", raising=False)
    requests = []
    created = []
    real_client = httpx.Client

    def respond(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(307, headers={"Location": "https://foreign.example.test/bucket"}, json={"message": "redirect denied", "error": "redirect", "statusCode": "307"})
        return httpx.Response(200, json={"signedURL": "/object/sign/artifacts/content?token=fixture"})

    def instrument(*args, **kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
        assert kwargs["verify"].check_hostname
        client = real_client(*args, transport=httpx.MockTransport(respond), **kwargs)
        created.append((client, kwargs["verify"]))
        return client

    monkeypatch.setattr(module.httpx, "Client", instrument)
    platform = module.SupabasePlatformClient()
    try:
        platform.initialize(origin, "fixture-key")
        assert platform.storage is not None
        assert platform.storage_tls_policy is not None
        assert platform.storage_tls_policy.verify_for_origin(origin) is created[0][1]
        signed = platform.storage.from_("artifacts").create_signed_url("content", 60)
        assert signed["signedURL"] == origin + "/storage/v1/object/sign/artifacts/content?token=fixture"
        assert len(requests) == 1
        assert requests[0].headers["apikey"] == "fixture-key"
        assert requests[0].method == "POST"
        with pytest.raises(ValueError, match="destination"):
            created[0][0].get("https://foreign.example.test")
        assert len(requests) == 1
        # A genuine SDK bucket metadata request must never follow a redirect.
        from storage3.exceptions import StorageApiError
        with pytest.raises(StorageApiError):
            platform.storage.get_bucket("artifacts")
        assert len(requests) == 2
        assert requests[-1].url.host == "storage.example.test"
        assert requests[-1].url.path == "/storage/v1/bucket/artifacts"
    finally:
        platform.reset()
    assert created[0][0].is_closed


def test_canonical_database_factory_preserves_storage_platform_and_tls_policy(monkeypatch):
    """The API factory must use the same platform contract as the runtime factory."""
    import ssl
    from types import SimpleNamespace

    import pytest

    from ai_karen_engine.config.artifact_storage import StorageTLSPolicy
    from ai_karen_engine.database.factory import DatabaseServiceFactory
    from ai_karen_engine.integrations import supabase_client
    from ai_karen_engine.services.database.repositories.supabase_artifact_store import (
        SupabaseArtifactStore,
    )

    origin = "https://storage.example.test:8443"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    policy = StorageTLSPolicy(origin, context)
    bucket = object()
    requested_buckets = []

    def from_(name):
        requested_buckets.append(name)
        return bucket

    platform = SimpleNamespace(
        storage=SimpleNamespace(from_=from_), url=origin, storage_tls_policy=policy,
    )
    monkeypatch.setattr(supabase_client, "get_supabase_platform", lambda: platform)

    factory = DatabaseServiceFactory()
    factory._services["database_client"] = SimpleNamespace(get_async_session=lambda: None)
    assert factory.create_canonical_repositories() is not None
    store = factory.get_service("artifact_store")
    assert isinstance(store, SupabaseArtifactStore)
    assert store._storage is platform
    assert store._storage.url == origin
    assert store._storage.storage_tls_policy.verify_for_origin(origin) is context
    assert store._bucket() is bucket
    assert requested_buckets == ["artifacts"]

    # An unavailable SDK must not produce a fallback bucket or drop the policy.
    platform.storage = None
    assert factory.create_canonical_repositories() is not None
    unavailable = factory.get_service("artifact_store")
    assert isinstance(unavailable, SupabaseArtifactStore)
    assert unavailable._storage is platform
    with pytest.raises(RuntimeError, match="Storage capability is unavailable"):
        unavailable._bucket()
    assert requested_buckets == ["artifacts"]


def test_owner_text_upload_resolves_cold_canonical_factory_and_reuses_runtime(monkeypatch):
    from types import SimpleNamespace

    from ai_karen_engine.database import factory as module
    from ai_karen_engine.integrations import supabase_client

    factory = module.DatabaseServiceFactory()
    factory._services["database_client"] = SimpleNamespace(get_async_session=lambda: None)
    platform = SimpleNamespace(storage=None, url=None, storage_tls_policy=None)
    monkeypatch.setattr(supabase_client, "get_supabase_platform", lambda: platform)
    monkeypatch.setattr(module, "get_database_service_factory", lambda: factory)

    runtime = module.get_owner_text_upload_service()
    assert runtime is not None
    assert runtime._artifacts is factory.get_service("artifact_store")
    assert runtime._sessions is factory.get_service("upload_session_repository")
    assert module.get_owner_text_upload_service() is runtime

    # Missing Storage remains a dependency failure, not an initialized bucket.
    import pytest
    with pytest.raises(RuntimeError, match="Storage capability is unavailable"):
        runtime._artifacts._bucket()


def test_failed_canonical_rebuild_invalidates_upload_runtime(monkeypatch):
    from types import SimpleNamespace
    from ai_karen_engine.database import factory as module
    from ai_karen_engine.integrations import supabase_client

    factory = module.DatabaseServiceFactory()
    factory._services["database_client"] = SimpleNamespace(get_async_session=lambda: None)
    monkeypatch.setattr(module, "get_database_service_factory", lambda: factory)
    monkeypatch.setattr(supabase_client, "get_supabase_platform", lambda: SimpleNamespace(storage=None))
    assert module.get_owner_text_upload_service() is not None

    def unavailable():
        raise RuntimeError("platform unavailable")
    monkeypatch.setattr(supabase_client, "get_supabase_platform", unavailable)
    assert factory.create_canonical_repositories() is None
    assert factory.get_service("owner_text_upload") is None
    assert module.get_owner_text_upload_service() is None
    assert factory.initialize_database() is False
