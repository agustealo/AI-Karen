"""
Amazon Bedrock / Amazon Nova LLM provider adapter for Karen.

Responsibilities:
- Resolve AWS IAM credentials (stored secret, environment, or default chain).
- Generate text through the Bedrock Converse API.
- Stream text through ConverseStream.
- Discover live Amazon Nova models via the Bedrock control plane.
- Report honest provider health and metadata.

Non-responsibilities:
- Global fallback routing.
- UI model selection.
- Fabricated degraded responses.
- Runtime provider orchestration.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

from ai_karen_engine.integrations.llm_utils import (
    EmbeddingFailed,
    GenerationFailed,
    LLMProviderBase,
    record_llm_metric,
)

logger = logging.getLogger("kari.bedrock_provider")

DEFAULT_BEDROCK_REGION = "us-east-1"
DEFAULT_NOVA_MODEL = "amazon.nova-lite-v1:0"
BEDROCK_SECRET_NAME = "AWS_BEDROCK_API_KEY"

STATIC_NOVA_MODELS = [
    "amazon.nova-2-lite-v1:0",
    "amazon.nova-pro-v1:0",
    "amazon.nova-lite-v1:0",
    "amazon.nova-micro-v1:0",
]

_AUTH_ERROR_CODES = {
    "AccessDeniedException",
    "AuthFailure",
    "ExpiredTokenException",
    "InvalidClientTokenException",
    "InvalidSignatureException",
    "MissingAuthenticationToken",
    "SignatureDoesNotMatch",
    "UnrecognizedClientException",
    "InvalidAccessKeyId",
}
_RATE_LIMIT_ERROR_CODES = {
    "ThrottlingException",
    "Throttling",
    "TooManyRequestsException",
    "RequestLimitExceeded",
}
_MODEL_ERROR_CODES = {
    "ResourceNotFoundException",
    "ModelNotReadyException",
    "ModelNotAvailableException",
    "AccessDeniedExceptionWithModel",
}
_TRANSIENT_ERROR_CODES = {
    "InternalServerException",
    "ServiceUnavailableException",
    "ModelStreamErrorException",
    "InternalFailure",
    "ServiceQuotaExceededException",
}
_CREDENTIAL_FIELD_ALIASES = {
    "access_key_id": {"access_key_id", "accesskeyid", "aws_access_key_id"},
    "secret_access_key": {
        "secret_access_key",
        "secretaccesskey",
        "secretkey",
        "secret_accesskey",
        "aws_secret_access_key",
    },
    "session_token": {"session_token", "sessiontoken", "aws_session_token"},
    "region": {"region", "aws_region", "bedrock_region"},
}


@dataclass(frozen=True)
class BedrockCredentialBundle:
    """Resolved AWS credential material plus its provenance."""

    access_key_id: Optional[str] = None
    secret_access_key: Optional[str] = None
    session_token: Optional[str] = None
    region: Optional[str] = None
    source: str = "none"

    def is_explicit(self) -> bool:
        return bool(self.access_key_id and self.secret_access_key)

    def resolved_region(self) -> str:
        candidates = (
            self.region,
            os.getenv("AWS_BEDROCK_REGION"),
            os.getenv("AWS_REGION"),
            os.getenv("AWS_DEFAULT_REGION"),
        )
        for candidate in candidates:
            if candidate and str(candidate).strip():
                return str(candidate).strip()
        return DEFAULT_BEDROCK_REGION

    def redacted(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "has_access_key_id": bool(self.access_key_id),
            "has_secret_access_key": bool(self.secret_access_key),
            "has_session_token": bool(self.session_token),
            "region": self.resolved_region(),
        }


def parse_bedrock_credential_value(value: Optional[str]) -> Optional[BedrockCredentialBundle]:
    """Parse a stored credential string as JSON fields or a plain secret key."""
    if not value or not str(value).strip():
        return None

    text = str(value).strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            logger.warning("Stored Bedrock credential is not valid JSON; treating as opaque.")
            return None
        if not isinstance(payload, dict):
            return None

        lowered = {str(key).strip().lower(): str(item).strip() for key, item in payload.items() if str(item).strip()}
        resolved: Dict[str, str] = {}
        for field_name, aliases in _CREDENTIAL_FIELD_ALIASES.items():
            for alias in aliases:
                if lowered.get(alias):
                    resolved[field_name] = lowered[alias]
                    break

        if not resolved:
            return None
        source = "stored_json" if {"access_key_id", "secret_access_key"}.issubset(resolved) else "stored_json_partial"
        return BedrockCredentialBundle(
            access_key_id=resolved.get("access_key_id"),
            secret_access_key=resolved.get("secret_access_key"),
            session_token=resolved.get("session_token"),
            region=resolved.get("region"),
            source=source,
        )

    return BedrockCredentialBundle(
        secret_access_key=text,
        source="stored_secret",
    )


def default_chain_candidate_present() -> bool:
    """Return True when a boto3 default credential chain may resolve."""
    if os.getenv("AWS_PROFILE"):
        return True
    if os.getenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI") or os.getenv("AWS_CONTAINER_CREDENTIALS_FULL_URI"):
        return True
    aws_dir = Path.home() / ".aws"
    return (aws_dir / "credentials").exists() or (aws_dir / "config").exists()


def read_stored_bedrock_secret() -> Optional[str]:
    """Read the stored Bedrock credential secret, falling back to its env var."""
    try:
        from ai_karen_engine.core.security.secrets.secrets import get_secret_manager

        stored = get_secret_manager().get_secret(BEDROCK_SECRET_NAME)
        if stored:
            return stored
    except Exception:
        logger.debug("Secret manager lookup failed for %s", BEDROCK_SECRET_NAME, exc_info=True)

    env_value = os.getenv(BEDROCK_SECRET_NAME)
    return env_value.strip() if env_value and env_value.strip() else None


def resolve_bedrock_credentials(stored_value: Optional[str] = None) -> BedrockCredentialBundle:
    """Merge stored secret, standard AWS env vars, and default-chain fallbacks."""
    bundle = parse_bedrock_credential_value(stored_value) or BedrockCredentialBundle()

    env_access = (os.getenv("AWS_ACCESS_KEY_ID") or "").strip()
    env_secret = (os.getenv("AWS_SECRET_ACCESS_KEY") or "").strip()
    env_token = (os.getenv("AWS_SESSION_TOKEN") or "").strip()

    access_key = bundle.access_key_id or env_access
    secret_key = bundle.secret_access_key or env_secret
    session_token = bundle.session_token or env_token

    if bundle.access_key_id and bundle.secret_access_key:
        source = bundle.source
    elif bundle.secret_access_key and env_access:
        source = "stored_secret+env"
    elif env_access and env_secret:
        source = "env"
    elif bundle.access_key_id or bundle.secret_access_key:
        source = "stored_json_partial"
    else:
        source = "default_chain"

    return BedrockCredentialBundle(
        access_key_id=access_key or None,
        secret_access_key=secret_key or None,
        session_token=session_token or None,
        region=bundle.region,
        source=source,
    )


def _classify_bedrock_client_error(error: Exception) -> tuple[str, str]:
    """Map a Bedrock failure to (error_type, user_message) without leaking secrets."""
    code = getattr(error, "response", {}).get("Error", {}).get("Code", "") if hasattr(error, "response") else ""
    message = str(getattr(error, "response", {}).get("Error", {}).get("Message", "") or error)
    lowered = f"{code} {message}".lower()

    if code in _AUTH_ERROR_CODES or any(
        token in lowered
        for token in ("security token", "invalid signature", "credentials", "unauthorized", "not authorized")
    ):
        if "listfoundationmodels" in lowered:
            return (
                "insufficient_permissions",
                "Credentials authenticated but the IAM identity lacks bedrock:ListFoundationModels permission.",
            )
        return (
            "authentication_error",
            "AWS rejected the credentials. Verify the access key, secret key, session token, and region.",
        )

    if code in _RATE_LIMIT_ERROR_CODES or "throttl" in lowered or "rate limit" in lowered:
        return ("rate_limit_error", "Bedrock quota or rate limit reached.")

    if code in _MODEL_ERROR_CODES or ("model" in lowered and ("not found" in lowered or "not ready" in lowered or "unavailable" in lowered)):
        return ("model_error", "Requested model is not available in this account or region.")

    if code == "ValidationException" or "validation" in lowered:
        return ("invalid_request_error", "Bedrock rejected the request as invalid.")

    if "guardrail" in lowered or "refus" in lowered or "content filter" in lowered:
        return ("safety_filter_error", "Content blocked by Bedrock guardrails or model safety.")

    if code in _TRANSIENT_ERROR_CODES or any(
        token in lowered
        for token in ("timeout", "connection", "unavailable", "internal", "endpoint")
    ):
        return ("connectivity_error", "Temporary Bedrock connectivity or service error.")

    return ("unknown_error", str(error) or error.__class__.__name__)


class BedrockProvider(LLMProviderBase):
    """
    Amazon Bedrock provider adapter for the Amazon Nova family.

    This class is intentionally limited to provider-level behavior. Runtime routing,
    global fallback order, degraded-mode response policy, and UI provider/model
    truth must remain owned by Karen's central runtime/provider registry.
    """

    def __init__(
        self,
        model: str = DEFAULT_NOVA_MODEL,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        region: Optional[str] = None,
        timeout: int = 60,
        max_retries: int = 3,
        api_key_header: Optional[str] = None,
        api_key_prefix: Optional[str] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        **_ignored: Any,
    ) -> None:
        self.model = (model or DEFAULT_NOVA_MODEL).strip() or DEFAULT_NOVA_MODEL
        self.timeout = max(1, int(timeout or 60))
        self.max_retries = max(1, int(max_retries or 1))
        self._endpoint_url = self._normalize_endpoint_url(base_url)

        stored_value = api_key if api_key and str(api_key).strip() else read_stored_bedrock_secret()
        self.credentials = resolve_bedrock_credentials(stored_value)
        if region and str(region).strip():
            self.credentials = BedrockCredentialBundle(
                access_key_id=self.credentials.access_key_id,
                secret_access_key=self.credentials.secret_access_key,
                session_token=self.credentials.session_token,
                region=str(region).strip(),
                source=self.credentials.source,
            )

        self.initialization_error: Optional[str] = None
        self._session: Optional[Any] = None
        self._runtime_client: Optional[Any] = None
        self._control_client: Optional[Any] = None

        self._model_cache: List[str] = []
        self._model_cache_ts: float = 0.0
        self._model_cache_source: str = "unavailable"
        self._model_cache_error: Optional[str] = None
        self._model_cache_ttl_seconds = self._env_int(
            "KARI_BEDROCK_MODEL_CACHE_TTL_SECONDS", 300, minimum=0, maximum=86_400
        )

        try:
            importlib.import_module("boto3")
        except ImportError:
            self.initialization_error = (
                "boto3 is not installed. Install the boto3 dependency to use Amazon Bedrock."
            )
            logger.warning(self.initialization_error)

        if self.initialization_error is None:
            if not self.credentials.is_explicit() and not default_chain_candidate_present():
                self.initialization_error = (
                    "No AWS credentials configured. Store an AWS secret key in Amazon Nova settings "
                    f"or set {BEDROCK_SECRET_NAME}, or AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY."
                )
                logger.info("Bedrock provider unavailable: %s", self.initialization_error)

    @staticmethod
    def _normalize_endpoint_url(base_url: Optional[str]) -> Optional[str]:
        normalized = str(base_url or "").strip().rstrip("/")
        if not normalized:
            return None
        if not normalized.startswith(("http://", "https://")):
            return None
        return normalized

    @staticmethod
    def _env_int(name: str, default: int, minimum: Optional[int] = None, maximum: Optional[int] = None) -> int:
        raw = os.getenv(name)
        if raw is None or raw.strip() == "":
            value = default
        else:
            try:
                value = int(raw)
            except ValueError:
                logger.warning("Invalid integer env value for %s. Using default=%s.", name, default)
                value = default
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value

    @property
    def offline_mode(self) -> bool:
        value = os.getenv("KARI_BEDROCK_OFFLINE")
        return bool(value and value.strip().lower() in {"1", "true", "yes", "on"})

    @property
    def configured(self) -> bool:
        return self.credentials.is_explicit() or default_chain_candidate_present()

    def _ensure_clients(self) -> None:
        if self.initialization_error:
            raise GenerationFailed(self.initialization_error)
        if self._runtime_client is not None and self._control_client is not None:
            return

        try:
            boto3 = importlib.import_module("boto3")
            botocore_config = importlib.import_module("botocore.config")
        except ImportError as ex:
            self.initialization_error = (
                "boto3 is not installed. Install the boto3 dependency to use Amazon Bedrock."
            )
            logger.error(self.initialization_error)
            raise GenerationFailed(self.initialization_error) from ex

        region = self.credentials.resolved_region()
        config = botocore_config.Config(
            connect_timeout=min(10, self.timeout),
            read_timeout=self.timeout,
            retries={"max_attempts": 0},
        )

        session_kwargs: Dict[str, Any] = {"region_name": region}
        if self.credentials.is_explicit():
            session_kwargs.update(
                {
                    "aws_access_key_id": self.credentials.access_key_id,
                    "aws_secret_access_key": self.credentials.secret_access_key,
                }
            )
            if self.credentials.session_token:
                session_kwargs["aws_session_token"] = self.credentials.session_token

        try:
            self._session = boto3.Session(**session_kwargs)
            if self._endpoint_url:
                self._runtime_client = self._session.client("bedrock-runtime", endpoint_url=self._endpoint_url, config=config)
                self._control_client = self._session.client("bedrock", endpoint_url=self._endpoint_url, config=config)
            else:
                self._runtime_client = self._session.client("bedrock-runtime", config=config)
                self._control_client = self._session.client("bedrock", config=config)
        except Exception as ex:
            self.initialization_error = f"Bedrock client initialization failed: {ex}"
            logger.error("Bedrock client initialization failed: %s", ex)
            raise GenerationFailed(self.initialization_error) from ex

    def _classify_error(self, error: Exception) -> tuple[str, str]:
        classified = _classify_bedrock_client_error(error)
        if classified[0] != "unknown_error":
            return classified
        lowered = str(error).lower()
        if "nocredentialserror" in lowered or "no credentials" in lowered or "unable to locate credentials" in lowered:
            return (
                "configuration_error",
                "No resolvable AWS credentials. Store a secret key or set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY.",
            )
        return classified

    def _retry_with_backoff(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        last_exception: Optional[Exception] = None

        for attempt in range(self.max_retries):
            try:
                return func(*args, **kwargs)
            except Exception as ex:
                last_exception = ex
                error_type, _ = self._classify_error(ex)

                if error_type not in {"rate_limit_error", "connectivity_error"}:
                    raise ex

                if attempt >= self.max_retries - 1:
                    break

                wait_seconds = min(8.0, float(2**attempt)) + random.uniform(0.0, 0.25)
                logger.warning(
                    "Bedrock retryable error. attempt=%s max_retries=%s error_type=%s wait_seconds=%.2f",
                    attempt + 1,
                    self.max_retries,
                    error_type,
                    wait_seconds,
                )
                time.sleep(wait_seconds)

        if last_exception is not None:
            raise last_exception

        raise RuntimeError("Bedrock retry loop exited without executing the operation.")

    @staticmethod
    def _build_converse_request(
        prompt: str,
        model: str,
        system_message: Optional[str],
        inference_config: Dict[str, Any],
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {
            "modelId": model,
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
        }
        if system_message:
            request["system"] = [{"text": system_message}]
        if inference_config:
            request["inferenceConfig"] = inference_config
        return request

    @staticmethod
    def _build_inference_config(kwargs: Dict[str, Any]) -> Dict[str, Any]:
        inference_config: Dict[str, Any] = {}
        max_tokens = kwargs.pop("max_tokens", None)
        if max_tokens is None:
            max_tokens = kwargs.pop("max_output_tokens", 1000)
        inference_config["maxTokens"] = int(max_tokens)
        temperature = kwargs.pop("temperature", 0.7)
        inference_config["temperature"] = float(temperature)
        top_p = kwargs.pop("top_p", None)
        if top_p is not None:
            inference_config["topP"] = float(top_p)
        return inference_config

    @staticmethod
    def _sanitize_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
        ignored = {
            "stream",
            "provider",
            "timeout_ms",
            "request_id",
            "correlation_id",
            "user_id",
            "tenant_id",
            "session_id",
            "conversation_id",
            "model",
            "system_message",
            "max_tokens",
            "max_output_tokens",
            "temperature",
            "top_p",
        }
        return {key: value for key, value in kwargs.items() if key not in ignored}

    @staticmethod
    def _extract_text(response: Any) -> str:
        output = response.get("output") if isinstance(response, dict) else None
        message = output.get("message") if isinstance(output, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not content:
            return ""
        return "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict)
        ).strip()

    def generate_text(self, prompt: str, **kwargs: Any) -> str:
        t0 = time.time()
        self._ensure_clients()

        requested_model = str(kwargs.pop("model", None) or self.model)
        system_message = kwargs.pop("system_message", None)
        inference_config = self._build_inference_config(kwargs)
        self._sanitize_kwargs(kwargs)
        request = self._build_converse_request(prompt, requested_model, system_message, inference_config)

        try:
            response = self._retry_with_backoff(self._runtime_client.converse, **request)
            text = self._extract_text(response)

            if not text:
                stop_reason = str(response.get("stopReason") or "")
                if stop_reason in {"refusal", "guardrail_intervened", "content_filtered"}:
                    raise GenerationFailed(
                        f"Content blocked by Bedrock guardrails or model safety (stopReason={stop_reason})."
                    )
                raise GenerationFailed(
                    f"Bedrock returned no usable text (stopReason={stop_reason or 'unknown'})."
                )

            usage = response.get("usage") or {}
            self.last_usage = {
                "prompt_tokens": int(usage.get("inputTokens") or 0),
                "completion_tokens": int(usage.get("outputTokens") or 0),
                "total_tokens": int(usage.get("totalTokens") or 0),
                "cost": 0.0,
            }

            record_llm_metric("generate_text", time.time() - t0, True, "amazon-nova")
            logger.debug(
                "Bedrock generation succeeded. model=%s latency_ms=%.2f response_length=%s",
                requested_model,
                (time.time() - t0) * 1000,
                len(text),
            )
            return text

        except GenerationFailed:
            record_llm_metric("generate_text", time.time() - t0, False, "amazon-nova")
            raise
        except Exception as ex:
            record_llm_metric("generate_text", time.time() - t0, False, "amazon-nova", error=str(ex))
            error_type, user_message = self._classify_error(ex)
            raise GenerationFailed(f"Amazon Nova generation failed: {user_message}") from ex

    def stream_generate(self, prompt: str, **kwargs: Any) -> Iterator[str]:
        t0 = time.time()
        self._ensure_clients()

        requested_model = str(kwargs.pop("model", None) or self.model)
        system_message = kwargs.pop("system_message", None)
        inference_config = self._build_inference_config(kwargs)
        self._sanitize_kwargs(kwargs)
        request = self._build_converse_request(prompt, requested_model, system_message, inference_config)

        try:
            stream = self._retry_with_backoff(self._runtime_client.converse_stream, **request)
            yielded_any = False
            total_chars = 0
            stop_reason = ""

            for event in stream.get("stream", []):
                if not isinstance(event, dict):
                    continue

                message_stop = event.get("messageStop")
                if isinstance(message_stop, dict):
                    stop_reason = str(message_stop.get("stopReason") or stop_reason)
                    if stop_reason in {"refusal", "guardrail_intervened", "content_filtered"} and not yielded_any:
                        raise GenerationFailed(
                            f"Content blocked by Bedrock guardrails or model safety (stopReason={stop_reason})."
                        )
                    continue

                delta_event = event.get("contentBlockDelta")
                if not isinstance(delta_event, dict):
                    continue
                delta = delta_event.get("delta")
                text = ""
                if isinstance(delta, dict):
                    text = str(delta.get("text") or "")
                if not text:
                    continue

                yielded_any = True
                total_chars += len(text)
                yield text

            if not yielded_any:
                raise GenerationFailed(
                    f"Bedrock stream produced no usable text (stopReason={stop_reason or 'unknown'})."
                )

            record_llm_metric("stream_generate", time.time() - t0, True, "amazon-nova")
            logger.debug(
                "Bedrock stream completed. model=%s latency_ms=%.2f response_length=%s",
                requested_model,
                (time.time() - t0) * 1000,
                total_chars,
            )

        except GenerationFailed:
            record_llm_metric("stream_generate", time.time() - t0, False, "amazon-nova")
            raise
        except Exception as ex:
            record_llm_metric("stream_generate", time.time() - t0, False, "amazon-nova", error=str(ex))
            error_type, user_message = self._classify_error(ex)
            raise GenerationFailed(f"Amazon Nova streaming failed: {user_message}") from ex

    def embed(self, text: Union[str, List[str]], **kwargs: Any) -> Any:
        raise EmbeddingFailed(
            "Amazon Nova models on Bedrock do not provide an embeddings API. "
            "Configure a dedicated embedding provider."
        )

    def _cache_is_fresh(self) -> bool:
        if self._model_cache_ttl_seconds <= 0:
            return False
        if not self._model_cache:
            return False
        return (time.time() - self._model_cache_ts) < self._model_cache_ttl_seconds

    def _set_model_cache(
        self, models: List[str], source: str, error: Optional[str] = None
    ) -> List[str]:
        normalized = sorted(set(models))
        self._model_cache = normalized
        self._model_cache_ts = time.time()
        self._model_cache_source = source
        self._model_cache_error = error
        return normalized

    def _list_nova_models(self) -> List[str]:
        response = self._control_client.list_foundation_models(
            byProvider="amazon",
            byOutputModality="TEXT",
        )
        models: List[str] = []
        for summary in response.get("modelSummaries", []) or []:
            model_id = str(summary.get("modelId") or "").strip()
            if model_id and model_id.startswith("amazon.nova"):
                models.append(model_id)
        return models

    def get_models(self, force_refresh: bool = False) -> List[str]:
        if self.offline_mode:
            return self._set_model_cache(list(STATIC_NOVA_MODELS), source="offline_static", error=None)

        if not force_refresh and self._cache_is_fresh():
            return list(self._model_cache)

        if self.initialization_error:
            return self._set_model_cache([], source="unavailable", error=self.initialization_error)

        try:
            self._ensure_clients()
            discovered = self._retry_with_backoff(self._list_nova_models)
            if not discovered:
                return self._set_model_cache([], source="unavailable", error="Bedrock reported no Nova models.")
            return self._set_model_cache(discovered, source="live_discovery", error=None)
        except Exception as ex:
            error_type, user_message = self._classify_error(ex)
            if error_type == "authentication_error":
                self.initialization_error = user_message
            return self._set_model_cache([], source="unavailable", error=user_message)

    def _get_common_models(self) -> List[str]:
        return list(STATIC_NOVA_MODELS)

    def get_provider_info(self) -> Dict[str, Any]:
        try:
            models = self.get_models()
        except Exception as ex:
            models = []
            self._model_cache_error = str(ex)

        configured = self.configured
        initialized = self._runtime_client is not None and self.initialization_error is None
        available = bool(configured and models and self._model_cache_source in {"live_discovery", "offline_static"})

        return {
            "name": "amazon-nova",
            "model": self.model,
            "configured": configured,
            "credentials": self.credentials.redacted(),
            "initialized": initialized,
            "available": available,
            "initialization_error": self.initialization_error,
            "available_models": models,
            "model_source": self._model_cache_source,
            "model_cache_age_seconds": max(0.0, time.time() - self._model_cache_ts)
            if self._model_cache_ts
            else None,
            "model_discovery_error": self._model_cache_error,
            "supports_streaming": True,
            "supports_embeddings": False,
            "supports_multimodal": True,
            "supports_tool_use": True,
            "region": self.credentials.resolved_region(),
            "timeout": self.timeout,
            "max_retries": self.max_retries,
            "offline_mode": self.offline_mode,
        }

    def health_check(self) -> Dict[str, Any]:
        start_time = time.time()

        if self.offline_mode:
            models = self.get_models()
            return {
                "status": "degraded",
                "provider": "amazon-nova",
                "configured": True,
                "offline_mode": True,
                "model_tested": None,
                "response_time": time.time() - start_time,
                "model_discovery": {
                    "status": "offline_static",
                    "models_found": len(models),
                    "source": "offline_static",
                    "sample_models": models[:5],
                },
                "warning": "Bedrock offline mode is enabled. Models are metadata only.",
            }

        if self.initialization_error:
            return {
                "status": "unhealthy",
                "provider": "amazon-nova",
                "configured": self.configured,
                "offline_mode": False,
                "response_time": time.time() - start_time,
                "error_type": "configuration_error",
                "error": self.initialization_error,
                "credentials": self.credentials.redacted(),
                "model_discovery": {"status": "unavailable", "models_found": 0, "source": "unavailable"},
            }

        try:
            self._ensure_clients()
            discovered = self._retry_with_backoff(self._list_nova_models)
            self._set_model_cache(discovered, source="live_discovery", error=None)

            response = self._runtime_client.converse(
                **self._build_converse_request("ping", self.model, None, {"maxTokens": 1})
            )
            health_text = self._extract_text(response)

            return {
                "status": "healthy",
                "provider": "amazon-nova",
                "configured": True,
                "offline_mode": False,
                "response_time": time.time() - start_time,
                "model_tested": self.model,
                "response_length": len(health_text),
                "credentials_status": "valid",
                "connectivity": "ok",
                "region": self.credentials.resolved_region(),
                "model_discovery": {
                    "status": "success",
                    "models_found": len(discovered),
                    "source": self._model_cache_source,
                    "sample_models": discovered[:5],
                },
                "capabilities": {
                    "text_generation": True,
                    "streaming": True,
                    "embeddings": False,
                    "multimodal": True,
                    "tool_use": True,
                    "guardrails": True,
                },
            }

        except Exception as ex:
            error_type, user_message = self._classify_error(ex)
            return {
                "status": "unhealthy",
                "provider": "amazon-nova",
                "configured": self.configured,
                "offline_mode": False,
                "response_time": time.time() - start_time,
                "error_type": error_type,
                "error": user_message,
                "raw_error_type": type(ex).__name__,
                "credentials": self.credentials.redacted(),
                "model_discovery": {
                    "status": "failed" if self._model_cache_error else self._model_cache_source,
                    "models_found": len(self._model_cache),
                    "source": self._model_cache_source,
                    "error": self._model_cache_error,
                    "sample_models": self._model_cache[:5],
                },
            }

    def validate_config(self) -> Dict[str, Any]:
        if not self.configured:
            return {
                "valid": False,
                "error": "No AWS credentials configured for Amazon Bedrock.",
            }
        if self.initialization_error:
            return {"valid": False, "error": self.initialization_error}
        return {"valid": True, "message": "Amazon Bedrock configuration valid"}

    def ping(self) -> bool:
        try:
            return self.health_check().get("status") == "healthy"
        except Exception:
            return False

    def available_models(self) -> List[str]:
        try:
            return self.get_models()
        except Exception:
            return []


def verify_bedrock_credentials(candidate: Optional[str] = None) -> Dict[str, Any]:
    """Verify candidate AWS credentials against Bedrock by listing foundation models.

    The candidate may be a JSON credential blob or a plain secret access key
    paired with AWS_ACCESS_KEY_ID from the environment. No credential material
    is included in the returned result.
    """
    bundle = resolve_bedrock_credentials(candidate)

    if not bundle.is_explicit() and not default_chain_candidate_present():
        return {
            "valid": False,
            "status": "missing_credentials",
            "message": (
                "No AWS credentials available. Provide a JSON credential blob or a secret "
                "access key (with AWS_ACCESS_KEY_ID set), or configure the standard AWS "
                "environment or profile."
            ),
            "models_discovered": 0,
        }

    try:
        boto3 = importlib.import_module("boto3")
    except ImportError:
        return {
            "valid": False,
            "status": "dependency_missing",
            "message": "boto3 is not installed.",
            "models_discovered": 0,
        }

    region = bundle.resolved_region()
    session_kwargs: Dict[str, Any] = {"region_name": region}
    if bundle.is_explicit():
        session_kwargs.update(
            {
                "aws_access_key_id": bundle.access_key_id,
                "aws_secret_access_key": bundle.secret_access_key,
            }
        )
        if bundle.session_token:
            session_kwargs["aws_session_token"] = bundle.session_token

    try:
        session = boto3.Session(**session_kwargs)
        client = session.client("bedrock")
        response = client.list_foundation_models(
            byProvider="amazon",
            byOutputModality="TEXT",
        )
        nova_models = sum(
            1
            for summary in response.get("modelSummaries", []) or []
            if str(summary.get("modelId") or "").startswith("amazon.nova")
        )
        if nova_models == 0:
            return {
                "valid": False,
                "status": "unverified",
                "message": "Credentials authenticated but no Amazon Nova models are accessible in this region.",
                "models_discovered": 0,
            }
        return {
            "valid": True,
            "status": "verified",
            "message": "AWS credentials authenticated with Bedrock and Nova models are accessible.",
            "models_discovered": nova_models,
        }
    except Exception as exc:
        error_type, user_message = _classify_bedrock_client_error(exc)
        state = "invalid" if error_type in {"authentication_error", "insufficient_permissions"} else "unverified"
        return {
            "valid": False,
            "status": state,
            "message": user_message,
            "models_discovered": 0,
            "error_type": error_type,
            "region": region,
        }


def discover_bedrock_model_ids(stored_value: Optional[str] = None) -> List[str]:
    """Discover live Amazon Nova model IDs using stored or ambient credentials."""
    bundle = resolve_bedrock_credentials(stored_value)
    if not bundle.is_explicit() and not default_chain_candidate_present():
        return []

    try:
        boto3 = importlib.import_module("boto3")
    except ImportError:
        return []

    region = bundle.resolved_region()
    session_kwargs: Dict[str, Any] = {"region_name": region}
    if bundle.is_explicit():
        session_kwargs.update(
            {
                "aws_access_key_id": bundle.access_key_id,
                "aws_secret_access_key": bundle.secret_access_key,
            }
        )
        if bundle.session_token:
            session_kwargs["aws_session_token"] = bundle.session_token

    try:
        session = boto3.Session(**session_kwargs)
        client = session.client("bedrock")
        response = client.list_foundation_models(
            byProvider="amazon",
            byOutputModality="TEXT",
        )
        models: List[str] = []
        for summary in response.get("modelSummaries", []) or []:
            model_id = str(summary.get("modelId") or "").strip()
            if model_id and model_id.startswith("amazon.nova"):
                models.append(model_id)
        return sorted(set(models))
    except Exception as exc:
        logger.warning(
            "Bedrock model discovery unavailable. error_type=%s",
            type(exc).__name__,
        )
        return []
