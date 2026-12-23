"""Core-owned request admission for model, tool and embedding transports.

This is a validation/charging contract, never a grant issuer. A trusted runtime
must supply the original authenticated ChatExecutionContext, RuntimePolicy
AuthorizedExecutionPlan and the exact original ExecutionBudgetMeter. SDKs,
prompts and facade dictionaries cannot issue permission or reset a budget.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from ai_karen_engine.core.model_runtime.provider_contracts import (
    NativeRetirementUnverified, ProviderNotAvailable,
)
from ai_karen_engine.core.model_runtime.provider_endpoint import ProviderEndpoint, ProviderEndpointType
from ai_karen_engine.core.model_runtime.provider_execution import (
    PersonalModelTransportGrant, ProviderExecutionResult, StructuredTransportCompletion,
    encode_structured_transport_inputs, provider_endpoint_requires_external_permission,
)
from ai_karen_engine.core.model_runtime.runtime_engine import (
    EndpointKind, EndpointProtocol, Locality, RuntimeEngine,
)


if TYPE_CHECKING:
    from ai_karen_engine.core.expression.contracts import ExpressionResult, ExpressionTask


_T = TypeVar("_T")


class ModelAdmissionBudgetExhausted(RuntimeError):
    """The original meter refused a reservation; not provider evidence."""


class ModelAdmissionDeadlineExceeded(ProviderNotAvailable):
    """The original execution deadline expired; not a provider timeout."""


@dataclass(frozen=True, slots=True, repr=False)
class GovernedToolModelAdmission:
    """One source of truth for SDK and Core model-attempt scope and reservations."""

    plan: Any
    meter: Any
    user_id: str
    tenant_id: str
    session_id: str | None
    policy_decision_id: str
    request_id: str
    correlation_id: str
    authenticated_context: Any = None
    # Only the canonical structured transport publishes completion evidence.
    # These request-local slots are excluded from init, repr and equality.
    _structured_transport_active: bool = field(
        default=False, init=False, repr=False, compare=False,
    )
    _structured_transport_completion: StructuredTransportCompletion | None = field(
        default=None, init=False, repr=False, compare=False,
    )

    _structured_expression_result: ExpressionResult | None = field(
        default=None, init=False, repr=False, compare=False,
    )
    _structured_completion_consumed: bool = field(
        default=False, init=False, repr=False, compare=False,
    )
    _structured_completion_verified: bool = field(
        default=False, init=False, repr=False, compare=False,
    )

    @property
    def structured_transport_completion(self) -> StructuredTransportCompletion | None:
        return self._structured_transport_completion

    def _matches_structured_expression(
        self, task: ExpressionTask, result: ExpressionResult,
    ) -> bool:
        from ai_karen_engine.core.expression.contracts import ExpressionResult, ExpressionTask

        receipt = self._structured_transport_completion
        if not (
            type(receipt) is StructuredTransportCompletion
            and type(task) is ExpressionTask
            and type(result) is ExpressionResult
            and receipt.admission is self
            and task.execution_admission is self
            and receipt.task is task
            and receipt.task_id == task.task_id == result.task_id
            and receipt.request_id == task.request_id == self.request_id
            and receipt.correlation_id == task.correlation_id == self.correlation_id
            and receipt.policy_decision_id == self.policy_decision_id
            and type(receipt.result) is ProviderExecutionResult
            and receipt.result.provider_id == receipt.endpoint.provider_id == result.provider
            and receipt.result.model == result.model
            and isinstance(result.model, str) and bool(result.model)
            and receipt.result.runtime_engine == receipt.endpoint.runtime_engine.value == result.runtime_engine
            and receipt.result.finish_reason == "stop"
            and result.response_source == "provider_runtime"
            and result.degraded is False
            and type(result.metadata) is dict
            and type(result.metadata.get("fallback_level")) is int
            and result.metadata["fallback_level"] == 0
            and result.metadata.get("finish_reason") == "stop"
            and result.metadata.get("output_truncated") is False
            and type(result.text) is str and result.text == receipt.result.text
        ):
            return False
        try:
            self._require_scope()
            input_digest = hashlib.sha256(
                encode_structured_transport_inputs(task, result.model).encode("utf-8")
            ).hexdigest()
            output_digest = hashlib.sha256(result.text.encode("utf-8")).hexdigest()
        except (PermissionError, TypeError, ValueError, RecursionError):
            return False
        return receipt.input_sha256 == input_digest and receipt.output_sha256 == output_digest

    def _bind_structured_expression(
        self, task: ExpressionTask, transport_result: ProviderExecutionResult,
        result: ExpressionResult,
    ) -> None:
        """Bind the canonical engine's exact projection, not matching metadata."""
        receipt = self._structured_transport_completion
        if not (
            receipt is not None
            and receipt.result is transport_result
            and self._structured_expression_result is None
            and not self._structured_completion_consumed
            and self._matches_structured_expression(task, result)
        ):
            raise PermissionError("governed_structured_expression_unverified")
        object.__setattr__(self, "_structured_expression_result", result)

    def consume_structured_completion(
        self, task: ExpressionTask, result: ExpressionResult,
    ) -> StructuredTransportCompletion | None:
        """Consume once on the original request, without an await or new grant.

        A copied admission cannot own the task. A failed verification on the
        exact bound result is terminal too; do not allow mutation and retry.
        The caller must enforce the original execution deadline before use.
        """
        if (
            task.execution_admission is not self
            or self._structured_completion_consumed
            or self._structured_expression_result is not result
            or self._structured_transport_completion is None
            or self._structured_transport_completion.admission is not self
        ):
            return None
        object.__setattr__(self, "_structured_completion_consumed", True)
        if not self._matches_structured_expression(task, result):
            return None
        object.__setattr__(self, "_structured_completion_verified", True)
        return self._structured_transport_completion

    def verifies_consumed_structured_completion(
        self, completion: StructuredTransportCompletion, result: ExpressionResult,
    ) -> bool:
        """Inspect successful consumption; never grant another inference."""
        return (
            self._structured_completion_consumed
            and self._structured_completion_verified
            and type(completion) is StructuredTransportCompletion
            and completion.admission is self
            and self._structured_transport_completion is completion
            and self._structured_expression_result is result
            and self._matches_structured_expression(completion.task, result)
        )

    def _require_scope(self, *, external: bool = False) -> None:
        from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
        from ai_karen_engine.core.runtime.contracts import (
            AuthorizedExecutionPlan,
            ExecutionBudgetMeter,
        )

        context = self.authenticated_context
        valid = (
            isinstance(self.plan, AuthorizedExecutionPlan)
            and isinstance(self.meter, ExecutionBudgetMeter)
            and isinstance(context, ChatExecutionContext)
            and bool(self.plan.policy_decision_id)
            and self.plan.policy_decision_id == self.policy_decision_id
            and self.meter.budget is self.plan.budget
            and context.is_runtime_model_plan_authorized(self.plan, self.meter)
            and bool(self.user_id)
            and bool(self.tenant_id)
            and bool(self.request_id)
            and bool(self.correlation_id)
            and context.user_id == self.user_id
            and context.tenant_id == self.tenant_id
            and context.session_id == self.session_id
            and context.request_id == self.request_id
            and context.correlation_id == self.correlation_id
            and self.plan.matches_execution_scope(
                user_id=self.user_id,
                tenant_id=self.tenant_id,
                session_id=self.session_id,
                policy_decision_id=self.policy_decision_id,
            )
        )
        if not valid:
            raise PermissionError(
                "governed_external_model_execution_denied"
                if external else "governed_model_scope_or_budget_invalid"
            )
        try:
            context.require_authenticated_user()
        except (PermissionError, ValueError, TypeError) as exc:
            raise PermissionError(
                "governed_external_model_execution_denied"
                if external else "governed_model_scope_or_budget_invalid"
            ) from exc

    def personal_transport_grant(self, task: ExpressionTask) -> PersonalModelTransportGrant | None:
        """Project an existing exact personal plan; never issue or reserve again."""
        from uuid import UUID
        from ai_karen_engine.core.expression.contracts import ExpressionTask
        from ai_karen_engine.core.runtime.contracts import ExecutionTopology

        constraints = self.plan.provider_constraints
        capabilities = self.plan.allowed_capabilities
        has_claim = isinstance(constraints, dict) and "personal_model_credential" in constraints
        has_capability = isinstance(capabilities, (list, tuple, set)) and "model.personal_key.execute" in capabilities
        if not has_claim and not has_capability:
            return None
        denial = "personal_model_transport_denied"
        self._require_scope(external=True)
        if not (
            has_claim and has_capability and type(task) is ExpressionTask
            and task.execution_admission is self
            and self.authenticated_context.original_runtime_model_plan(self.meter) is self.plan
            and task.request_id == self.request_id and task.correlation_id == self.correlation_id
            and self.plan.topology is ExecutionTopology.DIRECT
            and self.plan.degraded_allowed is False
            and task.kind == "chat" and task.response_mode == "text"
            and not task.local_only and task.response_schema is None
            and not task.required_provider_capabilities and not task.forbidden_provider_capabilities
            and not self.plan.allowed_tools and not self.plan.allowed_plugins
            and not self.plan.allowed_agents and not self.plan.reasoning_modes
        ):
            raise PermissionError(denial)
        claim = constraints["personal_model_credential"]
        if (
            not isinstance(claim, dict)
            or set(claim) != {"provider_id", "model_id", "credential_id"}
            or claim["provider_id"] != task.preferred_provider
            or claim["model_id"] != task.preferred_model
            or not isinstance(claim["credential_id"], str)
            or not isinstance(claim["provider_id"], str)
            or not isinstance(claim["model_id"], str)
        ):
            raise PermissionError(denial)
        try:
            credential = UUID(claim["credential_id"])
            if credential.int == 0 or str(credential) != claim["credential_id"]:
                raise ValueError("invalid credential")
        except (TypeError, ValueError, AttributeError):
            raise PermissionError(denial) from None
        return PersonalModelTransportGrant(
            context=self.authenticated_context, plan=self.plan, meter=self.meter,
            credential_id=credential, provider_id=claim["provider_id"], model_id=claim["model_id"],
        )

    def _require_provider_constraints(
        self, provider_id: str, model: str | None, *, external: bool,
    ) -> None:
        """The same policy allow/deny lists govern chat and local embeddings."""
        constraints = self.plan.provider_constraints
        if not isinstance(constraints, dict):
            raise PermissionError("governed_model_provider_constraints_invalid")
        # A personal authorization must not reserve a shared provider, SDK,
        # native model or embedding attempt, even for the same provider ID.
        # Only the exact Vault/transport path may charge this credential plan.
        if (
            "personal_model_credential" in constraints
            or "model.personal_key.execute" in self.plan.allowed_capabilities
        ):
            raise PermissionError("personal_model_shared_transport_denied")
        required = constraints.get("provider")
        eligible = constraints.get("eligible_providers")
        forbidden = constraints.get("forbidden_providers")
        allowed_providers = constraints.get("allowed_providers")
        if required and required != provider_id:
            raise PermissionError("governed_model_provider_not_authorized")
        if eligible is not None:
            if not isinstance(eligible, (list, tuple, set)) or not all(
                isinstance(item, str) and item for item in eligible
            ):
                raise PermissionError("governed_model_provider_constraints_invalid")
            if eligible and provider_id not in eligible:
                raise PermissionError("governed_model_provider_not_authorized")
        if allowed_providers is not None:
            if not isinstance(allowed_providers, (list, tuple, set)) or not all(
                isinstance(item, str) and item for item in allowed_providers
            ):
                raise PermissionError("governed_model_provider_constraints_invalid")
            if allowed_providers and provider_id not in allowed_providers:
                raise PermissionError("governed_model_provider_not_authorized")
        if forbidden is not None:
            if not isinstance(forbidden, (list, tuple, set)) or not all(
                isinstance(item, str) and item for item in forbidden
            ):
                raise PermissionError("governed_model_provider_constraints_invalid")
            if provider_id in forbidden:
                raise PermissionError("governed_model_provider_not_authorized")
        if external and (
            constraints.get("local_only") is True
            or constraints.get("external_allowed") is False
        ):
            raise PermissionError("governed_external_model_execution_denied")
        expected = constraints.get("model")
        allowed = constraints.get("allowed_models")
        # A server-selected 'auto' model cannot satisfy an explicit policy
        # model/allowlist restriction before the actual model is known. Deny
        # before reserving quota or executing any provider transport.
        if (expected or allowed is not None) and (
            not isinstance(model, str)
            or not model.strip()
            or model.strip().lower() == "auto"
        ):
            raise PermissionError("governed_model_identity_not_authorized")
        if model is not None:
            if expected and expected != model:
                raise PermissionError("governed_model_identity_not_authorized")
            if allowed is not None:
                if (
                    not isinstance(allowed, (list, tuple, set))
                    or not all(isinstance(item, str) and item for item in allowed)
                    or model not in allowed
                ):
                    raise PermissionError("governed_model_identity_not_authorized")

    def _require_constraints(
        self, endpoint: ProviderEndpoint, model: str | None, *, external: bool,
    ) -> None:
        if not isinstance(endpoint, ProviderEndpoint) or not endpoint.enabled:
            raise PermissionError("governed_model_endpoint_not_eligible")
        self._require_provider_constraints(
            endpoint.provider_id, model, external=external,
        )

    async def reserve_transport(
        self, endpoint: ProviderEndpoint, *, model: str | None = None, max_tokens: int,
    ) -> None:
        """Reserve the HTTP attempt and its output cap, not evidence of dispatch."""
        if type(max_tokens) is not int or max_tokens <= 0:
            raise PermissionError("governed_model_output_token_limit_invalid")
        if not isinstance(endpoint, ProviderEndpoint):
            raise PermissionError("governed_model_endpoint_not_eligible")
        external = provider_endpoint_requires_external_permission(endpoint)
        self._require_scope(external=external)
        self._require_constraints(endpoint, model, external=external)
        if external:
            from ai_karen_engine.core.expression.settings import get_expression_settings
            from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer
            if not RuntimePolicyEnforcer.authorize_external_provider_execution(
                context=self.authenticated_context,
                plan=self.plan,
                expression_policies=get_expression_settings().policies,
                provider_id=endpoint.provider_id,
            ):
                raise PermissionError("governed_external_model_execution_denied")
        if not await self.meter.reserve_model_execution(
            external=external, output_token_limit=max_tokens,
        ):
            raise ModelAdmissionBudgetExhausted("governed_model_execution_budget_exhausted")

    @asynccontextmanager
    async def admitted_execution_deadline(self) -> AsyncIterator[float]:
        """Fence already-reserved async work by the original meter deadline.

        Call only after the existing atomic reservation. This is neither
        another grant nor another reservation, and never resets the clock.
        Scope expiry is local cancellation, not proof of remote cessation.
        """
        self._require_scope()
        loop = asyncio.get_running_loop()
        sampled_at = loop.time()
        remaining = await self.meter.remaining_admitted_duration_ms()
        deadline = sampled_at + remaining / 1000.0
        if remaining <= 0 or loop.time() >= deadline:
            raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")
        scope = asyncio.timeout_at(deadline)
        try:
            async with scope:
                yield deadline
                # A transport can suppress cancellation and return late.
                # Do not project its result into a successful SDK receipt.
                self._require_scope()
                remaining = await self.meter.remaining_admitted_duration_ms()
                if scope.expired() or remaining <= 0 or loop.time() >= deadline:
                    raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")
        except TimeoutError:
            if scope.expired():
                raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted") from None
            raise

    async def run_admitted_blocking(
        self, function: Callable[[Callable[[], None]], _T], /,
    ) -> _T:
        """Own a synchronous native call until its local worker returns.

        The caller must already have reserved this exact operation. A deadline
        or caller cancellation suppresses the result, not the running thread.
        Never abandon an executor future or claim remote/device cessation.
        """
        return await self._run_owned_blocking(function)

    async def _run_owned_blocking(
        self, function: Callable[[Callable[[], None]], _T], /,
    ) -> _T:
        """Shared worker owner; callers establish admission before entering."""
        async with self.admitted_execution_deadline() as deadline:
            loop = asyncio.get_running_loop()
            context = copy_context()
            stopped = threading.Event()

            def checkpoint() -> None:
                if stopped.is_set():
                    raise ProviderNotAvailable("governed_model_execution_cancelled")
                if loop.time() >= deadline:
                    raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")

            def invoke() -> _T:
                # A queued worker and each cooperative native stage share
                # the same cancellation signal and original deadline.
                checkpoint()
                return context.run(function, checkpoint)

            worker = loop.run_in_executor(None, invoke)
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                stopped.set()
                # Repeated cancellation must not detach the native call.
                # Keep ownership while it retires, even beyond the deadline.
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not worker.cancelled():
                    failure = worker.exception()
                    if isinstance(failure, NativeRetirementUnverified):
                        # Never replace uncertain device cessation with a
                        # confirmed caller cancellation or deadline outcome.
                        raise failure
                raise

    async def run_admitted_preparation(
        self, function: Callable[[Callable[[], None]], _T], /,
    ) -> _T:
        """Own non-inference preparation on the original authorized deadline.

        The trusted Runtime caller must validate the concrete target before
        loading it. This path does not authorize or charge model inference.
        """
        self._require_scope()
        if not await self.meter.check_duration():
            raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")
        return await self._run_owned_blocking(function)

    async def run_native_attempt_sequence(
        self,
        endpoint: ProviderEndpoint,
        *,
        model: str,
        function: Callable[[Callable[[], None], Callable[[], None]], _T],
        on_reserved: Callable[[], None] | None = None,
    ) -> _T:
        """Own a native sequence whose trusted worker reserves every attempt.

        The worker must call reserve_attempt immediately before each native
        dispatch. Reservations execute on the original event loop and meter,
        not a new thread-local loop. The callback is valid only inside this
        worker invocation; it is not a grant or a reusable transport receipt.
        Preparation and cancellation before an attempt do not charge quota.
        A successful reservation is never refunded, including on failure.
        """
        self.require_native_generation(endpoint, model=model)
        if not await self.meter.check_duration():
            raise ModelAdmissionDeadlineExceeded("governed_model_execution_deadline_exhausted")
        loop = asyncio.get_running_loop()

        def invoke(checkpoint: Callable[[], None]) -> _T:
            owner = threading.get_ident()
            active = True

            async def reserve_on_owner() -> None:
                checkpoint()
                await self.reserve_native_generation(endpoint, model=model)
                if on_reserved is not None:
                    on_reserved()
                checkpoint()

            def reserve_attempt() -> None:
                if not active or threading.get_ident() != owner:
                    raise RuntimeError("governed_native_attempt_worker_scope_invalid")
                checkpoint()
                # Do not abandon this future: a cancellation racing a
                # reservation must still leave its actual charge observable.
                reservation = asyncio.run_coroutine_threadsafe(reserve_on_owner(), loop)
                reservation.result()
                checkpoint()

            try:
                return function(checkpoint, reserve_attempt)
            finally:
                active = False

        return await self._run_owned_blocking(invoke)

    def require_native_generation(self, endpoint: ProviderEndpoint, *, model: str) -> None:
        """Validate only the canonical in-process Transformers endpoint.

        Native execution has no HTTP destination. Do not relax the HTTP
        classifier for an absent URL, or allow a mislabeled remote endpoint
        to borrow this local reservation path.
        """
        self._require_scope()
        if (
            not isinstance(endpoint, ProviderEndpoint)
            or endpoint.provider_id != "builtin_transformers"
            or endpoint.endpoint_type is not ProviderEndpointType.BUILTIN_TRANSFORMERS
            or endpoint.protocol is not EndpointProtocol.NATIVE
            or endpoint.runtime_engine is not RuntimeEngine.TRANSFORMERS
            or endpoint.kind is not EndpointKind.LOCAL_ENDPOINT
            or endpoint.locality is not Locality.LOCAL
            or endpoint.builtin is not True
            or endpoint.enabled is not True
            or endpoint.base_url is not None
        ):
            raise PermissionError("governed_native_endpoint_not_eligible")
        if (
            not isinstance(model, str)
            or not model.strip()
            or model.strip().lower() == "auto"
        ):
            raise PermissionError("governed_model_identity_not_authorized")
        self._require_constraints(endpoint, model, external=False)

    async def reserve_native_generation(self, endpoint: ProviderEndpoint, *, model: str) -> None:
        """Revalidate and atomically charge the original meter at dispatch."""
        self.require_native_generation(endpoint, model=model)
        if not await self.meter.reserve_model_execution(external=False):
            raise ModelAdmissionBudgetExhausted("governed_model_execution_budget_exhausted")

    async def reserve_local_embedding(self, *, model: str) -> None:
        """Charge a real local embedding attempt, never a synthetic fallback."""
        self._require_scope()
        if not isinstance(model, str) or not model or model == "auto":
            raise PermissionError("governed_embedding_model_identity_required")
        # The built-in local encoder uses the same provider allow/deny policy.
        self._require_provider_constraints(
            "builtin_transformers", model, external=False,
        )
        if not await self.meter.reserve_model_execution(external=False):
            raise ModelAdmissionBudgetExhausted("governed_model_execution_budget_exhausted")
