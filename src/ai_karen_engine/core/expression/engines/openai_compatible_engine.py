from __future__ import annotations

import logging
from contextlib import aclosing
import time
from typing import Any

from .base import BaseExpressionEngine
from ..contracts import ExpressionResult, ExpressionTask
from ..errors import (
    ExecutionAdmissionRejected,
    ExecutionDeadlineExceeded,
    PrivateEvidenceAuthorizationError,
)
from ...model_runtime.model_qualification_authority import (
    SearchSemanticExtractionUnqualified, require_qualified_search_model,
)
from ...model_runtime.provider_execution import (
    execute_provider_endpoint,
    stream_provider_endpoint,
    PersonalModelTransportGrant,
    ProviderExecutionError,
    ProviderExecutionResult,
    provider_endpoint_requires_external_permission,
)
from ...model_runtime.provider_policy import evaluate_provider_policy
from ...model_runtime.governed_model_admission import (
    GovernedToolModelAdmission,
    ModelAdmissionBudgetExhausted,
    ModelAdmissionDeadlineExceeded,
)
from ...model_runtime.provider_contracts import NativeRetirementUnverified
from ...model_runtime.runtime_engine import EndpointKind

logger = logging.getLogger(__name__)


class OpenAICompatibleEngine(BaseExpressionEngine):
    """Execute canonical OpenAI-compatible provider endpoints.

    Concrete provider identity belongs to the provider registry. This engine is
    intentionally provider-agnostic and accepts both first-party local endpoint
    registrations and tenant/config-defined custom OpenAI-compatible endpoints.
    """

    async def generate(self, task: ExpressionTask) -> ExpressionResult:
        try:
            require_qualified_search_model(task=task)
        except SearchSemanticExtractionUnqualified as exc:
            raise ExecutionAdmissionRejected(str(exc)) from None
        started = time.perf_counter()
        is_cloud = self.engine_id == "cloud"

        from ai_karen_engine.core.model_runtime.provider_registry_service import (
            get_provider_registry_service,
        )

        registry = get_provider_registry_service()
        requested_provider = str(task.preferred_provider or "auto").strip() or "auto"
        requested_model = task.preferred_model
        if task.response_schema is not None and task.token_sink is not None:
            return self._failure_result(
                task, started, "structured_response_streaming_unsupported",
                requested_provider=requested_provider,
            )
        personal = (
            task.execution_admission.personal_transport_grant(task)
            if isinstance(task.execution_admission, GovernedToolModelAdmission) else None
        )
        if personal is not None and not is_cloud:
            raise PermissionError("personal_model_transport_denied")
        provider_id = personal.provider_id if personal is not None else self._resolve_provider(task, is_cloud, registry)
        if not provider_id:
            return self._failure_result(
                task,
                started,
                "no_suitable_provider_found",
                requested_provider=requested_provider,
            )

        endpoint = (
            registry.get_personal_model_provider_endpoint(provider_id)
            if personal is not None else registry.get_provider_endpoint(provider_id)
        )
        if endpoint is None:
            return self._failure_result(
                task,
                started,
                f"provider_endpoint_not_found:{provider_id}",
                provider=provider_id,
                requested_provider=requested_provider,
            )

        provider_changed = (
            requested_provider.lower() != "auto"
            and not self._provider_ids_equivalent(
                requested_provider, endpoint.provider_id, registry,
            )
        )
        # TEMPORARY CI DIAGNOSTIC (diag/model-selection-trace): identifies which
        # layer supplies the model that reaches the provider. No content, no secrets.
        logger.info(
            "ci_model_trace stage=engine requested_provider=%s provider_id=%s "
            "requested_model=%s endpoint_default_model=%s provider_changed=%s",
            requested_provider, endpoint.provider_id, requested_model,
            endpoint.default_model, provider_changed,
        )
        if (
            task.execution_admission is not None
            and not task.execution_admission.plan.degraded_allowed
            and provider_changed
        ):
            raise PermissionError("governed_model_fallback_not_authorized")

        # Endpoint type and configured locality are not sufficient network
        # evidence. Custom and env-overridden "local" endpoints may resolve to
        # remote URLs; require the original RuntimePolicy-bound approval before
        # sending either a streaming or non-streaming model request.
        if provider_endpoint_requires_external_permission(endpoint):
            if task.local_only:
                return self._failure_result(
                    task, started, "private_evidence_local_only",
                    provider=provider_id, requested_provider=requested_provider,
                )
            try:
                approved = (
                    await task.authorize_external_engine_attempt()
                    if task.authorize_external_engine_attempt is not None
                    else False
                )
            except Exception:
                approved = False
            if approved is not True:
                logger.info(
                    "expression.external_transport_rejected",
                    extra={
                        "engine_id": self.engine_id,
                        "provider_id": provider_id,
                        "correlation_id": task.correlation_id,
                        "reason": "external_transport_not_authorized",
                    },
                )
                return self._failure_result(
                    task,
                    started,
                    "external_transport_not_authorized",
                    provider=provider_id,
                    requested_provider=requested_provider,
                )

        model = task.preferred_model
        # A model ID belongs to the selected provider. An eligible fallback
        # target must use its own model default, never a different provider's
        # explicit or saved model ID. The original request stays in receipts;
        # governed constraints still decide whether this fallback may execute.
        if model == "auto" or provider_changed:
            model = None

        attempt_started = time.perf_counter()
        # First provider delta is only observable for native streamed results.
        # It includes provider setup/queueing and is not an isolated load time.
        provider_first_delta_ms: float | None = None
        await task.require_private_evidence_authorization()
        transport_entered = False
        try:
            if task.execution_admission is not None:
                admission = task.execution_admission
                if not isinstance(admission, GovernedToolModelAdmission):
                    raise PermissionError("governed_expression_transport_invalid")
                effective_model = model or endpoint.default_model
                if effective_model == "auto":
                    effective_model = None
                await task.require_remaining_execution_ms()
                if personal is not None:
                    # Vault charges the single original meter immediately before
                    # decryption. Do not reserve the shared transport as well.
                    transport_entered = True
                    if task.token_sink is not None and endpoint.supports_streaming:
                        execution, provider_first_delta_ms = await self._stream_text_transport(
                            task, endpoint, effective_model, attempt_started,
                            admission=admission, personal=personal,
                        )
                    else:
                        execution = await execute_provider_endpoint(
                            endpoint, messages=task.messages, model=effective_model,
                            max_tokens=task.max_tokens, temperature=task.temperature,
                            timeout_ms=task.timeout_ms, personal_model_grant=personal,
                        )
                    await task.require_remaining_execution_ms()
                elif task.response_schema is not None:
                    # Reservation and issuance are owned by the structured
                    # transport; do not reserve a second time here.
                    transport_entered = True
                    execution = await execute_provider_endpoint(
                        endpoint, messages=task.messages, model=effective_model,
                        max_tokens=task.max_tokens, temperature=task.temperature,
                        timeout_ms=task.timeout_ms,
                        local_only=task.local_only,
                        response_schema=task.response_schema, governed_task=task,
                    )
                else:
                    await admission.reserve_transport(
                        endpoint, model=effective_model, max_tokens=task.max_tokens,
                    )
                    async with admission.admitted_execution_deadline():
                        await task.require_remaining_execution_ms()
                        transport_entered = True
                        if task.token_sink is not None and endpoint.supports_streaming:
                            execution, provider_first_delta_ms = await self._stream_text_transport(
                                task, endpoint, effective_model, attempt_started,
                                admission=admission,
                            )
                        else:
                            execution = await execute_provider_endpoint(
                                endpoint, messages=task.messages, model=effective_model,
                                max_tokens=task.max_tokens, temperature=task.temperature,
                                timeout_ms=task.timeout_ms,
                                **({"local_only": True} if task.local_only else {}),
                            )
                        await task.require_remaining_execution_ms()
                if (
                    execution.provider_id != endpoint.provider_id
                    or execution.runtime_engine != endpoint.runtime_engine.value
                    or not isinstance(execution.model, str)
                    or not execution.model.strip()
                    or execution.model.strip().lower() == "auto"
                    or (effective_model is not None and execution.model != effective_model)
                ):
                    raise ProviderExecutionError("inference_execution_provenance_unavailable")
            elif task.token_sink is not None and endpoint.supports_streaming:
                execution, provider_first_delta_ms = await self._stream_text_transport(
                    task, endpoint, model, attempt_started,
                )
            else:
                execution = await execute_provider_endpoint(
                    endpoint,
                    messages=task.messages,
                    model=model,
                    max_tokens=task.max_tokens,
                    temperature=task.temperature,
                    timeout_ms=task.timeout_ms,
                    **({"local_only": True} if task.local_only else {}),
                    **({"response_schema": task.response_schema} if task.response_schema is not None else {}),
                )
            text = execution.text
            actual_provider = execution.provider_id
            actual_model = execution.model
            runtime_engine = execution.runtime_engine or "openai_compatible"
            provider_usage = dict(execution.usage or {})
        except (
            PrivateEvidenceAuthorizationError,
            NativeRetirementUnverified,
            PermissionError,
            ExecutionDeadlineExceeded,
        ):
            raise
        except ModelAdmissionBudgetExhausted:
            raise ExecutionAdmissionRejected("governed_model_execution_budget_exhausted") from None
        except ModelAdmissionDeadlineExceeded:
            raise ExecutionDeadlineExceeded("governed_model_execution_deadline_exhausted") from None
        except Exception as exc:
            if task.execution_admission is not None and not transport_entered:
                # Unexpected local admission errors also fail closed without
                # exposing internal exception text or inventing provider evidence.
                raise ExecutionAdmissionRejected("governed_model_admission_unavailable") from None
            # An upstream exception can contain an authenticated URL,
            # credentials, or response body. Keep only its class and a
            # bounded internal error code in the runtime's public receipt.
            safe_reason = (
                str(exc)
                if isinstance(exc, ProviderExecutionError)
                and str(exc).isascii()
                and len(str(exc)) <= 100
                and all(ch.isalnum() or ch in "._:-" for ch in str(exc))
                else "provider_execution_failed"
            )
            logger.warning(
                "expression_provider_execution_failed reason=%s",
                safe_reason,
                extra={
                    "engine_id": self.engine_id,
                    "provider_id": provider_id,
                    "error_type": type(exc).__name__,
                    "reason": safe_reason,
                },
            )
            return self._failure_result(
                task,
                started,
                safe_reason,
                provider=provider_id,
                requested_provider=requested_provider,
                attempts=[
                    {
                        "provider": provider_id,
                        "model": model or endpoint.default_model,
                        "status": "failed",
                        "error_type": type(exc).__name__,
                        "latency_ms": (time.perf_counter() - attempt_started) * 1000,
                    }
                ],
            )

        has_text = bool(text and text.strip())
        explicit_request = requested_provider.lower() not in {"", "auto"}
        fallback_level = (
            1
            if explicit_request
            and not self._provider_ids_equivalent(
                requested_provider,
                actual_provider,
                registry,
            )
            else 0
        )
        degraded = not has_text or fallback_level > 0
        response_source = (
            "provider_runtime"
            if has_text and fallback_level == 0
            else "fallback_provider_runtime"
            if has_text
            else "model_unavailable"
        )
        degradation_reason = (
            "empty_response"
            if not has_text
            else (
                f"Requested provider {requested_provider} was unavailable; "
                f"{actual_provider} generated the response."
                if fallback_level > 0
                else None
            )
        )
        attempts = [
            {
                "provider": actual_provider,
                "model": actual_model,
                "status": "success" if has_text else "empty",
                "latency_ms": (time.perf_counter() - attempt_started) * 1000,
            }
        ]
        metadata = {
            "requested_provider": requested_provider,
            "requested_model": requested_model,
            "actual_provider": actual_provider,
            "actual_model": actual_model,
            "runtime_engine": runtime_engine,
            "response_source": response_source,
            "fallback_level": fallback_level,
            "degraded_mode": degraded,
            "degradation_type": (
                "provider_fallback"
                if fallback_level > 0
                else "empty_response"
                if not has_text
                else None
            ),
            "degradation_reason": degradation_reason,
            "provider_attempts": attempts,
            "usage": provider_usage,
            "finish_reason": execution.finish_reason,
            "output_truncated": execution.finish_reason == "length",
            "provider_first_delta_ms": provider_first_delta_ms,
        }

        result = ExpressionResult(
            task_id=task.task_id,
            text=text,
            provider=actual_provider,
            model=actual_model,
            engine_id=self.engine_id,
            engine_mode="openai_compatible",
            runtime_engine=runtime_engine,
            response_source=response_source,
            attempts=attempts,
            skipped=[],
            latency_ms=(time.perf_counter() - started) * 1000,
            degraded=degraded,
            degradation_reason=degradation_reason,
            metadata=metadata,
        )
        if (
            task.execution_admission is not None
            and task.response_schema is not None
            and not result.degraded
        ):
            task.execution_admission._bind_structured_expression(task, execution, result)
        return result

    @staticmethod
    async def _stream_text_transport(
        task: ExpressionTask, endpoint: Any, model: str | None,
        attempt_started: float, *,
        admission: GovernedToolModelAdmission | None = None,
        personal: PersonalModelTransportGrant | None = None,
    ) -> tuple[ProviderExecutionResult, float | None]:
        """Consume one admitted SSE attempt using the canonical transport.

        The caller owns admission and the deadline. Never reserve again here.
        Close upstream promptly even if cancellation interrupts token delivery.
        """
        execution = None
        first_delta_ms = None
        async with aclosing(stream_provider_endpoint(
            endpoint, messages=task.messages, model=model,
            max_tokens=task.max_tokens, temperature=task.temperature,
            timeout_ms=task.timeout_ms,
            **({"personal_model_grant": personal} if personal is not None else {}),
            **({"local_only": True} if task.local_only else {}),
        )) as provider_events:
            async for part in provider_events:
                if not ((part.kind == "delta" and part.delta) or part.kind == "complete"):
                    continue
                await task.require_private_evidence_authorization()
                if admission is not None:
                    # Recheck live grant and the already-admitted clock before
                    # publishing any content or accepting terminal evidence.
                    admission._require_scope()
                    if await admission.meter.remaining_admitted_duration_ms() <= 0:
                        raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")
                if part.kind == "delta":
                    if first_delta_ms is None:
                        first_delta_ms = (time.perf_counter() - attempt_started) * 1000.0
                    task.stream_started = True
                    await task.token_sink(part.delta)
                else:
                    execution = part.result
        if execution is None:
            raise ProviderExecutionError("provider_stream_missing_terminal")
        return execution, first_delta_ms

    def _resolve_provider(
        self, task: ExpressionTask, is_cloud: bool, registry: Any
    ) -> str | None:
        """Find the best healthy provider matching the engine category."""
        # The supplied canonical registry owns capability normalization.
        # Keep the endpoint adapter compatible with independent registry
        # substitutes that expose only declared capabilities.
        required_caps = {"chat_completion", "text_generation"} | {
            str(value).strip().lower() for value in task.required_provider_capabilities
        }
        if task.response_schema is not None:
            required_caps.add("structured_output")
        forbidden_caps = {
            str(value).strip().lower() for value in task.forbidden_provider_capabilities
        }

        def matches_capabilities(endpoint: Any) -> bool:
            normalize = getattr(registry, "effective_endpoint_capabilities", None)
            capabilities = (
                normalize(endpoint)
                if callable(normalize)
                else {str(value).strip().lower() for value in endpoint.capabilities}
            )
            return required_caps.issubset(capabilities) and not (
                forbidden_caps & capabilities
            )

        preferred = str(task.preferred_provider or "").strip()

        if preferred and preferred.lower() != "auto":
            preferred_candidates = [preferred]
            canonicalize = getattr(registry, "canonicalize_provider_id", None)
            if callable(canonicalize):
                canonical = canonicalize(preferred)
                if canonical and canonical not in preferred_candidates:
                    preferred_candidates.append(canonical)

            decision = evaluate_provider_policy(preferred)
            if decision.replacement and decision.replacement not in preferred_candidates:
                preferred_candidates.append(decision.replacement)

            for candidate_id in preferred_candidates:
                endpoint = registry.get_provider_endpoint(candidate_id)
                if endpoint is None or not endpoint.enabled:
                    continue
                if not self._matches_engine_locality(endpoint, is_cloud):
                    continue
                if task.local_only and provider_endpoint_requires_external_permission(endpoint):
                    continue
                if not matches_capabilities(endpoint):
                    continue
                status = registry.get_provider_status(candidate_id)
                if not status or status.is_available:
                    return candidate_id

        targets = registry.resolve_capable_targets(
            required_capabilities=required_caps,
            healthy_only=True,
        )
        targets = [
            target
            for target in targets
            if target.enabled
            and target.provider_id != "hermes_proxy"
            and self._matches_engine_locality(target, is_cloud)
            and matches_capabilities(target)
            and (not task.local_only or not provider_endpoint_requires_external_permission(target))
        ]
        return targets[0].provider_id if targets else None

    @staticmethod
    def _matches_engine_locality(endpoint: Any, is_cloud: bool) -> bool:
        if is_cloud:
            return endpoint.kind == EndpointKind.CLOUD_PROVIDER
        return endpoint.kind != EndpointKind.CLOUD_PROVIDER

    @staticmethod
    def _provider_ids_equivalent(
        requested_provider: str,
        actual_provider: str | None,
        registry: Any,
    ) -> bool:
        if not actual_provider:
            return False
        requested = requested_provider.strip()
        actual = actual_provider.strip()
        if requested == actual:
            return True

        canonicalize = getattr(registry, "canonicalize_provider_id", None)
        if callable(canonicalize):
            requested_canonical = canonicalize(requested)
            actual_canonical = canonicalize(actual)
            if requested_canonical and requested_canonical == actual_canonical:
                return True
        return False

    def _failure_result(
        self,
        task: ExpressionTask,
        started: float,
        reason: str,
        provider: str = "unknown",
        requested_provider: str | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> ExpressionResult:
        requested = requested_provider or str(task.preferred_provider or "auto")
        attempt_list = attempts or []
        metadata = {
            "requested_provider": requested,
            "requested_model": task.preferred_model,
            "actual_provider": None,
            "actual_model": None,
            "runtime_engine": None,
            "response_source": "model_unavailable",
            "fallback_level": 99,
            "degraded_mode": True,
            "degradation_type": "fallback_exhausted",
            "degradation_reason": reason,
            "provider_attempts": attempt_list,
        }
        return ExpressionResult(
            task_id=task.task_id,
            text="",
            provider=None,
            model=task.preferred_model,
            engine_id=self.engine_id,
            engine_mode="openai_compatible",
            runtime_engine=None,
            response_source="model_unavailable",
            attempts=attempt_list,
            skipped=[],
            latency_ms=(time.perf_counter() - started) * 1000,
            degraded=True,
            degradation_reason=reason,
            metadata=metadata,
        )
