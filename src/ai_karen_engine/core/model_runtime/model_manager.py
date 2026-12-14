from __future__ import annotations

"""Central runtime authority for model selection and execution.

Specialist capabilities such as Soft Reasoning may consume an already-selected,
already-cached runtime through ``resolve_runtime``. They must never construct a
parallel model instance or bypass ProviderRegistryService.
"""

import asyncio
import inspect
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, Iterable, Iterator, List, Mapping, Optional

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.model_runtime.embedding_manager import EmbeddingManager
from ai_karen_engine.core.model_runtime.governed_model_admission import (
    GovernedToolModelAdmission,
)
from ai_karen_engine.core.model_runtime.openai_compatible_client import (
    OpenAICompatibleRuntimeClient,
)
from ai_karen_engine.core.model_runtime.provider_contracts import (
    EmbeddingFailed,
    ProviderNotAvailable,
)
from ai_karen_engine.core.model_runtime.provider_execution import (
    ProviderExecutionError,
    ProviderExecutionResult,
    execute_provider_endpoint,
    provider_endpoint_requires_external_permission,
)
from ai_karen_engine.core.model_runtime.provider_endpoint import (
    ProviderEndpoint,
    ProviderEndpointType,
)
from ai_karen_engine.core.model_runtime.provider_health_monitor import (
    HealthStatus,
    NativeExecutionObservation,
    ProviderHealthMonitor,
)
from ai_karen_engine.core.model_runtime.provider_registry_service import (
    ProviderCapability,
    ProviderRegistryService,
    get_provider_registry_service,
)
from ai_karen_engine.core.runtime.resilience.circuit_breaker import (
    CircuitBreaker,
    get_breaker_registry,
)
from ai_karen_engine.core.runtime.resilience.fallback_manager import (
    FallbackManager as ResilienceFallbackManager,
    get_fallback_manager as get_resilience_fallback_manager,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class RuntimeSelection:
    provider_id: str
    display_name: str
    endpoint_type: ProviderEndpointType
    model: Optional[str] = None
    base_url: Optional[str] = None
    supports_streaming: bool = False
    supports_embeddings: bool = False
    selected_via: str = "registry"
    metadata: Mapping[str, Any] = field(default_factory=dict)
    runtime_engine: Optional[str] = None


class ModelManager:
    """Single source of truth for provider selection and model execution."""

    def __init__(
        self,
        registry: Optional[ProviderRegistryService] = None,
        selector: Optional[Any] = None,
        health_monitor: Optional[ProviderHealthMonitor] = None,
        fallback_manager: Optional[ResilienceFallbackManager] = None,
        embedding_manager: Optional[EmbeddingManager] = None,
    ) -> None:
        self.registry = registry or get_provider_registry_service()
        self.selector = selector
        self.health_monitor = health_monitor or self.registry.health_monitor
        self.fallback_manager = fallback_manager or get_resilience_fallback_manager()
        self.embedding_manager = embedding_manager or EmbeddingManager()
        self.circuit_breakers: Dict[str, CircuitBreaker] = {}
        self._runtime_cache: Dict[str, Any] = {}
        self._runtime_cache_endpoints: Dict[str, ProviderEndpoint] = {}
        self._runtime_cache_lock = threading.Lock()

    def select_provider(
        self,
        capability: str = "chat_completion",
        *,
        context: Optional[Dict[str, Any]] = None,
        stream: bool = False,
    ) -> Optional[RuntimeSelection]:
        preferred_provider = None
        if context:
            preferred_provider = context.get("preferred_provider")
            runtime_family = str(context.get("preferred_runtime_family") or "").lower()
            if not preferred_provider:
                if runtime_family == "transformers":
                    preferred_provider = "builtin_transformers"
                elif context.get("local_first"):
                    preferred_provider = "builtin_transformers"

        capability_enum = self._normalize_capability(capability)
        provider_id = self.registry.select_provider_with_fallback(
            preferred_provider=preferred_provider,
            capability=capability_enum,
            fallback_chain_name=self._fallback_chain_name(capability_enum),
        )
        if not provider_id:
            return None

        endpoint = self._resolve_endpoint(provider_id)
        if not endpoint:
            return None

        return RuntimeSelection(
            provider_id=endpoint.provider_id,
            display_name=endpoint.display_name,
            endpoint_type=endpoint.endpoint_type,
            model=endpoint.default_model,
            runtime_engine=endpoint.runtime_engine.value,
            base_url=endpoint.base_url,
            supports_streaming=endpoint.supports_streaming,
            supports_embeddings=endpoint.supports_embeddings,
            selected_via="registry",
            metadata=dict(endpoint.metadata),
        )

    def choose_tool_model_from_learning(
        self, *, provider_id: str, baseline_model: str,
        eligible_models: list[str], tenant_id: str, user_id: str,
        task_type: str, signals: Any | None,
    ) -> tuple[str, str]:
        """ModelManager remains the ONLY model selection authority.

        Signals are Intelligence advice. Neither a learning record nor an
        agent can add a provider/model to the allowed healthy registry set.
        """
        from ai_karen_engine.config.learning import get_learning_settings
        from ai_karen_engine.core.intelligence.ml.model_outcome_signals import (
            choose_operationally_learned_model,
        )

        if baseline_model not in eligible_models:
            raise ProviderNotAvailable("Baseline outside registered model inventory")

        settings = get_learning_settings()
        if not settings.model_routing_signals_enabled:
            return baseline_model, "baseline_learning_disabled"
        selected, source = choose_operationally_learned_model(
            signals, tenant_id=tenant_id, user_id=user_id,
            task_type=task_type, provider_id=provider_id,
            baseline_model=baseline_model,
            eligible_models=eligible_models,
            min_samples=settings.model_routing_min_samples,
            max_failure_rate=settings.model_routing_max_failure_rate,
            min_reliability_gain=settings.model_routing_min_reliability_gain,
        )
        if selected not in eligible_models:
            raise ProviderNotAvailable(
                "Learned recommendation outside registered model inventory"
            )
        if selected != baseline_model and not settings.model_routing_adaptive_enabled:
            # A completion-rate observation is not a verified measure of
            # task correctness. Keep learning active as shadow evidence until
            # the policy has passed real held-out/shadow promotion gates.
            logger.info(
                "learning.model_routing.shadow_candidate",
                extra={
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "task_type": task_type,
                    "provider_id": provider_id,
                    "baseline_model": baseline_model,
                    "recommended_model": selected,
                    "signal_version": getattr(signals, "version", ""),
                },
            )
            return baseline_model, "shadow_operational_recommendation"
        return selected, source

    def resolve_runtime(self, selection: RuntimeSelection) -> Any:
        """Return the canonical cached runtime for an authorized selection.

        This is the supported specialist-capability boundary. Callers may inspect
        typed runtime capabilities or borrow model internals through an adapter,
        but provider/model selection remains owned by ModelManager.
        """

        endpoint = self._resolve_endpoint(selection.provider_id)
        if endpoint is None:
            raise ProviderNotAvailable(
                f"Provider endpoint not found: {selection.provider_id}"
            )
        if (
            not endpoint.enabled
            or endpoint.endpoint_type != selection.endpoint_type
            or endpoint.base_url != selection.base_url
            or endpoint.default_model != selection.model
            or (
                selection.runtime_engine is not None
                and selection.runtime_engine != endpoint.runtime_engine.value
            )
        ):
            raise ProviderNotAvailable("runtime_selection_registry_drift")
        # Do not block the event loop behind native retirement or another
        # resolver. A busy cache remains authoritative until a later retry.
        if not self._runtime_cache_lock.acquire(blocking=False):
            raise ProviderNotAvailable("model_runtime_cache_busy")
        try:
            # Revalidate after winning cache ownership; registry configuration
            # can change between the initial lookup and this lock.
            if self._resolve_endpoint(selection.provider_id) != endpoint:
                raise ProviderNotAvailable("runtime_selection_registry_drift")
            runtime = self._runtime_cache.get(selection.provider_id)
            if (
                runtime is not None
                and not endpoint.api_key_env
                and self._runtime_cache_endpoints.get(selection.provider_id) == endpoint
            ):
                return runtime
            if runtime is not None:
                from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
                    TransformersRuntime,
                )
                if isinstance(runtime, TransformersRuntime):
                    # Never evict the old native owner until it has disabled
                    # future warm/borrow/generation on that instance.
                    runtime.retire_for_cache_replacement()
                self._runtime_cache.pop(selection.provider_id, None)
                self._runtime_cache_endpoints.pop(selection.provider_id, None)
            replacement = self._build_runtime(endpoint)
            if not endpoint.api_key_env:
                self._runtime_cache[selection.provider_id] = replacement
                self._runtime_cache_endpoints[selection.provider_id] = endpoint
            return replacement
        finally:
            self._runtime_cache_lock.release()

    def _normalize_capability(
        self, capability: str | ProviderCapability
    ) -> Optional[ProviderCapability]:
        if isinstance(capability, ProviderCapability):
            return capability
        value = str(capability or "").strip().lower()
        if value in {"chat", "chat_completion", "text", "text_generation"}:
            return ProviderCapability.TEXT_GENERATION
        if value == "embeddings":
            return ProviderCapability.EMBEDDINGS
        if value == "streaming":
            return ProviderCapability.STREAMING
        try:
            return ProviderCapability(value)
        except Exception:
            return ProviderCapability.TEXT_GENERATION

    def _fallback_chain_name(
        self, capability: Optional[ProviderCapability]
    ) -> Optional[str]:
        if capability == ProviderCapability.EMBEDDINGS:
            return "embeddings"
        return "text_generation"

    def _resolve_endpoint(self, provider_id: str) -> Optional[ProviderEndpoint]:
        endpoint = self.registry.get_provider_endpoint(provider_id)
        if endpoint:
            return endpoint

        registration = getattr(self.registry, "_provider_registrations", {}).get(provider_id)
        if registration is None:
            return None
        base_url = registration.metadata.get("base_url") if registration.metadata else None
        endpoint_type = (
            ProviderEndpointType.OPENAI_COMPATIBLE
            if base_url
            else ProviderEndpointType.BUILTIN_TRANSFORMERS
        )
        return ProviderEndpoint(
            provider_id=provider_id,
            display_name=registration.description or provider_id,
            endpoint_type=endpoint_type,
            base_url=base_url,
            enabled=True,
            builtin=False,
            tenant_scoped=True,
            supports_streaming=registration.supports_streaming,
            supports_embeddings=registration.supports_embeddings,
            supports_models_endpoint=bool(base_url),
            fallback_eligible=True,
            default_model=registration.default_model,
            metadata=dict(registration.metadata),
        )

    async def generate_chat(
        self,
        messages: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
        stream: bool = False,
        return_receipt: bool = False,
        execution_admission: GovernedToolModelAdmission | None = None,
        **kwargs: Any,
    ) -> Any:
        if execution_admission is not None:
            if not isinstance(execution_admission, GovernedToolModelAdmission):
                raise PermissionError("governed_model_transport_admission_required")
            # No provider discovery or local model warm on a forged session.
            execution_admission._require_scope()
        if type(return_receipt) is not bool or (return_receipt and stream):
            raise ProviderNotAvailable("model_execution_receipt_mode_invalid")
        selection = self.select_provider("chat_completion", context=context, stream=stream)
        if not selection:
            raise ProviderNotAvailable("No capable model provider is available")

        requested_model = kwargs.get("model")
        if requested_model not in (None, "") and (
            not isinstance(requested_model, str)
            or requested_model != selection.model
        ):
            raise ProviderNotAvailable("requested_model_not_registry_eligible")

        prompt = self._messages_to_prompt(messages)
        if not self._provider_is_healthy(selection.provider_id):
            raise ProviderNotAvailable(f"Provider unhealthy: {selection.provider_id}")

        # Compatibility calls do not own canonical transport evidence. Keep
        # their resilience penalties separate from admitted provider calls.
        breaker_key = (
            selection.provider_id if execution_admission is not None
            else f"compatibility.{selection.provider_id}"
        )
        breaker = self._get_breaker(breaker_key)
        if not breaker.allow_request():
            raise ProviderNotAvailable(f"Circuit breaker open: {selection.provider_id}")

        # For governed calls, reserve the original request's budget only after
        # the exact canonical endpoint is identified, before model warm or HTTP.
        if execution_admission is not None:
            endpoint = self._resolve_endpoint(selection.provider_id)
            if endpoint is None:
                raise ProviderNotAvailable("governed_model_endpoint_unavailable")
            # Preserve the existing local-only Core inference boundary. Moving
            # to the canonical executor must not silently enable cloud access.
            if endpoint.endpoint_type == ProviderEndpointType.OPENAI_COMPATIBLE:
                if provider_endpoint_requires_external_permission(endpoint):
                    raise ProviderNotAvailable("governed_external_compatibility_requires_canonical_transport")
            if (
                not endpoint.enabled
                or endpoint.provider_id != selection.provider_id
                or endpoint.endpoint_type != selection.endpoint_type
                or endpoint.base_url != selection.base_url
                or endpoint.default_model != selection.model
                or (
                    selection.runtime_engine is not None
                    and endpoint.runtime_engine.value != selection.runtime_engine
                )
            ):
                raise ProviderNotAvailable("governed_model_selection_registry_drift")
            if endpoint.endpoint_type == ProviderEndpointType.OPENAI_COMPATIBLE:
                # The compatibility iterator owns no admitted streaming
                # lifetime. Reject rather than hand out an unbounded iterator.
                if stream:
                    raise ProviderNotAvailable("governed_model_stream_unsupported")
                if set(kwargs) - {"model", "max_tokens", "temperature"}:
                    raise ProviderNotAvailable("governed_model_execution_options_unsupported")
                max_tokens = kwargs.get("max_tokens", 512)
                temperature = kwargs.get("temperature", 0.7)
                if (
                    type(max_tokens) is not int
                    or max_tokens <= 0
                    or type(temperature) not in (int, float)
                    or not math.isfinite(temperature)
                    or temperature < 0
                ):
                    raise ProviderNotAvailable("governed_model_execution_options_invalid")
                if not messages or any(
                    not isinstance(message, dict)
                    or set(message) != {"role", "content"}
                    or message.get("role") not in ("system", "user", "assistant")
                    or not isinstance(message.get("content"), str)
                    for message in messages
                ):
                    raise ProviderNotAvailable("governed_model_messages_invalid")
                await execution_admission.reserve_transport(
                    endpoint, model=selection.model, max_tokens=max_tokens,
                )
                return await self._execute_admitted_http(
                    endpoint, execution_admission, messages=messages,
                    model=selection.model, max_tokens=max_tokens,
                    temperature=float(temperature), return_receipt=return_receipt,
                    breaker=breaker,
                )
            if endpoint.endpoint_type == ProviderEndpointType.BUILTIN_TRANSFORMERS:
                if stream:
                    raise ProviderNotAvailable("governed_model_stream_unsupported")
                if {"required_model", "before_generate"} & kwargs.keys():
                    raise ProviderNotAvailable("governed_model_execution_options_unsupported")
                target = self.resolve_native_target(selection)
                # Check policy against the concrete target, not an auto alias.
                await execution_admission.reserve_native_generation(endpoint, model=target)
                return await self._execute_admitted_native(
                    selection, execution_admission, endpoint=endpoint, prompt=prompt, target=target,
                    return_receipt=return_receipt, breaker=breaker, options=kwargs,
                )
            # No other endpoint has an owned, admitted executor here. Never
            # fall through to a compatibility runtime after charging quota.
            raise ProviderNotAvailable("governed_model_execution_protocol_unsupported")
        provider = self.resolve_runtime(selection)

        start = time.perf_counter()
        try:
            if stream:
                return self.stream_provider(provider, prompt, **kwargs)
            # Compatibility HTTP may serve an auto-selected model. Obtain
            # the response and its reported model from *one* request result.
            # Reading a shared client's mutable "model" after await races
            # concurrent calls and can attach another request's identity.
            observed_model = None
            if return_receipt:
                from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
                    TransformersRuntime,
                )

                if isinstance(provider, (OpenAICompatibleRuntimeClient, TransformersRuntime)):
                    response, observed_model = await asyncio.to_thread(
                        provider.generate_text_with_model, prompt, **kwargs
                    )
                    if (
                        not isinstance(observed_model, str)
                        or not observed_model.strip()
                        or observed_model.lower() == "auto"
                    ):
                        denial = (
                            "compatibility_execution_model_unobserved"
                            if isinstance(provider, OpenAICompatibleRuntimeClient)
                            else "native_execution_model_unobserved"
                        )
                        raise ProviderNotAvailable(denial)
                else:
                    raise ProviderNotAvailable("model_execution_provenance_unsupported")
                # Observed-model identity is part of the typed receipt path.
                # Text-only callers must not be forced to invent provenance.
                if selection.model not in {None, "", "auto"}:
                    if isinstance(provider, TransformersRuntime):
                        matching_model = (
                            isinstance(observed_model, str)
                            and os.path.realpath(selection.model)
                            == os.path.realpath(observed_model)
                        )
                    else:
                        matching_model = observed_model == selection.model
                    if not matching_model:
                        raise ProviderNotAvailable("executed_model_registry_identity_drift")
            else:
                response = await self.invoke_provider(provider, prompt, **kwargs)
            self._record_provider_result(selection.provider_id, True, start)
            breaker.record_success()
            if return_receipt:
                actual_model = (
                    observed_model
                    if observed_model not in {None, "", "auto"}
                    else selection.model if selection.model not in {None, "", "auto"} else None
                )
                return ProviderExecutionResult(
                    text=str(response or ""),
                    provider_id=selection.provider_id,
                    model=actual_model,
                    runtime_engine=selection.runtime_engine,
                )
            return response
        except Exception as exc:
            self._record_provider_result(
                selection.provider_id,
                False,
                start,
                error_message=type(exc).__name__,
            )
            breaker.record_failure()
            logger.warning(
                "compatibility_model_call_failed",
                extra={"provider_id": selection.provider_id, "error_type": type(exc).__name__},
            )
            raise

    async def _execute_admitted_http(
        self,
        endpoint: ProviderEndpoint,
        admission: GovernedToolModelAdmission,
        *,
        messages: List[Dict[str, Any]],
        model: str | None,
        max_tokens: int,
        temperature: float,
        return_receipt: bool,
        breaker: CircuitBreaker,
    ) -> ProviderExecutionResult | str:
        """Use the canonical async executor after exactly one reservation."""
        try:
            async with admission.admitted_execution_deadline():
                result = await execute_provider_endpoint(
                    endpoint, messages=messages, model=model,
                    max_tokens=max_tokens, temperature=temperature, local_only=True,
                )
                if (
                    not isinstance(result, ProviderExecutionResult)
                    or result.provider_id != endpoint.provider_id
                    or result.runtime_engine != endpoint.runtime_engine.value
                    or not isinstance(result.model, str)
                    or not result.model.strip()
                    or result.model.strip().lower() == "auto"
                    or (model not in (None, "", "auto") and result.model != model)
                    or not isinstance(result.text, str)
                    or not result.text.strip()
                ):
                    raise ProviderNotAvailable("inference_execution_provenance_unavailable")
            # The canonical HTTP transport has already observed shared health.
            if endpoint.tenant_scoped is False:
                breaker.record_success()
            return result if return_receipt else result.text
        except Exception as exc:
            if isinstance(exc, ProviderExecutionError) and exc.shared_health_failure_observed:
                breaker.record_failure()
            logger.warning(
                "governed_model_http_failed",
                extra={"provider_id": endpoint.provider_id, "error_type": type(exc).__name__},
            )
            raise

    @staticmethod
    def resolve_native_target(selection: RuntimeSelection) -> str:
        """Resolve the concrete local model once, before policy validation."""
        target = selection.model
        if target in (None, "", "auto"):
            from ai_karen_engine.config.config_manager import get_default_model

            target = get_default_model("builtin_transformers")
        if not isinstance(target, str) or not target.strip() or target.strip().lower() == "auto":
            raise ProviderNotAvailable("native_authorized_model_unavailable")
        return target

    async def _execute_admitted_native(
        self,
        selection: RuntimeSelection,
        admission: GovernedToolModelAdmission,
        *,
        endpoint: ProviderEndpoint,
        prompt: str,
        target: str,
        return_receipt: bool,
        breaker: CircuitBreaker,
        options: Dict[str, Any],
    ) -> ProviderExecutionResult | str:
        """Own native generation and verify its observed model before success."""
        from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
            TransformersRuntime,
        )

        observation = NativeExecutionObservation("generation", endpoint=endpoint)
        try:
            async with admission.admitted_execution_deadline():
                def resolve_selected(checkpoint: Callable[[], None]) -> Any:
                    checkpoint()
                    resolved = self.resolve_runtime(selection)
                    checkpoint()
                    return resolved

                # Configuration replacement can synchronize a loaded native
                # device. Own this preparation on the admitted worker deadline.
                provider = await admission.run_admitted_preparation(resolve_selected)
                if not isinstance(provider, TransformersRuntime):
                    raise ProviderNotAvailable("model_execution_provenance_unsupported")

                def generate_selected(checkpoint: Callable[[], None]) -> tuple[str, str]:
                    checkpoint()
                    with observation.bind():
                        text, observed = provider.generate_text_with_model(
                            prompt, required_model=target, before_generate=checkpoint, **options,
                        )
                    if not isinstance(observed, str) or os.path.realpath(target) != os.path.realpath(observed):
                        raise ProviderNotAvailable("executed_model_registry_identity_drift")
                    return text, observed

                response, observed_model = await admission.run_admitted_blocking(generate_selected)
                if (
                    not isinstance(observed_model, str)
                    or not observed_model.strip()
                    or observed_model.strip().lower() == "auto"
                ):
                    raise ProviderNotAvailable("native_execution_model_unobserved")
                if (
                    selection.model not in (None, "", "auto")
                    and os.path.realpath(selection.model) != os.path.realpath(observed_model)
                ):
                    raise ProviderNotAvailable("executed_model_registry_identity_drift")
                if not isinstance(response, str) or not response.strip():
                    raise ProviderNotAvailable("native_execution_empty_response")
                receipt = ProviderExecutionResult(
                    text=response, model=observed_model,
                    provider_id=selection.provider_id, runtime_engine=selection.runtime_engine,
                )
            if observation.finish("success"):
                breaker.record_success()
            return receipt if return_receipt else receipt.text
        except (Exception, asyncio.CancelledError) as exc:
            observation.finish_exception(exc)
            logger.warning(
                "governed_model_native_failed",
                extra={"provider_id": selection.provider_id, "error_type": type(exc).__name__},
            )
            raise

    async def generate_embedding(
        self,
        text: str,
        *,
        execution_admission: GovernedToolModelAdmission | None = None,
        **kwargs: Any,
    ) -> List[float]:
        """Execute a genuine local encoder only under original request admission."""
        # This canonical API has no ungoverned compatibility path. Check the
        # authenticated request before accessing encoder state or provider data.
        if not isinstance(execution_admission, GovernedToolModelAdmission):
            raise PermissionError("governed_model_transport_admission_required")
        execution_admission._require_scope()
        if kwargs:
            raise ProviderNotAvailable("embedding_execution_options_unsupported")

        # Invalid input and an uninstalled model are not actual attempts.
        # Neither may spend the original request budget.
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingFailed("embedding_input_required")
        if (
            not getattr(self.embedding_manager, "model_loaded", False)
            or getattr(self.embedding_manager, "model", None) is None
        ):
            raise EmbeddingFailed("embedding_model_unavailable")
        await execution_admission.reserve_local_embedding(
            model=self.embedding_manager.model_name,
        )
        observation = NativeExecutionObservation("embedding")

        def encode(checkpoint: Callable[[], None]) -> List[float]:
            checkpoint()
            with observation.bind():
                vector = self.embedding_manager.embed_authoritative(text)
            checkpoint()
            return vector

        try:
            vector = await execution_admission.run_admitted_blocking(encode)
        except (Exception, asyncio.CancelledError) as exc:
            observation.finish_exception(exc)
            raise
        observation.finish("success")
        return vector

    @classmethod
    async def invoke_provider(cls, provider: Any, prompt: str, **kwargs: Any) -> Any:
        for method_name in ("generate_chat", "generate_text", "generate_response", "chat"):
            method = getattr(provider, method_name, None)
            if not callable(method):
                continue
            if inspect.iscoroutinefunction(method):
                result = await method(prompt, **kwargs)
            else:
                result = await asyncio.to_thread(method, prompt, **kwargs)
            if inspect.isawaitable(result):
                return await result
            return result
        raise AttributeError("Provider does not expose a supported generation method")

    @classmethod
    async def stream_provider(
        cls,
        provider: Any,
        prompt: str,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        for method_name in ("stream_generate", "generate_text_stream", "stream_chat", "stream"):
            method = getattr(provider, method_name, None)
            if not callable(method):
                continue
            result = method(prompt, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            if hasattr(result, "__aiter__"):
                async for chunk in result:
                    if chunk:
                        yield str(chunk)
                return
            for chunk in result:
                if chunk:
                    yield str(chunk)
            return
        text = await cls.invoke_provider(provider, prompt, **kwargs)
        if text:
            yield str(text)

    @classmethod
    def invoke_provider_sync(cls, provider: Any, prompt: str, **kwargs: Any) -> Any:
        return asyncio.run(cls.invoke_provider(provider, prompt, **kwargs))

    @classmethod
    def invoke_embedding_sync(
        cls,
        provider: Any,
        text: str,
        **kwargs: Any,
    ) -> List[float]:
        async def _invoke() -> List[float]:
            manager = get_model_manager()
            return await manager.invoke_embedding(provider, text, **kwargs)
        return asyncio.run(_invoke())

    @classmethod
    def stream_provider_sync(
        cls, provider: Any, prompt: str, **kwargs: Any
    ) -> Iterator[str]:
        async def _collect() -> List[str]:
            items: List[str] = []
            async for chunk in cls.stream_provider(provider, prompt, **kwargs):
                items.append(chunk)
            return items
        for chunk in asyncio.run(_collect()):
            yield chunk

    async def invoke_embedding(
        self,
        provider: Any,
        text: str,
        **kwargs: Any,
    ) -> List[float]:
        for method_name in ("embed", "get_embeddings"):
            method = getattr(provider, method_name, None)
            if not callable(method):
                continue
            if inspect.iscoroutinefunction(method):
                result = await method(text, **kwargs)
            else:
                result = await asyncio.to_thread(method, text, **kwargs)
            if inspect.isawaitable(result):
                return await result
            return result
        raise AttributeError("Provider does not expose an embedding method")

    # Private compatibility alias. New specialist Runtime code should use
    # resolve_runtime() so the ownership boundary is explicit.
    def _get_runtime(self, selection: RuntimeSelection) -> Any:
        return self.resolve_runtime(selection)

    def _build_runtime(self, endpoint: ProviderEndpoint) -> Any:
        if endpoint.endpoint_type == ProviderEndpointType.BUILTIN_TRANSFORMERS:
            from ai_karen_engine.config.config_manager import get_default_model
            from ai_karen_engine.core.model_runtime.providers.transformers_runtime import (
                TransformersRuntime,
            )

            model_path = endpoint.default_model or None
            if not model_path or model_path == "auto":
                model_path = get_default_model("builtin_transformers") or "auto"
            return TransformersRuntime(
                model_path=model_path,
                provider_name=endpoint.provider_id,
            )

        if not endpoint.base_url:
            raise ProviderNotAvailable(f"Provider has no executable endpoint: {endpoint.provider_id}")
        api_key = None
        if endpoint.api_key_env:
            api_key = (os.getenv(endpoint.api_key_env) or "").strip() or None
        runtime = OpenAICompatibleRuntimeClient(
            model=endpoint.default_model or "auto",
            base_url=endpoint.base_url,
            api_key=api_key,
            provider_name=endpoint.provider_id,
            timeout_seconds=endpoint.timeout_seconds,
        )
        runtime.display_name = endpoint.display_name
        return runtime

    def _provider_is_healthy(self, provider_id: str) -> bool:
        health = self.health_monitor.get_provider_health(provider_id)
        if health is None or health.health_status == HealthStatus.UNKNOWN:
            status = self.registry.get_provider_status(provider_id)
            return bool(status and status.is_available)
        return health.health_status in {HealthStatus.HEALTHY, HealthStatus.DEGRADED}

    def _get_breaker(self, provider_id: str) -> CircuitBreaker:
        breaker_registry = get_breaker_registry()
        breaker = breaker_registry.get_breaker(provider_id)
        self.circuit_breakers[provider_id] = breaker
        return breaker

    def _record_provider_result(
        self,
        provider_id: str,
        success: bool,
        start_time: float,
        *,
        error_message: Optional[str] = None,
    ) -> None:
        """Compatibility-call diagnostic; never a shared health observation.

        A returned value or raised exception from an ungoverned adapter does
        not establish actual transport or native execution. Retain the
        existing private helper contract until the compatibility caller audit.
        Do not persist its legacy error_message argument: callers may supply
        raw upstream text.
        """
        elapsed = time.perf_counter() - start_time
        try:
            logger.info(
                "compatibility_model_call_resolved",
                extra={
                    "provider_id": provider_id,
                    "outcome": "returned" if success else "raised",
                    "duration_ms": elapsed * 1000.0,
                    "execution_layer": "compatibility",
                },
            )
        except Exception:
            pass

    def _messages_to_prompt(self, messages: Iterable[Dict[str, Any]]) -> str:
        parts: List[str] = []
        for message in messages:
            role = str(message.get("role", "user")).strip().upper() or "USER"
            content = str(message.get("content", "")).strip()
            if content:
                parts.append(f"{role}: {content}")
        return "\n".join(parts).strip()

_model_manager: Optional[ModelManager] = None


def get_model_manager() -> ModelManager:
    global _model_manager
    if _model_manager is None:
        _model_manager = ModelManager()
    return _model_manager


def initialize_model_manager() -> ModelManager:
    global _model_manager
    _model_manager = ModelManager()
    return _model_manager


__all__ = [
    "ModelManager", "RuntimeSelection",
    "get_model_manager", "initialize_model_manager",
]
