"""
Canonical extension execution service.

This is the ONLY invocation path for extensions.

Execution must verify:
  1. capability resolved to extension
  2. correct version
  3. extension enabled
  4. healthy enough to execute
  5. requested capability declared
  6. extension is in AuthorizedExecutionPlan.allowed_plugins
  7. permission requirements satisfied
  8. RBAC satisfied
  9. tenant scope satisfied
  10. input schema valid
  11. ActionExecutionGate approves side effects
  12. budget available
  13. implementation resolves successfully
  14. timeout enforced
  15. output schema valid
  16. audit event emitted
  17. provenance and trust metadata attached
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from copy import deepcopy
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional

from ai_karen_engine.core.runtime.contracts import (
    ActionExecutionGate,
    AuthorizedExecutionPlan,
)
from ai_karen_engine.extensions.contracts import (
    CapabilityInvocationRequest,
    DataClassification,
    ExecutionIsolationMode,
    ExtensionCapability,
    ExtensionExecutionContext,
    ExtensionExecutionRequest,
    ExtensionExecutionResult,
    ExtensionLifecycleState,
    ExtensionManifest,
    ResponseSource,
    ResultTrust,
    TrustTier,
)
from ai_karen_engine.extensions.errors import (
    ExtensionError,
    ExtensionNotFoundError,
    ExtensionNotRegisteredError,
    ExtensionDisabledError,
    ExtensionPermissionError,
    ExtensionTimeoutError,
    ExtensionExecutionEngineError,
)
from ai_karen_engine.extensions.permission_validator import (
    get_permission_validator,
    validate_plugin_permissions,
)

logger = logging.getLogger("kari.extensions.executor")


class ExtensionExecutionService:
    """Canonical extension execution service.

    Never calls plugins directly without passing through the full gate chain.
    """

    def __init__(
        self,
        registry: Any = None,
        lifecycle: Any = None,
        schema_validator: Any = None,
        audit_sink: Optional[Callable[[Dict[str, Any]], None]] = None,
        policy_resolver: Optional[Any] = None,
        capability_resolver: Optional[Any] = None,
    ):
        self._registry = registry
        self._lifecycle = lifecycle
        self._schema_validator = schema_validator or _DefaultSchemaValidator()
        self._audit_sink = audit_sink
        self._policy_resolver = policy_resolver
        self._capability_resolver = capability_resolver
        self._active: Dict[str, asyncio.Task] = {}

    async def execute_capability(
        self,
        request: CapabilityInvocationRequest,
        authorized_plan: Optional[AuthorizedExecutionPlan] = None,
    ) -> ExtensionExecutionResult:
        """Execute a capability request through full governance.

        This is the capability-first path. Extensions are resolved by runtime.
        """
        start = time.perf_counter()
        execution_id = str(uuid.uuid4())
        plan = authorized_plan or request.authorized_plan

        if self._capability_resolver is None:
            raise ExtensionError(
                "Capability resolver not configured",
                error_code="missing_resolver",
            )

        if plan is not None and not isinstance(plan, AuthorizedExecutionPlan):
            return self._fail_capability(
                request,
                start,
                execution_id,
                "authorized_plan_invalid",
                "Capability execution requires a typed AuthorizedExecutionPlan",
            )

        try:
            resolved = await self._capability_resolver.resolve(request, plan)
        except Exception as exc:
            return self._fail_capability(
                request,
                start,
                execution_id,
                "resolution_failed",
                str(exc),
            )

        ext_request = self._convert_to_ext_request(request, resolved, plan)
        result = await self.execute(ext_request)
        self._enrich_result_with_provenance(result, resolved)
        return result

    def _convert_to_ext_request(
        self,
        request: CapabilityInvocationRequest,
        resolved: Any,
        authorized_plan: Optional[AuthorizedExecutionPlan],
    ) -> ExtensionExecutionRequest:
        """Convert capability invocation to extension execution request."""
        return ExtensionExecutionRequest(
            plugin_id=resolved.extension_id,
            capability=request.capability_id,
            payload=request.payload,
            context=request.context,
            authorized_plan=authorized_plan,
        )

    def _enrich_result_with_provenance(
        self,
        result: ExtensionExecutionResult,
        resolved: Any,
    ) -> None:
        """Add provenance metadata from resolved capability."""
        # The actual registered manifest is the trust authority. A capability
        # resolver must never promote an untrusted handler to first-party.
        if hasattr(resolved, "capability"):
            capability = resolved.capability
            result.result_trust = getattr(capability, "result_trust", ResultTrust.UNTRUSTED_EXTERNAL)
            result.data_classification = getattr(capability, "data_classification", DataClassification.PUBLIC)

    async def admit(
        self, request: ExtensionExecutionRequest, *, validate_payload: bool = False,
    ) -> ExtensionExecutionResult:
        """Run canonical authorization without executing the plugin handler."""
        return await self.execute(
            request, admission_only=True, validate_admission_payload=validate_payload,
        )

    async def execute(
        self, request: ExtensionExecutionRequest, *,
        admission_only: bool = False, validate_admission_payload: bool = False,
    ) -> ExtensionExecutionResult:
        """Execute or admit an extension through the same governance gates."""
        start = time.perf_counter()
        plugin_id = request.plugin_id
        capability = request.capability
        execution_id = str(uuid.uuid4())

        try:
            registration = self._get_registration(plugin_id)
        except ExtensionError as exc:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                exc.error_code,
                str(exc),
                TrustTier.UNTRUSTED,
                ResultTrust.UNVERIFIED,
                DataClassification.PUBLIC,
            )

        manifest = registration.manifest
        context = request.context
        capability_obj = self._get_capability(manifest, capability)

        if capability_obj is not None:
            result_trust = getattr(capability_obj, "result_trust", ResultTrust.UNTRUSTED_EXTERNAL)
            data_classification = getattr(capability_obj, "data_classification", DataClassification.PUBLIC)
            trust_tier = getattr(manifest, "trust_tier", TrustTier.UNTRUSTED)
        else:
            result_trust = ResultTrust.UNTRUSTED_EXTERNAL
            data_classification = DataClassification.PUBLIC
            trust_tier = getattr(manifest, "trust_tier", TrustTier.UNTRUSTED)

        plan = request.authorized_plan
        if not isinstance(plan, AuthorizedExecutionPlan):
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "authorized_plan_required",
                "Extension execution requires a typed AuthorizedExecutionPlan",
                trust_tier,
                result_trust,
                data_classification,
            )

        admitted_content_payload: dict[str, Any] | None = None
        try:
            runtime_authority = context.runtime_authority(plugin_id)
            standalone_search = context.standalone_search_authority(plugin_id)
            if plugin_id == "intelligent-search" and not admission_only and runtime_authority is None:
                raise PermissionError("extension_runtime_authority_invalid")
            if standalone_search is not None and (admission_only or capability != "execute"):
                raise PermissionError("extension_runtime_authority_invalid")
            runtime_content = plugin_id == "content-intelligence" and (
                runtime_authority is not None or bool(plan.resource_scope)
                or bool(context.resource_scope)
            )
            if runtime_content:
                from ai_karen_engine.extensions.content_intelligence_sources import (
                    validate_runtime_content_payload,
                )
                if (
                    admission_only or capability != "execute"
                    or runtime_authority is None or runtime_authority[0] is not plan
                ):
                    raise PermissionError("extension_runtime_authority_invalid")
                request = replace(request, payload=deepcopy(request.payload))
                validate_runtime_content_payload(context, plan, request.payload)
                admitted_content_payload = deepcopy(request.payload)
            elif runtime_authority is not None and (
                plugin_id != "intelligent-search" or runtime_authority[0] is not plan
            ):
                raise PermissionError("extension_runtime_authority_invalid")
        except (PermissionError, ValueError, TypeError):
            return self._fail_with_provenance(
                request, start, execution_id,
                "extension_runtime_authority_invalid",
                "Extension runtime authority is invalid",
                trust_tier, result_trust, data_classification,
            )

        if not context.policy_decision_id or context.policy_decision_id != plan.policy_decision_id:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "policy_decision_mismatch",
                "Execution context policy decision does not match AuthorizedExecutionPlan",
                trust_tier,
                result_trust,
                data_classification,
            )

        if not plan.matches_execution_scope(
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            session_id=context.session_id,
            policy_decision_id=context.policy_decision_id,
        ):
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "authorized_scope_mismatch",
                "Execution identity scope does not match AuthorizedExecutionPlan",
                trust_tier,
                result_trust,
                data_classification,
            )

        if plugin_id not in plan.allowed_plugins:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "not_authorized",
                f"Plugin '{plugin_id}' not in AuthorizedExecutionPlan.allowed_plugins",
                trust_tier,
                result_trust,
                data_classification,
            )

        if not await ActionExecutionGate.authorize(plan, plugin_id):
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "action_gate_denied",
                f"ActionExecutionGate denied plugin '{plugin_id}'",
                trust_tier,
                result_trust,
                data_classification,
            )

        if registration.state != ExtensionLifecycleState.ENABLED:
            error = ExtensionDisabledError(plugin_id)
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                error.error_code,
                str(error),
                trust_tier,
                result_trust,
                data_classification,
            )

        health = self._get_health(plugin_id)
        if health == "unavailable":
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "unavailable",
                f"Extension '{plugin_id}' is unavailable",
                trust_tier,
                result_trust,
                data_classification,
            )

        declared_cap_ids = {cap.id for cap in manifest.capabilities}
        if capability not in declared_cap_ids:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "invalid_capability",
                f"Capability '{capability}' not declared by '{plugin_id}'",
                trust_tier,
                result_trust,
                data_classification,
            )

        permission_plan = self._permission_plan_view(plan)
        permission_summary = validate_plugin_permissions(
            manifest,
            capability_obj,
            context,
            permission_plan,
        )
        if not permission_summary["valid"]:
            denied_permissions = [
                check["permission_id"]
                for check in permission_summary["checks"]
                if check["result"] == "denied"
            ]
            error = ExtensionPermissionError(plugin_id, denied_permissions)
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                error.error_code,
                str(error),
                trust_tier,
                result_trust,
                data_classification,
            )

        rbac_ok = self._check_rbac(manifest, context, capability_obj)
        if not rbac_ok:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "rbac_denied",
                f"RBAC denied for '{plugin_id}'",
                trust_tier,
                result_trust,
                data_classification,
            )

        tenant_ok = self._check_tenant(manifest, context)
        if not tenant_ok:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "tenant_denied",
                f"Tenant access denied for '{plugin_id}'",
                trust_tier,
                result_trust,
                data_classification,
            )

        # Probe-only admission can omit future invocation inputs. A trusted
        # host-operation scope instead supplies and validates its actual input.
        input_errors = (
            [] if admission_only and not validate_admission_payload else
            self._schema_validator.validate_input(manifest, request.payload, capability_obj)
        )
        if input_errors:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "invalid_input",
                "Extension input failed schema validation",
                trust_tier,
                result_trust,
                data_classification,
            )

        if not self._check_budget(context):
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "budget_exhausted",
                "Execution budget exhausted",
                trust_tier,
                result_trust,
                data_classification,
            )

        # The current canonical handler runner invokes Python in this process.
        # Requested sandbox/subprocess/container labels do not create isolation.
        # Fail closed before resolving or importing code from an untrusted origin.
        isolation_mode = getattr(
            manifest, "isolation_mode", ExecutionIsolationMode.IN_PROCESS
        )
        if (
            trust_tier not in (TrustTier.FIRST_PARTY, TrustTier.BUILTIN_TRUSTED)
            or isolation_mode != ExecutionIsolationMode.IN_PROCESS
        ):
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "isolation_unavailable",
                "The plugin runtime cannot safely execute this trust tier or isolation mode",
                trust_tier,
                result_trust,
                data_classification,
            )

        handler = self._resolve_handler(registration)
        if handler is None:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "handler_missing",
                f"No executable handler for '{plugin_id}'",
                trust_tier,
                result_trust,
                data_classification,
            )

        if admission_only:
            latency_ms = (time.perf_counter() - start) * 1000.0
            self._audit(
                plugin_id=plugin_id,
                plugin_version=manifest.version,
                capability=capability,
                status="admitted",
                latency_ms=latency_ms,
                error_code=None,
                side_effects=[],
                permission_set=self._get_required_permissions(manifest, capability_obj),
                user_id=context.user_id,
                tenant_id=context.tenant_id,
                correlation_id=context.correlation_id,
                policy_decision_id=context.policy_decision_id,
                trust_tier=trust_tier,
                result_trust=result_trust,
                data_classification=data_classification,
            )
            return ExtensionExecutionResult(
                request_id=context.request_id,
                plugin_id=plugin_id,
                plugin_version=manifest.version,
                capability=capability,
                source=ResponseSource.UNAVAILABLE,
                payload=None,
                latency_ms=latency_ms,
                status="admitted",
                permission_set=list(self._get_required_permissions(manifest, capability_obj)),
                correlation_id=context.correlation_id,
                policy_decision_id=context.policy_decision_id,
                execution_id=execution_id,
                trust_tier=trust_tier,
                result_trust=result_trust,
                data_classification=data_classification,
            )

        if runtime_content:
            try:
                from ai_karen_engine.extensions.content_intelligence_sources import (
                    revalidate_runtime_content_session,
                    validate_runtime_content_payload,
                )
                await revalidate_runtime_content_session(context, plan)
                validate_runtime_content_payload(context, plan, request.payload)
            except (PermissionError, ValueError, TypeError, TimeoutError):
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "extension_runtime_authority_invalid",
                    "Content execution authority or evidence changed",
                    trust_tier, result_trust, data_classification,
                )
            if runtime_authority is None or not await runtime_authority[1].reserve_tool_call():
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "budget_exhausted", "Execution budget exhausted",
                    trust_tier, result_trust, data_classification,
                )

        timeout_ms = self._get_timeout(request, manifest, capability_obj)
        if standalone_search is not None:
            try:
                context.standalone_search_authority(
                    plugin_id, payload=request.payload, transition="claimed",
                )
            except PermissionError:
                return self._fail_with_provenance(
                    request, start, execution_id, "extension_runtime_authority_invalid",
                    "Standalone search grant is invalid or already used",
                    trust_tier, result_trust, data_classification,
                )
            if not await standalone_search[1].reserve_tool_call():
                return self._fail_with_provenance(
                    request, start, execution_id, "budget_exhausted", "Execution budget exhausted",
                    trust_tier, result_trust, data_classification,
                )
        if runtime_authority is not None:
            try:
                remaining_ms = await self._remaining_runtime_duration_ms(
                    context, plugin_id, runtime_authority,
                )
            except PermissionError:
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "extension_runtime_authority_invalid",
                    "Extension runtime authority changed",
                    trust_tier, result_trust, data_classification,
                )
            if remaining_ms <= 0:
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "budget_exhausted",
                    "Original execution deadline exhausted",
                    trust_tier, result_trust, data_classification,
                )
            timeout_ms = min(timeout_ms, remaining_ms)
        try:
            raw_result = await asyncio.wait_for(
                self._invoke(handler, request), timeout=timeout_ms / 1000.0
            )
            if admitted_content_payload is not None:
                # Detach handler-owned output before schema checks or session awaits.
                raw_result = deepcopy(raw_result)
        except asyncio.TimeoutError:
            error = ExtensionTimeoutError(plugin_id, timeout_ms)
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                error.error_code,
                str(error),
                trust_tier,
                result_trust,
                data_classification,
            )
        except ExtensionError as exc:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                exc.error_code,
                "Extension handler failed",
                trust_tier,
                result_trust,
                data_classification,
            )
        except Exception:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "execution_error",
                "Extension handler failed",
                trust_tier,
                result_trust,
                data_classification,
            )

        output_errors = self._schema_validator.validate_output(manifest, raw_result, capability_obj)
        if output_errors:
            return self._fail_with_provenance(
                request,
                start,
                execution_id,
                "invalid_output",
                "Extension output failed schema validation",
                trust_tier,
                result_trust,
                data_classification,
            )

        if runtime_content:
            try:
                from ai_karen_engine.extensions.content_intelligence_sources import (
                    revalidate_runtime_content_session,
                    validate_runtime_content_payload,
                )
                await revalidate_runtime_content_session(context, plan)
                validate_runtime_content_payload(context, plan, request.payload)
            except (PermissionError, ValueError, TypeError, TimeoutError):
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "extension_runtime_authority_invalid",
                    "Content execution authority or evidence changed",
                    trust_tier, result_trust, data_classification,
                )

        if admitted_content_payload is not None:
            try:
                from ai_karen_engine.extensions.content_intelligence_sources import (
                    validate_runtime_content_output,
                )
                if request.payload != admitted_content_payload:
                    raise RuntimeError("content_source_input_changed")
                raw_result = validate_runtime_content_output(
                    raw_result, admitted_payload=admitted_content_payload,
                )
            except (RuntimeError, ValueError, TypeError):
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "invalid_output", "Content execution output failed lineage validation",
                    trust_tier, result_trust, data_classification,
                )

        # A cancellation-resistant handler can return after wait_for's deadline.
        # Recheck the original grant and clock before publishing any success.
        if runtime_authority is not None:
            try:
                remaining_ms = await self._remaining_runtime_duration_ms(
                    context, plugin_id, runtime_authority,
                )
            except PermissionError:
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "extension_runtime_authority_invalid",
                    "Extension runtime authority changed",
                    trust_tier, result_trust, data_classification,
                )
            if remaining_ms <= 0:
                return self._fail_with_provenance(
                    request, start, execution_id,
                    "budget_exhausted",
                    "Original execution deadline exhausted",
                    trust_tier, result_trust, data_classification,
                )

        latency_ms = (time.perf_counter() - start) * 1000.0

        self._audit(
            plugin_id=plugin_id,
            plugin_version=manifest.version,
            capability=capability,
            status="success",
            latency_ms=latency_ms,
            error_code=None,
            side_effects=self._infer_side_effects(manifest, capability_obj),
            permission_set=self._get_required_permissions(manifest, capability_obj),
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            correlation_id=context.correlation_id,
            policy_decision_id=context.policy_decision_id,
            trust_tier=trust_tier,
            result_trust=result_trust,
            data_classification=data_classification,
        )

        return ExtensionExecutionResult(
            request_id=request.context.request_id,
            plugin_id=plugin_id,
            plugin_version=manifest.version,
            capability=capability,
            source=ResponseSource.PLUGIN,
            payload=raw_result,
            latency_ms=latency_ms,
            status="success",
            side_effects=self._infer_side_effects(manifest, capability_obj),
            permission_set=list(self._get_required_permissions(manifest, capability_obj)),
            correlation_id=context.correlation_id,
            policy_decision_id=context.policy_decision_id,
            execution_id=execution_id,
            trust_tier=trust_tier,
            result_trust=result_trust,
            data_classification=data_classification,
            backend=manifest.metadata.get("backend"),
            backend_version=manifest.metadata.get("backend_version"),
        )

    @staticmethod
    def _permission_plan_view(plan: AuthorizedExecutionPlan) -> Dict[str, Any]:
        """Expose only authorization fields required by the legacy permission validator."""
        return {
            "policy_decision_id": plan.policy_decision_id,
            "allowed_capabilities": list(plan.allowed_capabilities),
            "allowed_tools": list(plan.allowed_tools),
            "allowed_plugins": list(plan.allowed_plugins),
            "allowed_agents": list(plan.allowed_agents),
            "resource_scope": dict(plan.resource_scope),
            "approval_requirements": list(plan.approval_requirements),
        }

    def _get_capability(self, manifest: ExtensionManifest, capability_id: str) -> Optional[ExtensionCapability]:
        """Get the capability object from manifest."""
        for cap in manifest.capabilities:
            if cap.id == capability_id:
                return cap
        return None

    def _get_required_permissions(self, manifest: ExtensionManifest, capability: Optional[ExtensionCapability]) -> List[str]:
        """Get required permissions preferring capability-level over manifest-level."""
        if capability and capability.required_permissions:
            return capability.required_permissions
        return manifest.required_permissions

    @staticmethod
    async def _remaining_runtime_duration_ms(
        context: ExtensionExecutionContext, plugin_id: str,
        authority: tuple[Any, Any],
    ) -> int:
        """Read the already-admitted clock without renewing it or reserving again."""
        remaining = await authority[1].remaining_admitted_duration_ms()
        current = context.runtime_authority(plugin_id)
        if current is None or current[0] is not authority[0] or current[1] is not authority[1]:
            raise PermissionError("extension_runtime_authority_invalid")
        return max(0, int(remaining))

    def _get_timeout(self, request: ExtensionExecutionRequest, manifest: ExtensionManifest, capability: Optional[ExtensionCapability]) -> int:
        """Get timeout preferring request override over capability and manifest defaults."""
        if request.timeout_override_ms:
            return request.timeout_override_ms
        if capability and hasattr(capability, "retry_policy"):
            return capability.retry_policy.get("timeout_ms", manifest.timeout_ms)
        return manifest.timeout_ms

    def _fail_with_provenance(
        self,
        request: ExtensionExecutionRequest,
        start: float,
        execution_id: str,
        error_code: str,
        detail: str,
        trust_tier: TrustTier,
        result_trust: ResultTrust,
        data_classification: DataClassification,
    ) -> ExtensionExecutionResult:
        """Create failure result with provenance metadata."""
        latency_ms = (time.perf_counter() - start) * 1000.0
        self._audit(
            plugin_id=request.plugin_id,
            plugin_version="unknown",
            capability=request.capability,
            status="failed",
            latency_ms=latency_ms,
            error_code=error_code,
            side_effects=[],
            user_id=request.context.user_id,
            tenant_id=request.context.tenant_id,
            correlation_id=request.context.correlation_id,
            policy_decision_id=request.context.policy_decision_id,
            trust_tier=trust_tier,
            result_trust=result_trust,
            data_classification=data_classification,
            detail=detail,
        )
        return ExtensionExecutionResult(
            request_id=request.context.request_id,
            plugin_id=request.plugin_id,
            plugin_version="unknown",
            capability=request.capability,
            source=ResponseSource.UNAVAILABLE,
            payload=None,
            latency_ms=latency_ms,
            status="failed",
            error_code=error_code,
            error_detail=detail,
            correlation_id=request.context.correlation_id,
            policy_decision_id=request.context.policy_decision_id,
            execution_id=execution_id,
            trust_tier=trust_tier,
            result_trust=result_trust,
            data_classification=data_classification,
        )

    def _fail_capability(
        self,
        request: CapabilityInvocationRequest,
        start: float,
        execution_id: str,
        error_code: str,
        detail: str,
    ) -> ExtensionExecutionResult:
        """Create failure result for capability resolution errors."""
        latency_ms = (time.perf_counter() - start) * 1000.0
        self._audit(
            plugin_id="unknown",
            plugin_version="unknown",
            capability=request.capability_id,
            status="failed",
            latency_ms=latency_ms,
            error_code=error_code,
            side_effects=[],
            user_id=request.context.user_id,
            tenant_id=request.context.tenant_id,
            correlation_id=request.context.correlation_id,
            policy_decision_id=request.context.policy_decision_id,
            trust_tier=TrustTier.UNTRUSTED,
            result_trust=ResultTrust.UNVERIFIED,
            data_classification=DataClassification.PUBLIC,
            detail=detail,
        )
        return ExtensionExecutionResult(
            request_id=request.context.request_id,
            plugin_id="unknown",
            plugin_version="unknown",
            capability=request.capability_id,
            source=ResponseSource.UNAVAILABLE,
            payload=None,
            latency_ms=latency_ms,
            status="failed",
            error_code=error_code,
            error_detail=detail,
            correlation_id=request.context.correlation_id,
            policy_decision_id=request.context.policy_decision_id,
            execution_id=execution_id,
            trust_tier=TrustTier.UNTRUSTED,
            result_trust=ResultTrust.UNVERIFIED,
            data_classification=DataClassification.PUBLIC,
        )

    def _get_registration(self, plugin_id: str):
        if self._registry is None:
            raise ExtensionNotFoundError(plugin_id)
        registration = self._registry.get(plugin_id)
        if registration is None:
            raise ExtensionNotFoundError(plugin_id)
        return registration

    def _get_health(self, plugin_id: str) -> str:
        if self._lifecycle is not None:
            record = self._lifecycle.get_health(plugin_id)
            if record is not None:
                if hasattr(record, "health"):
                    return record.health.value if hasattr(record.health, "value") else str(record.health)
                return record
        return "unknown"

    async def _check_permissions(self, manifest: ExtensionManifest, context: ExtensionExecutionContext, authorized_plan: AuthorizedExecutionPlan, capability: Optional[ExtensionCapability]) -> List[str]:
        missing: List[str] = []
        granted = set(authorized_plan.allowed_capabilities)
        required_perms = self._get_required_permissions(manifest, capability)
        for perm in required_perms:
            if perm not in granted:
                missing.append(perm)
        return missing

    def _check_rbac(self, manifest: ExtensionManifest, context: ExtensionExecutionContext, capability: Optional[ExtensionCapability]) -> bool:
        user_roles = context.audit_context.get("user_roles", [])
        required_roles = capability.required_roles if capability else manifest.required_roles
        if not required_roles:
            return True
        return bool(set(required_roles) & set(user_roles))

    def _check_tenant(self, manifest: ExtensionManifest, context: ExtensionExecutionContext) -> bool:
        if manifest.tenant_scope == "global":
            return False
        if manifest.tenant_scope == "single":
            return bool(context.tenant_id)
        if manifest.tenant_scope == "multi":
            return context.tenant_id in manifest.allowed_tenant_ids
        return False

    def _check_budget(self, context: ExtensionExecutionContext) -> bool:
        budget = context.budget or {}
        return not budget.get("exhausted", False)

    def _resolve_handler(self, registration: Any) -> Optional[Any]:
        instance = registration.instance
        if instance is None:
            return None
        if hasattr(instance, "execute"):
            return instance.execute
        if hasattr(instance, "run"):
            return instance.run
        return None

    async def _invoke(self, handler: Any, request: ExtensionExecutionRequest) -> Any:
        if asyncio.iscoroutinefunction(handler):
            return await handler(request.payload, request.context)
        return handler(request.payload, request.context)

    def _infer_side_effects(self, manifest: ExtensionManifest, capability: Optional[ExtensionCapability]) -> List[str]:
        effects: List[str] = []
        if manifest.requires_network or (capability and getattr(capability, "requires_network", False)):
            effects.append("network")
        if manifest.requires_filesystem or (capability and getattr(capability, "requires_filesystem", False)):
            effects.append("filesystem")
        if manifest.requires_credentials or (capability and getattr(capability, "requires_credentials", False)):
            effects.append("credentials")
        if manifest.requires_external_api:
            effects.append("external_api")

        side_effect_level = getattr(capability, "side_effect_level", None) if capability else manifest.side_effect_level
        if side_effect_level == "write":
            effects.append("write")
        elif side_effect_level == "external":
            effects.extend(["write", "external"])

        return effects

    def _audit(self, **kwargs: Any) -> None:
        if self._audit_sink:
            try:
                self._audit_sink(kwargs)
            except Exception as exc:
                logger.warning("Audit sink failed: %s", exc)
        logger.info(
            "extension_audit plugin_id=%s plugin_version=%s capability=%s status=%s error_code=%s latency_ms=%s side_effects=%s user_id=%s tenant_id=%s correlation_id=%s policy_decision_id=%s trust_tier=%s result_trust=%s detail=%s",
            kwargs.get("plugin_id"),
            kwargs.get("plugin_version"),
            kwargs.get("capability"),
            kwargs.get("status"),
            kwargs.get("error_code"),
            kwargs.get("latency_ms"),
            kwargs.get("side_effects"),
            kwargs.get("user_id"),
            kwargs.get("tenant_id"),
            kwargs.get("correlation_id"),
            kwargs.get("policy_decision_id"),
            kwargs.get("trust_tier"),
            kwargs.get("result_trust"),
            kwargs.get("detail"),
        )


class _DefaultSchemaValidator:
    def validate_input(self, manifest: ExtensionManifest, payload: Dict[str, Any], capability: Optional[ExtensionCapability] = None) -> List[str]:
        schema = None
        if capability and capability.input_schema:
            schema = capability.input_schema
        elif manifest.input_schema:
            schema = manifest.input_schema

        if not schema:
            return []
        return self._validate(payload, schema, "input")

    def validate_output(self, manifest: ExtensionManifest, payload: Any, capability: Optional[ExtensionCapability] = None) -> List[str]:
        schema = None
        if capability and capability.output_schema:
            schema = capability.output_schema
        elif manifest.output_schema:
            schema = manifest.output_schema

        if not schema:
            return []
        return self._validate(payload if isinstance(payload, dict) else {"value": payload}, schema, "output")

    def _validate(self, payload: Dict[str, Any], schema: Dict[str, Any], direction: str) -> List[str]:
        errors: List[str] = []
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        allow_additional = schema.get("additionalProperties", True)

        for field_name in required:
            if field_name not in payload:
                errors.append(f"Missing required {direction} field: {field_name}")

        for key in payload:
            if key not in properties:
                if not allow_additional:
                    errors.append(f"Unexpected {direction} field: {key}")
                continue
            field_schema = properties[key]
            value = payload[key]
            expected_type = field_schema.get("type")
            if expected_type:
                type_map: Dict[str, type | tuple[type, ...]] = {
                    "string": str,
                    "integer": int,
                    "number": (int, float),
                    "boolean": bool,
                    "array": list,
                    "object": dict,
                }
                expected = type_map.get(expected_type)
                if expected and not isinstance(value, expected):
                    errors.append(f"Field '{key}' must be {expected_type}, got {type(value).__name__}")

        return errors


__all__ = ["ExtensionExecutionService"]