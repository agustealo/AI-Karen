import pytest

from ai_karen_engine.config import llm_provider_config as provider_config_module
from ai_karen_engine.config.llm_provider_config import (
    AuthenticationType,
    LLMProviderConfigManager,
    PROVIDER_CLASS_MODULES,
)
from ai_karen_engine.config.provider_execution_resolver import (
    get_openai_compatible_provider_ids,
    resolve_provider_execution,
)
from ai_karen_engine.integrations.providers import bedrock_provider
from ai_karen_engine.integrations.providers.bedrock_provider import (
    BedrockProvider,
    parse_bedrock_credential_value,
    resolve_bedrock_credentials,
)


@pytest.fixture(autouse=True)
def isolated_aws_environment(monkeypatch):
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "AWS_BEDROCK_REGION",
        "AWS_PROFILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_BEDROCK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_amazon_nova_resolves_to_first_class_bedrock_adapter(tmp_path, monkeypatch):
    manager = LLMProviderConfigManager(config_dir=tmp_path)
    monkeypatch.setattr(provider_config_module, "_provider_config_manager", manager)

    spec = resolve_provider_execution("amazon-nova")
    assert spec is not None
    assert spec.adapter_class == "BedrockProvider"
    assert spec.execution_family == "first_class_adapter"
    assert spec.runtime_engine == "bedrock"
    assert spec.requires_api_key is True
    assert spec.api_key_env_var == "AWS_BEDROCK_API_KEY"
    assert spec.supports_model_discovery is True
    assert spec.supports_streaming is True
    assert "amazon-nova" not in get_openai_compatible_provider_ids()
    assert PROVIDER_CLASS_MODULES["BedrockProvider"].endswith("bedrock_provider")


def test_amazon_nova_catalog_defaults(tmp_path, monkeypatch):
    manager = LLMProviderConfigManager(config_dir=tmp_path)
    monkeypatch.setattr(provider_config_module, "_provider_config_manager", manager)
    provider = manager.get_provider("amazon-nova")

    assert provider is not None
    assert provider.display_name == "Amazon Nova"
    assert provider.enabled is True
    assert provider.authentication.type == AuthenticationType.CUSTOM
    assert provider.authentication.api_key_env_var == "AWS_BEDROCK_API_KEY"
    assert provider.endpoint.base_url == "https://bedrock-runtime.us-east-1.amazonaws.com"
    assert provider.endpoint.chat_endpoint == "/model/{model}/converse"
    assert provider.endpoint.models_endpoint == "/foundation-models"
    assert provider.default_model == "amazon.nova-lite-v1:0"
    assert {model.id for model in provider.models} == {
        "amazon.nova-2-lite-v1:0",
        "amazon.nova-pro-v1:0",
        "amazon.nova-lite-v1:0",
        "amazon.nova-micro-v1:0",
    }
    assert "amazon-nova" in provider_config_module.MODEL_SETTINGS_PROVIDER_ORDER


def test_parse_bedrock_credential_value_accepts_json_blob():
    bundle = parse_bedrock_credential_value(
        '{"access_key_id": "AKIAEXAMPLE", "secret_access_key": "shhh", '
        '"session_token": "tok", "region": "eu-west-1"}'
    )

    assert bundle is not None
    assert bundle.access_key_id == "AKIAEXAMPLE"
    assert bundle.secret_access_key == "shhh"
    assert bundle.session_token == "tok"
    assert bundle.region == "eu-west-1"
    assert bundle.source == "stored_json"
    assert bundle.is_explicit() is True
    assert bundle.resolved_region() == "eu-west-1"


def test_parse_bedrock_credential_value_accepts_camel_case_and_plain_secret():
    camel = parse_bedrock_credential_value(
        '{"accessKeyId": "AKIAEXAMPLE", "secretAccessKey": "shhh"}'
    )
    assert camel is not None
    assert camel.access_key_id == "AKIAEXAMPLE"
    assert camel.secret_access_key == "shhh"

    plain = parse_bedrock_credential_value("plain-secret-key")
    assert plain is not None
    assert plain.secret_access_key == "plain-secret-key"
    assert plain.access_key_id is None
    assert plain.is_explicit() is False

    assert parse_bedrock_credential_value("") is None
    assert parse_bedrock_credential_value(None) is None
    assert parse_bedrock_credential_value("{not json") is None


def test_resolve_bedrock_credentials_merges_stored_secret_and_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")

    merged = resolve_bedrock_credentials("plain-secret-key")
    assert merged.access_key_id == "AKIAEXAMPLE"
    assert merged.secret_access_key == "plain-secret-key"
    assert merged.source == "stored_secret+env"
    assert merged.is_explicit() is True


def test_resolve_bedrock_credentials_prefers_stored_json_over_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAENV")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "env-secret")

    stored_json = resolve_bedrock_credentials(
        '{"access_key_id": "AKIASTORED", "secret_access_key": "stored-secret", "session_token": "tok"}'
    )
    assert stored_json.access_key_id == "AKIASTORED"
    assert stored_json.secret_access_key == "stored-secret"
    assert stored_json.session_token == "tok"
    assert stored_json.source == "stored_json"

    env_only = resolve_bedrock_credentials(None)
    assert env_only.access_key_id == "AKIAENV"
    assert env_only.secret_access_key == "env-secret"
    assert env_only.source == "env"


def test_resolve_bedrock_credentials_region_precedence(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")

    assert resolve_bedrock_credentials(None).resolved_region() == "us-west-2"

    with_region = resolve_bedrock_credentials(
        '{"access_key_id": "A", "secret_access_key": "B", "region": "ap-south-1"}'
    )
    assert with_region.resolved_region() == "ap-south-1"


def test_bedrock_provider_reports_unconfigured_without_credentials(monkeypatch):
    monkeypatch.setattr(bedrock_provider, "read_stored_bedrock_secret", lambda: None)
    monkeypatch.setattr(bedrock_provider, "default_chain_candidate_present", lambda: False)

    provider = BedrockProvider(api_key=None)

    assert provider.configured is False
    assert provider.credentials.is_explicit() is False
    assert provider.initialization_error
    assert "AWS credentials" in provider.initialization_error or "boto3" in provider.initialization_error


def test_bedrock_provider_uses_stored_secret_with_env_access_key(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setattr(bedrock_provider, "read_stored_bedrock_secret", lambda: "stored-secret")

    provider = BedrockProvider(api_key=None)

    assert provider.configured is True
    assert provider.credentials.access_key_id == "AKIAEXAMPLE"
    assert provider.credentials.secret_access_key == "stored-secret"
    assert provider.credentials.source == "stored_secret+env"


def test_verify_bedrock_credentials_reports_missing(monkeypatch):
    monkeypatch.setattr(bedrock_provider, "default_chain_candidate_present", lambda: False)

    result = bedrock_provider.verify_bedrock_credentials(None)

    assert result["valid"] is False
    assert result["status"] == "missing_credentials"
    assert result["models_discovered"] == 0


def test_config_manager_accepts_standard_aws_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "env-secret")

    manager = LLMProviderConfigManager(config_dir=tmp_path)
    monkeypatch.setattr(provider_config_module, "_provider_config_manager", manager)

    assert manager.get_api_key("amazon-nova") == "env-secret"
    assert manager.has_api_key("amazon-nova") is True
    assert manager.is_provider_configured("amazon-nova") is True

    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)

    assert manager.get_api_key("amazon-nova") is None
    assert manager.is_provider_configured("amazon-nova") is False


def test_bedrock_provider_builds_converse_request():
    request = BedrockProvider._build_converse_request(
        "hello",
        "amazon.nova-lite-v1:0",
        "be helpful",
        {"maxTokens": 128, "temperature": 0.5},
    )

    assert request["modelId"] == "amazon.nova-lite-v1:0"
    assert request["messages"] == [{"role": "user", "content": [{"text": "hello"}]}]
    assert request["system"] == [{"text": "be helpful"}]
    assert request["inferenceConfig"] == {"maxTokens": 128, "temperature": 0.5}


def test_bedrock_provider_extracts_text():
    response = {
        "output": {
            "message": {
                "role": "assistant",
                "content": [{"text": "partial "}, {"text": "answer"}],
            }
        },
        "stopReason": "end_turn",
    }
    assert BedrockProvider._extract_text(response) == "partial answer"
    assert BedrockProvider._extract_text({"output": {"message": {"content": []}}, "stopReason": "end_turn"}) == ""
