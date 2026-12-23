from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .circuit_breakers import ExpressionCircuitBreakers
from .contracts import ExpressionResult, ExpressionTask
from .errors import (
    EngineUnavailableError, ExecutionAdmissionRejected, ExecutionDeadlineExceeded,
    PrivateEvidenceAuthorizationError,
)
from .observability import emit_expression_event
from .registry import get_engine
from ai_karen_engine.core.errors.response_validation import validate_response_text
from ai_karen_engine.core.expression.settings import ExpressionSettings, get_expression_settings
from ai_karen_engine.core.logging.events import RoutingEvents
from ..model_runtime.model_qualification_authority import (
    SearchSemanticExtractionUnqualified, require_qualified_search_model,
)
from ..model_runtime.provider_contracts import NativeRetirementUnverified
from ..model_runtime.provider_policy import evaluate_provider_policy

logger = logging.getLogger(__name__)

# Only sources emitted by governed generative engines may complete a chat turn.
# An unavailable/static response can carry nonempty text and a provider label,
# but it is not an observed model generation.
MODEL_GENERATION_RESPONSE_SOURCES = frozenset({
    "provider_runtime",
    "fallback_provider_runtime",
    "openai_compatible_engine",
    "model",
})


def _emit_routing_event(event_name: str, **kwargs: Any) -> None:
    """Emit a routing observability event using structured logging."""
    logger.info("%s %s", event_name, kwargs)


def _explicit_preference(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() != "auto"


class ExpressionGateway:
    """Route expression tasks to configured model engines.

    Conversational generation is provider-agnostic. The gateway selects the
    local or cloud OpenAI-compatible execution surface, while the provider
    registry owns concrete endpoint selection. It never manufactures an
    assistant answer. If every eligible model engine is exhausted, the runtime
    receives ``EngineUnavailableError`` and owns degraded/error handling.
    """

    def __init__(self, settings: ExpressionSettings | None = None):
        # Explicit injection is for trusted composition/tests. The production
        # gateway is long-lived, but its installed configuration is not.
        self._settings_override = settings
        self.circuits = ExpressionCircuitBreakers()

    @property
    def settings(self) -> ExpressionSettings:
        """Read current policy for callers at the existing admission boundary."""
        if self._settings_override is not None:
            return self._settings_override
        return get_expression_settings()

    def availability(self) -> tuple[bool, str | None]:
        """Return operational gateway availability without generating model text.

        Availability here means at least one configured expression engine is
        enabled and not blocked by its circuit breaker. Concrete provider
        registration/credentials remain the provider registry probe's concern.
        """
        settings = self.settings
        if not settings.configuration_available:
            return False, "expression_configuration_unavailable"
        engine_ids: list[str] = []
        active_engine = (
            "local"
            if settings.active_engine == "builtin"
            else settings.active_engine
        )
        if active_engine != "disabled":
            engine_ids.append(active_engine)

        for configured_engine_id in settings.engine_fallback_order:
            if configured_engine_id == "disabled":
                continue
            engine_id = (
                "local" if configured_engine_id == "builtin" else configured_engine_id
            )
            if engine_id not in engine_ids:
                engine_ids.append(engine_id)

        if not engine_ids:
            return False, "No expression engines configured"

        blocked: list[str] = []
        for engine_id in engine_ids[:5]:
            cfg = settings.engines.get(engine_id)
            if not cfg or cfg.enabled is not True:
                blocked.append(f"{engine_id}:disabled")
                continue
            # Availability must honor the same installation-level external
            # execution policy as generate(). Enabled does not mean permitted.
            if engine_id == "cloud" and settings.policies.allow_external_engines is not True:
                blocked.append(f"{engine_id}:external_engines_forbidden")
                continue
            if self.circuits.is_open(f"expression.engine.{engine_id}"):
                blocked.append(f"{engine_id}:circuit_open")
                continue
            return True, None

        reason = ", ".join(blocked) if blocked else "No enabled expression engines"
        return False, reason

    def _event_payload(self, task: ExpressionTask, **extra: Any) -> dict[str, Any]:
        return {
            "correlation_id": task.correlation_id,
            "request_id": task.request_id,
            "response_mode": task.response_mode,
            "capabilities": task.required_capabilities,
            **extra,
        }

    async def generate(self, task: ExpressionTask) -> ExpressionResult:
        try:
            require_qualified_search_model(task=task)
        except SearchSemanticExtractionUnqualified as exc:
            raise ExecutionAdmissionRejected(str(exc)) from None
        if task.response_schema is not None and task.token_sink is not None:
            raise EngineUnavailableError("structured_response_streaming_unsupported")
        if type(task.timeout_ms) is not int or task.timeout_ms <= 0:
            raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")

        # One authoritative monotonic deadline covers authorization, every
        # attempt, fallback, transport and result validation — whether or not
        # a caller also supplies remaining_execution_ms. Rescheduling may only
        # shorten the original task cap, never widen or reset it.
        loop = asyncio.get_running_loop()
        task_deadline = loop.time() + task.timeout_ms / 1000.0
        scope = asyncio.timeout_at(task_deadline)
        try:
            async with scope:
                deadline = task_deadline
                if task.remaining_execution_ms is not None:
                    sampled_at = loop.time()
                    remaining = await task.require_remaining_execution_ms()
                    deadline = min(task_deadline, sampled_at + remaining / 1000.0)
                    scope.reschedule(deadline)
                result = await self._generate(task, deadline=deadline)
                if task.remaining_execution_ms is not None:
                    await task.require_remaining_execution_ms()
                # An engine may catch cancellation and return late. Never
                # convert such a result into a verified model response.
                if scope.expired() or loop.time() >= deadline:
                    raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")
                return result
        except TimeoutError:
            if scope.expired():
                raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration") from None
            raise

    async def _generate(
        self, task: ExpressionTask, *, deadline: float | None = None,
    ) -> ExpressionResult:
        async def require_deadline() -> None:
            if deadline is None:
                return
            loop = asyncio.get_running_loop()
            if loop.time() >= deadline:
                raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")
            if task.remaining_execution_ms is not None:
                await task.require_remaining_execution_ms()
                if loop.time() >= deadline:
                    raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")

        # Pin routing choices for this generation; concurrent requests must
        # never mutate or replace each other's plan between awaited attempts.
        # Mutable external authorization is still re-read below and by the
        # canonical transport admission.
        settings = self.settings
        if not settings.configuration_available:
            raise EngineUnavailableError("expression_configuration_unavailable")
        active_engine = (
            "local" if settings.active_engine == "builtin" else settings.active_engine
        )
        emit_expression_event(
            "expression.task.started",
            self._event_payload(task, engine_id=active_engine),
        )

        _emit_routing_event(
            RoutingEvents.REQUESTED,
            correlation_id=task.correlation_id,
            request_id=task.request_id,
            preferred_provider=task.preferred_provider,
            preferred_model=task.preferred_model,
            response_mode=task.response_mode,
        )

        from ..model_runtime.governed_model_admission import GovernedToolModelAdmission

        personal = (
            task.execution_admission.personal_transport_grant(task)
            if isinstance(task.execution_admission, GovernedToolModelAdmission) else None
        )
        sequence: list[str] = []
        preferred_id = str(task.preferred_provider or "").strip().lower()
        if personal is None and preferred_id and preferred_id != "auto":
            decision = evaluate_provider_policy(
                preferred_id,
                local_enabled=True,
                external_enabled=settings.policies.allow_external_engines,
            )
            target_engine: str | None = None
            if decision.classification == "local_openai_endpoint":
                target_engine = "local"
            elif decision.classification == "cloud_provider":
                target_engine = "cloud"
            elif decision.classification == "deprecated_provider_alias" and decision.replacement:
                replacement = evaluate_provider_policy(
                    decision.replacement,
                    local_enabled=True,
                    external_enabled=settings.policies.allow_external_engines,
                )
                if decision.replacement == "local" or replacement.classification == "local_openai_endpoint":
                    target_engine = "local"
                elif replacement.classification == "cloud_provider":
                    target_engine = "cloud"

            if target_engine:
                sequence.append(target_engine)

        if active_engine not in sequence:
            sequence.append(active_engine)

        for configured_engine_id in settings.engine_fallback_order:
            if configured_engine_id == "disabled":
                continue
            engine_id = "local" if configured_engine_id == "builtin" else configured_engine_id
            if engine_id not in sequence and len(sequence) < 5:
                sequence.append(engine_id)

        # Exact personal authorization is not a preference/fallback hint.
        # No shared provider or local fallback may inherit this billing grant.
        sequence = ["cloud"] if personal is not None else sequence[:5]

        _emit_routing_event(
            RoutingEvents.EVALUATED,
            correlation_id=task.correlation_id,
            request_id=task.request_id,
            sequence=sequence,
            active_engine=active_engine,
            preferred_provider=task.preferred_provider,
        )
        logger.info(
            "Expression gateway sequence: %s (preferred: %s)",
            sequence,
            task.preferred_provider,
        )

        last_error: str | None = None
        skipped_engines: list[dict[str, Any]] = []
        # Monotonic measurements of actual selected engine calls only. This is
        # not provider cold-start time: engines may initialize internally.
        attempt_timings: list[dict[str, Any]] = []
        # A provider may fail and allow another eligible engine only until
        # the first delta has reached the consumer. After that, the response
        # belongs to one model and must end as an explicit incomplete stream.
        task.stream_started = False
        # Legacy host tasks may precharge an initial model call. For them,
        # reserve each additional attempted engine using the existing callback.
        # Governed tasks reserve only at their selected transport boundary.
        # Disabled and circuit-open entries are not actual engine attempts.
        attempted_model_engines = 0

        for level, engine_id in enumerate(sequence):
            await require_deadline()
            # A disabled, circuit-open or ineligible primary engine must not
            # silently turn into an authorized fallback.
            if (task.execution_admission is not None and level > 0
                    and not task.execution_admission.plan.degraded_allowed):
                break
            cfg = settings.engines.get(engine_id)
            logger.debug("Gateway evaluating configured engine %s", engine_id)

            if not cfg or cfg.enabled is not True:
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": "disabled"}
                )
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="disabled",
                )
                continue

            if task.execution_admission is not None and cfg.type != "openai_compatible":
                continue
            if task.response_schema is not None and cfg.type != "openai_compatible":
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": "structured_response_engine_unsupported"}
                )
                continue
            if task.local_only and (engine_id == "cloud" or cfg.type != "openai_compatible"):
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": "private_evidence_local_only"}
                )
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="private_evidence_local_only",
                )
                continue

            # A configured cloud engine is not an external-execution grant.
            # Enforce the separate policy before reserving a model call,
            # instantiating an engine, or transmitting user prompt context.
            current_external_policy = self.settings.policies if engine_id == "cloud" else None
            if engine_id == "cloud" and (
                settings.policies.allow_external_engines is not True
                or current_external_policy.allow_external_engines is not True
            ):
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": "external_engines_forbidden"}
                )
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="external_engines_forbidden",
                )
                emit_expression_event(
                    "expression.engine.policy_rejected",
                    self._event_payload(
                        task,
                        engine_id=engine_id,
                        fallback_level=level,
                        degradation_reason="external_engines_forbidden",
                    ),
                )
                continue

            if personal is None and self.circuits.is_open(f"expression.engine.{engine_id}"):
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": "circuit_open"}
                )
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="circuit_open",
                )
                continue

            # Installation opt-in is necessary but not sufficient when
            # administrator authorization is required. Check the trusted
            # original RuntimePolicy-bound callback immediately before each
            # cloud attempt, including a late fallback. A missing, malformed,
            # or raising callback always denies without another model call.
            if engine_id == "cloud" and (
                settings.policies.require_admin_for_external is not False
                or current_external_policy.require_admin_for_external is not False
            ):
                permission_reason = "external_admin_permission_required"
                try:
                    authorized = (
                        await task.authorize_external_engine_attempt()
                        if task.authorize_external_engine_attempt is not None
                        else False
                    )
                except Exception:
                    authorized = False
                    permission_reason = "external_permission_verification_failed"
                if authorized is not True:
                    skipped_engines.append(
                        {"engine_id": engine_id, "reason": permission_reason}
                    )
                    _emit_routing_event(
                        RoutingEvents.REJECTED,
                        correlation_id=task.correlation_id,
                        request_id=task.request_id,
                        engine_id=engine_id,
                        reason=permission_reason,
                    )
                    emit_expression_event(
                        "expression.engine.policy_rejected",
                        self._event_payload(
                            task,
                            engine_id=engine_id,
                            fallback_level=level,
                            degradation_reason=permission_reason,
                        ),
                    )
                    continue

            try:
                await task.require_private_evidence_authorization()
            except PrivateEvidenceAuthorizationError:
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="attachment_session_denied",
                )
                raise

            if (task.execution_admission is None and attempted_model_engines
                    and task.reserve_additional_model_call is not None):
                try:
                    permitted = await task.reserve_additional_model_call()
                except Exception:
                    # The host callback may include secrets in its exception.
                    # Suppress chaining so diagnostic tracebacks expose only
                    # this bounded, non-sensitive execution failure code.
                    raise EngineUnavailableError("execution_budget_guard_failed") from None
                if permitted is not True:
                    _emit_routing_event(
                        RoutingEvents.REJECTED,
                        correlation_id=task.correlation_id,
                        request_id=task.request_id,
                        engine_id=engine_id,
                        reason="execution_budget_exhausted_max_model_calls",
                    )
                    emit_expression_event(
                        "expression.engine.budget_rejected",
                        self._event_payload(
                            task,
                            engine_id=engine_id,
                            fallback_level=level,
                            degradation_reason="execution_budget_exhausted_max_model_calls",
                        ),
                    )
                    raise EngineUnavailableError(
                        "execution_budget_exhausted_max_model_calls"
                    )
            attempted_model_engines += 1

            _emit_routing_event(
                RoutingEvents.SELECTED,
                correlation_id=task.correlation_id,
                request_id=task.request_id,
                engine_id=engine_id,
                engine_type=cfg.type,
                fallback_level=level,
            )
            emit_expression_event(
                "expression.engine.selected",
                self._event_payload(
                    task,
                    engine_id=engine_id,
                    engine_type=cfg.type,
                    fallback_level=level,
                ),
            )

            engine = get_engine(engine_id, cfg.type)
            original_provider = task.preferred_provider
            original_model = task.preferred_model

            # Resolve a provider/model pair as a unit. An explicit primary
            # request (including intentional provider-only or model-only
            # selection) is never completed using an unrelated saved field.
            # Automatic routing and each fallback choose that engine's pair,
            # not the prior provider's model. Exact personal grants are not
            # a shared configuration preference.
            if personal is None and (
                level > 0 or (
                    not _explicit_preference(original_provider)
                    and not _explicit_preference(original_model)
                )
            ):
                provider = cfg.metadata.get("preferred_provider") if cfg.metadata else None
                model = cfg.metadata.get("preferred_model") if cfg.metadata else None
                if not _explicit_preference(provider):
                    provider = None
                    if engine_id not in {"local", "cloud"}:
                        decision = evaluate_provider_policy(engine_id)
                        if decision.classification not in {
                            "unknown",
                            "removed_internal_provider",
                            "deprecated_provider_alias",
                        }:
                            provider = engine_id
                    # A provider-named legacy engine already identifies its
                    # provider. A generic engine with no provider does not.
                    if provider is None:
                        model = None
                task.preferred_provider = provider
                task.preferred_model = model if _explicit_preference(model) else None

            emit_expression_event(
                "expression.engine.request.started",
                self._event_payload(
                    task,
                    engine_id=engine_id,
                    engine_type=cfg.type,
                    provider=task.preferred_provider,
                    model=task.preferred_model,
                ),
            )

            attempt_started = time.perf_counter()
            attempt_recorded = False
            attempt_outcome = "exception"
            original_timeout_ms = task.timeout_ms
            fallback_possible = (
                level < len(sequence) - 1
                and not (
                    task.execution_admission is not None
                    and not task.execution_admission.plan.degraded_allowed
                )
            )
            try:
                await require_deadline()
                if deadline is not None:
                    remaining_ms = int((deadline - asyncio.get_running_loop().time()) * 1000.0)
                    if remaining_ms <= 0:
                        raise ExecutionDeadlineExceeded("execution_budget_exhausted_duration")
                    task.timeout_ms = min(original_timeout_ms, remaining_ms)
                # Reserve time for an eligible fallback. Without a per-attempt
                # cap the primary provider consumes the whole step budget while
                # awaiting headers, the outer deadline cancels the turn, and no
                # alternative engine can run. The cap is only applied when a
                # later eligible engine exists and degraded execution is allowed.
                attempt_budget_ms = task.timeout_ms
                if fallback_possible:
                    reserve_ms = max(5_000, int(task.timeout_ms * 0.4))
                    attempt_budget_ms = max(1_000, task.timeout_ms - reserve_ms)
                    async with asyncio.timeout(attempt_budget_ms / 1000.0):
                        result = await engine.generate(task)
                else:
                    result = await engine.generate(task)

                await require_deadline()
                # Generated text can contain private user facts or tool evidence.
                # Keep payloads out of runtime logs, even at DEBUG level.

                has_text = bool(result.text and result.text.strip())
                is_valid = validate_response_text(result.text) if has_text else False
                # Treat every engine result as an execution receipt, not as
                # a trusted answer based on its text or provider label alone.
                # A missing model ID, foreign task, or non-generative source
                # must not be promoted into a successful model response.
                has_model_source = (
                    result.task_id == task.task_id
                    and result.engine_id == engine_id
                    and isinstance(result.provider, str)
                    and bool(result.provider.strip())
                    and isinstance(result.model, str)
                    and bool(result.model.strip())
                    and result.response_source in MODEL_GENERATION_RESPONSE_SOURCES
                )

                if has_text and is_valid and has_model_source:
                    if personal is not None and (
                        result.provider != personal.provider_id or result.model != personal.model_id
                        or result.engine_id != "cloud"
                        or type((result.metadata or {}).get("fallback_level")) is not int
                        or (result.metadata or {}).get("fallback_level") != 0
                    ):
                        raise PermissionError("personal_model_execution_receipt_mismatch")
                    # An engine may have selected a different registered
                    # provider within its own execution (for example when
                    # a preferred endpoint is unavailable). Do not overwrite
                    # that observed fallback with the gateway's engine index.
                    internal_level = (result.metadata or {}).get("fallback_level", 0)
                    if (
                        isinstance(internal_level, bool)
                        or not isinstance(internal_level, int)
                        or internal_level < 0
                    ):
                        raise EngineUnavailableError("invalid_provider_fallback_receipt")
                    effective_level = level + internal_level
                    if effective_level > 0:
                        result.degraded = True
                        if not result.degradation_reason:
                            result.degradation_reason = (
                                "model_engine_fallback" if level > 0
                                else "provider_fallback"
                            )
                    # A token-limited answer is usable partial output, not a
                    # normally completed model response or a fallback trigger.
                    if (result.metadata or {}).get("output_truncated") is True:
                        result.degraded = True
                        result.degradation_reason = "output_token_limit"
                    # Never record a verified success after the shared cap,
                    # including an engine that swallowed deadline cancellation.
                    await require_deadline()
                    if personal is None:
                        self.circuits.mark_success(f"expression.engine.{engine_id}")
                    # Provider health is observed by the transport owner.
                    # Engine receipt validation is not another observation.
                    observed_attempt_ms = (time.perf_counter() - attempt_started) * 1000.0
                    attempt_timings.append({
                        "engine_id": engine_id,
                        "fallback_level": level,
                        "duration_ms": observed_attempt_ms,
                        "outcome": "verified_model",
                    })
                    attempt_recorded = True
                    result.metadata = {
                        **(result.metadata or {}),
                        "fallback_level": effective_level,
                        "skipped_engines": skipped_engines,
                        "engine_attempt_timings": list(attempt_timings),
                    }
                    emit_expression_event(
                        "expression.engine.request.completed",
                        self._event_payload(
                            task,
                            engine_id=result.engine_id,
                            engine_type=cfg.type,
                            provider=result.provider,
                            model=result.model,
                            latency_ms=result.latency_ms,
                            gateway_attempt_ms=observed_attempt_ms,
                            degraded=result.degraded,
                            fallback_level=effective_level,
                        ),
                    )
                    return result

                if task.stream_started:
                    raise EngineUnavailableError("partial_provider_stream_unverified")

                if not has_text:
                    reason = result.degradation_reason or "empty_output"
                elif not has_model_source:
                    reason = result.degradation_reason or "non_model_output_rejected"
                else:
                    reason = "invalid_output"

                emit_expression_event(
                    "expression.output.invalid",
                    self._event_payload(
                        task,
                        engine_id=result.engine_id,
                        provider=result.provider,
                        model=result.model,
                        degraded=True,
                        degradation_reason=reason,
                    ),
                )
                if personal is None:
                    self.circuits.mark_failure(
                        f"validation.{result.model or engine_id or 'unknown'}"
                    )
                skipped_engines.append(
                    {"engine_id": engine_id, "reason": reason}
                )
                attempt_outcome = "invalid_output"
                last_error = reason
            except PrivateEvidenceAuthorizationError:
                attempt_outcome = "authorization_denied"
                raise
            except ExecutionDeadlineExceeded:
                attempt_outcome = "deadline_exhausted"
                raise
            except ExecutionAdmissionRejected:
                attempt_outcome = "admission_rejected"
                _emit_routing_event(
                    RoutingEvents.REJECTED,
                    correlation_id=task.correlation_id,
                    request_id=task.request_id,
                    engine_id=engine_id,
                    reason="model_admission_rejected",
                )
                raise
            except NativeRetirementUnverified:
                attempt_outcome = "native_retirement_unverified"
                raise
            except PermissionError:
                attempt_outcome = "authorization_denied"
                raise
            except Exception as exc:
                if personal is None:
                    self.circuits.mark_failure(f"expression.engine.{engine_id}")
                if task.stream_started:
                    # Never append a second model's output after visible text.
                    # This is an unrecoverable turn failure, not a fallback
                    # opportunity or a completed model execution receipt.
                    emit_expression_event(
                        "expression.stream.incomplete",
                        self._event_payload(
                            task, engine_id=engine_id, degraded=True,
                            degradation_reason="partial_provider_stream_unverified",
                        ),
                    )
                    raise EngineUnavailableError(
                        "partial_provider_stream_unverified"
                    ) from exc
                # Log/emit bounded codes, never upstream HTTP exception text
                # that might embed private URLs, headers, or provider content.
                last_error = (
                    str(exc)
                    if isinstance(exc, EngineUnavailableError)
                    and str(exc).isascii()
                    and len(str(exc)) <= 100
                    and all(c.isalnum() or c in "._:-" for c in str(exc))
                    else type(exc).__name__
                )
                emit_expression_event(
                    "expression.engine.request.failed",
                    self._event_payload(
                        task,
                        engine_id=engine_id,
                        engine_type=cfg.type,
                        degraded=True,
                        degradation_reason=last_error,
                    ),
                )
                skipped_engines.append(
                    {
                        "engine_id": engine_id,
                        "reason": "exception",
                        "error": last_error,
                    }
                )
            finally:
                task.timeout_ms = original_timeout_ms
                if not attempt_recorded:
                    observed_attempt_ms = (time.perf_counter() - attempt_started) * 1000.0
                    attempt_timings.append({
                        "engine_id": engine_id,
                        "fallback_level": level,
                        "duration_ms": observed_attempt_ms,
                        "outcome": attempt_outcome,
                    })
                    emit_expression_event(
                        "expression.engine.attempt.observed",
                        self._event_payload(
                            task,
                            engine_id=engine_id,
                            fallback_level=level,
                            gateway_attempt_ms=observed_attempt_ms,
                            outcome=attempt_outcome,
                        ),
                    )
                task.preferred_provider = original_provider
                task.preferred_model = original_model

            if not cfg.fallback_eligible and level == 0:
                break

        emit_expression_event(
            "expression.engines.exhausted",
            self._event_payload(
                task,
                skipped_engines=skipped_engines,
                degradation_reason=last_error or "all_model_engines_failed",
            ),
        )
        raise EngineUnavailableError(
            "No model engine produced a valid response: "
            f"{last_error or 'all_model_engines_failed'}"
        )
