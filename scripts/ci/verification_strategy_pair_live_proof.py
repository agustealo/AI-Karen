"""KCOG-01C1B2B2: real, independently authorized response execution proof.

Run ONLY inside the ephemeral production Ollama CI container, after the
authenticated Settings -> installed-model live proof. This deliberately
exercises the existing RuntimePolicy -> ChatRuntime -> ExpressionGateway and
ReasoningExecutor paths. No user-facing route or experiment selector is added.

The proof establishes operational execution, NOT answer correctness, live
consumer readiness, a viable unselected candidate, randomized overlap, or
off-policy evaluation eligibility. Nothing is written to a learning policy.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Iterator

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
from ai_karen_engine.core.expression.gateway import MODEL_GENERATION_RESPONSE_SOURCES
from ai_karen_engine.core.runtime.chat_runtime import get_chat_runtime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.contracts import (
    AuthorizedExecutionPlan,
    ExecutionBudgetMeter,
    ExecutionTopology,
    ResponseProvenance,
    ResponseSource,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    RiskLevel,
)
from ai_karen_engine.core.runtime.policy import (
    PolicyEvaluationRequest,
)


class LiveStrategyProofError(RuntimeError):
    """A required observed, authorized execution receipt is absent."""


@dataclass(frozen=True)
class MeasuredPath:
    action: str
    policy_decision_id: str
    correlation_id: str
    provider: str
    model: str
    model_calls: int
    reasoning_steps: int
    duration_ms: float
    reasoning_status: str
    stream_execution_path: bool

    def public_result(self) -> dict[str, Any]:
        # Do not emit prompt text, identity, correlation/policy IDs, tokens,
        # raw provider payloads or conversation content into CI logs.
        return {
            "action": self.action,
            "model_calls": self.model_calls,
            "reasoning_steps": self.reasoning_steps,
            "reasoning_status": self.reasoning_status,
            "stream_execution_path": self.stream_execution_path,
            "duration_ms": round(self.duration_ms, 2),
        }


def require_authorized_execution(
    policy: Any,
    *,
    expected_action: str,
    context: ChatExecutionContext,
) -> AuthorizedExecutionPlan:
    """Reject a denied, drifted, cross-tenant or capability-widened plan."""
    modes = ["verification"] if expected_action == "verify_then_respond" else []
    topology = (
        ExecutionTopology.REASONING if modes else ExecutionTopology.DIRECT
    )
    expected = (
        isinstance(policy.allowed, bool) and policy.allowed
        and not policy.requires_human_gate
        and policy.risk_level in {"low", "medium"}
        and not policy.denied_reasoning_modes
        and policy.allowed_reasoning_modes == modes
        and policy.runtime_constraints.get("authorized_user_id") == context.user_id
        and policy.runtime_constraints.get("authorized_tenant_id") == context.tenant_id
        and policy.runtime_constraints.get("authorized_session_id") == context.session_id
        and policy.runtime_constraints.get("correlation_id") == context.correlation_id
        and isinstance(policy.decision_id, str) and bool(policy.decision_id)
        and isinstance(policy.policy_version, str) and bool(policy.policy_version)
    )
    if not expected:
        raise LiveStrategyProofError("policy_scope_or_reasoning_authorization_denied")

    plan = policy.to_authorized_plan()
    if not (
        isinstance(plan, AuthorizedExecutionPlan)
        and plan.policy_decision_id == policy.decision_id
        and plan.topology == topology
        and plan.reasoning_modes == modes
        and plan.matches_execution_scope(
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            session_id=context.session_id,
            policy_decision_id=policy.decision_id,
        )
        and plan.budget.max_model_calls == 2
        and plan.budget.max_reasoning_steps >= 2
        and plan.budget.max_duration_ms > 0
        and plan.budget.max_output_tokens > 0
        and not plan.allowed_tools
        and not plan.allowed_plugins
        and not plan.allowed_agents
        and not plan.approval_requirements
    ):
        raise LiveStrategyProofError("canonical_execution_plan_not_equivalent")
    return plan


def require_gateway_receipt(
    *,
    metadata: dict[str, Any],
    text: str,
    decision: ExecutionDecision,
    request: ChatExecutionRequest,
    meter: ExecutionBudgetMeter,
    expected_model: str,
    verification: bool,
) -> None:
    """Require real provider-owned provenance, never strategy guesses."""
    provenance = metadata.get("provenance")
    source = metadata.get("response_source")
    provider = metadata.get("actual_provider")
    model = metadata.get("actual_model")
    if not isinstance(text, str) or not text.strip():
        raise LiveStrategyProofError("gateway_response_missing")
    if (
        not isinstance(provenance, ResponseProvenance)
        or provenance.response_source != ResponseSource.MODEL
    ):
        raise LiveStrategyProofError("gateway_provenance_unverified")
    if (
        provenance.decision_id != decision.policy_decision_id
        or provenance.correlation_id != request.context.correlation_id
    ):
        raise LiveStrategyProofError("gateway_policy_or_correlation_mismatch")
    if provider not in {"ollama", "ollama-local"}:
        raise LiveStrategyProofError("gateway_provider_unexpected")
    if (
        model != expected_model
        or request.preferred_model != expected_model
        or request.preferred_provider not in {"ollama", "ollama-local"}
    ):
        raise LiveStrategyProofError("gateway_selected_model_mismatch")
    if provenance.provider != provider or provenance.model != model:
        raise LiveStrategyProofError("gateway_provenance_identity_mismatch")
    if source not in (MODEL_GENERATION_RESPONSE_SOURCES - {"fallback_provider_runtime"}):
        raise LiveStrategyProofError("gateway_response_source_unverified")
    if (
        metadata.get("fallback_level") != 0
        or metadata.get("degraded_mode") is not False
        or metadata.get("used_fallback") is True
        or metadata.get("generation_error") is True
        or provenance.fallback_level != 0
        or bool(provenance.degradation_reason)
    ):
        raise LiveStrategyProofError("gateway_degraded_or_fallback")
    if meter.model_calls != (2 if verification else 1) or meter.exhausted:
        raise LiveStrategyProofError("gateway_model_budget_mismatch")
    if verification:
        if metadata.get("premise_assessment_status") != "supported":
            raise LiveStrategyProofError("premise_assessment_delivery_unverified")
        if not (
            metadata.get("reasoning_generation_mode")
            == "model_after_authorized_reasoning"
            and metadata.get("reasoning_activation") == "core_defaults"
            and metadata.get("reasoning_status")
            in {"success", "completed", "partial", "abstained"}
            and isinstance(metadata.get("reasoning_id"), str)
            and bool(metadata["reasoning_id"])
            and metadata.get("reasoning_model_calls") == 0
            and isinstance(metadata.get("reasoning_steps"), int)
            and not isinstance(metadata["reasoning_steps"], bool)
            and metadata["reasoning_steps"] >= 1
            and metadata.get("reasoning_model_attribution_status")
            == "not_executed"
            and metadata.get("verification_strategy_executed") is True
            and "verification" in (metadata.get("reasoning_modes") or [])
            and meter.reasoning_steps >= 1
            and meter.reasoning_steps <= decision.max_steps
        ):
            raise LiveStrategyProofError("verifier_execution_receipt_missing")
    elif meter.reasoning_steps:
        raise LiveStrategyProofError("direct_path_executed_unrequested_reasoning")


# Versioned synthetic CI inventory, not a production qualification registry.
SEMANTIC_CALIBRATION_VERSION = "premise_calibration_v2"
SEMANTIC_CALIBRATION_CASES = (
    ("direct_support", "All A are B. X is A.", "X is B.", "supported"),
    ("explicit_conflict", "X is B.", "X is not B.", "contradicted"),
    ("missing_information", "X is A.", "X is B.", "insufficient_evidence"),
    ("chain_support", "All A are B. All B are C. X is A.", "X is C.", "supported"),
    ("chain_conflict", "All A are B. No B is C. X is A.", "X is C.", "contradicted"),
    ("reverse_inference", "All A are B. X is B.", "X is A.", "insufficient_evidence"),
    ("quantity_support", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The box contains exactly two tokens.", "supported"),
    ("quantity_conflict", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The box contains exactly five tokens.", "contradicted"),
    ("quantity_unknown", "The sealed box contains exactly four tokens. Two tokens are removed and none are added.", "The remaining tokens are blue.", "insufficient_evidence"),
    ("conditional_support", "If the switch is on, the lamp glows. The switch is on.", "The lamp glows.", "supported"),
    ("conditional_conflict", "If the switch is on, the lamp glows. The switch is on.", "The lamp does not glow.", "contradicted"),
    ("conditional_unknown", "If the switch is on, the lamp glows. The lamp glows.", "The switch is on.", "insufficient_evidence"),
)


@contextmanager
def _observe_inference_deadline(
    stage: str, meter: ExecutionBudgetMeter, *, case_id: str | None = None,
) -> Iterator[None]:
    """Preserve fixed-stage timing evidence without changing execution budgets."""
    started = time.perf_counter()
    try:
        yield
    except ExecutionDeadlineExceeded:
        print(json.dumps({"inference_deadline_diagnostics": {
            "stage": stage,
            "case_id": case_id if case_id in {case[0] for case in SEMANTIC_CALIBRATION_CASES} else None,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "model_calls": meter.model_calls,
            "meter_exhausted": meter.exhausted,
            "error_type": "ExecutionDeadlineExceeded",
        }}, sort_keys=True), file=sys.stderr)
        raise LiveStrategyProofError(f"{stage}:execution_deadline_exceeded") from None


def semantic_calibration_inventory_sha256() -> str:
    """Commit the version, order, entire case text and expected labels."""
    encoded = json.dumps(
        {"version": SEMANTIC_CALIBRATION_VERSION, "cases": SEMANTIC_CALIBRATION_CASES},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def semantic_calibration_summary(
    observations: list[tuple[str, str, int, bool]],
    provider_observations: list[tuple[str, str, int, bool]],
) -> dict[str, Any]:
    """Bounded diagnostics, never a substitute for the strict acceptance gate."""
    expected = {case[0]: case[3] for case in SEMANTIC_CALIBRATION_CASES}

    def report(rows: list[tuple[str, str, int, bool]]) -> dict[str, Any]:
        counts = {label: 0 for label in ("supported", "contradicted", "insufficient_evidence")}
        occurrences: dict[str, int] = {}
        for case_id, _, _, _ in rows:
            occurrences[case_id] = occurrences.get(case_id, 0) + 1
        for case_id, label, calls, exhausted in rows:
            if (
                case_id in expected and occurrences[case_id] == 1
                and label == expected[case_id]
                and type(calls) is int and calls == 1 and exhausted is False
            ):
                counts[label] += 1
        # Report exact coverage independently of label correctness. A duplicate
        # cannot earn credit even if its first observation was correct.
        missing = sum(case_id not in occurrences for case_id in expected)
        duplicates = sum(count - 1 for count in occurrences.values())
        unknown = sum(count for case_id, count in occurrences.items() if case_id not in expected)
        return {
            "correct": sum(counts.values()),
            "correct_by_label": counts,
            "observed": len(rows),
            "missing_cases": missing,
            "duplicate_observations": duplicates,
            "unknown_observations": unknown,
            "exact_coverage": missing == duplicates == unknown == 0,
        }

    return {
        "version": SEMANTIC_CALIBRATION_VERSION,
        "inventory_sha256": semantic_calibration_inventory_sha256(),
        "case_count": len(SEMANTIC_CALIBRATION_CASES),
        "provider": report(provider_observations),
        "effective": report(observations),
    }


def require_semantic_calibration(observations: list[tuple[str, str, int, bool]]) -> None:
    """Require exact case coverage, correct labels and observed single-call budgets."""
    expected = {case[0]: case[3] for case in SEMANTIC_CALIBRATION_CASES}
    seen: set[str] = set()
    for case_id, label, calls, exhausted in observations:
        if (
            case_id not in expected or case_id in seen
            or label != expected[case_id]
            or type(calls) is not int or calls != 1
            or exhausted is not False
        ):
            raise LiveStrategyProofError("semantic_calibration_failed")
        seen.add(case_id)
    if seen != set(expected):
        raise LiveStrategyProofError("semantic_calibration_failed")


def _require_inventory_manifest(inventory, model: str) -> str:
    matches = [row.manifest_sha256 for row in inventory.observations if row.model_id == model]
    if len(matches) != 1 or not (
        type(matches[0]) is str and len(matches[0]) == 64
        and all(ch in "0123456789abcdef" for ch in matches[0])
    ):
        raise LiveStrategyProofError("calibration_revision_unverified")
    return matches[0]


def require_calibration_revision(registry, before, after, *, endpoint, model: str) -> str:
    """Require fresh, exact-model inventory bracketing, not weight attestation."""
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        BoundOllamaRevisionInventory,
    )
    if not (
        type(before) is BoundOllamaRevisionInventory
        and type(after) is BoundOllamaRevisionInventory
        and before.fence.source == after.fence.source == "installed"
        and before.fence.endpoint == after.fence.endpoint == endpoint
        and before.fence.registration is after.fence.registration
        and before.fence.wire_base_url == after.fence.wire_base_url
        and before.fence.inventory_url == after.fence.inventory_url
        and before.observed_monotonic <= after.observed_monotonic
        and before.is_current(registry)
        and after.is_current(registry)
    ):
        raise LiveStrategyProofError("calibration_revision_unverified")
    digest = _require_inventory_manifest(before, model)
    if digest != _require_inventory_manifest(after, model):
        raise LiveStrategyProofError("calibration_revision_unverified")
    return digest


def require_calibration_running_revision(
    registry, before, after, running, *, endpoint, model: str, completion,
) -> str:
    """Corroborate the loaded manifest at the exact observed wire registration.

    A later /ps read cannot attest the weights used by an individual request.
    This gate must never be treated as executing-revision or qualification proof.
    """
    from ai_karen_engine.core.model_runtime.ollama_model_inventory import BoundOllamaRevisionInventory
    from ai_karen_engine.core.model_runtime.provider_execution import StructuredTransportCompletion

    manifest = require_calibration_revision(registry, before, after, endpoint=endpoint, model=model)
    if not (
        type(completion) is StructuredTransportCompletion
        and completion.endpoint == endpoint
        and completion.result.provider_id == endpoint.provider_id
        and completion.result.model == model
        and completion.result.finish_reason == "stop"
        and type(running) is BoundOllamaRevisionInventory
        and running.fence.source == "running"
        and running.fence.endpoint == endpoint
        and before.fence.registration is completion.wire_registration is running.fence.registration
        and before.fence.wire_base_url == completion.wire_base_url == running.fence.wire_base_url
        and completion.wire_started_monotonic is not None
        and completion.wire_completed_monotonic is not None
        and before.observed_monotonic <= completion.wire_started_monotonic
            <= completion.wire_completed_monotonic <= after.observed_monotonic
            <= running.observed_monotonic
        and running.is_current(registry)
        and _require_inventory_manifest(running, model) == manifest
    ):
        raise LiveStrategyProofError("calibration_revision_unverified")
    return manifest


async def _prepare_execution(
    runtime, enforcer, principal, *, user_id: str, tenant_id: str,
    session: str, action: str, statement: str, provider: str, model: str, stream: bool,
    prior_turn: str | None = None,
):
    """Issue the same scoped execution authority for each isolated CI arm."""
    context = ChatExecutionContext(
        user_id=user_id,
        tenant_id=tenant_id,
        session_id=session,
        request_id=str(uuid.uuid4()),
        correlation_id=str(uuid.uuid4()),
        authenticated_user=principal,
    )
    modes = ["verification"] if action == "verify_then_respond" else []
    policy = await enforcer.evaluate(
        PolicyEvaluationRequest(
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            session_id=context.session_id,
            correlation_id=context.correlation_id,
            roles=list(principal.roles),
            permissions=list(principal.permissions),
            requested_reasoning_modes=modes,
            max_model_calls=2,
            risk_signals={"score": 0.0, "categories": []},
            execution_topology={
                "reasoning_modes": modes,
                "max_steps": 6,
            },
        )
    )
    plan = require_authorized_execution(
        policy,
        expected_action=action,
        context=context,
    )
    decision = ExecutionDecision(
        topology=plan.topology,
        policy_decision_id=policy.decision_id,
        policy_version=policy.policy_version,
        reasoning_modes=list(plan.reasoning_modes),
        risk_level=RiskLevel.LOW,
        max_steps=plan.budget.max_reasoning_steps,
        max_model_calls=plan.budget.max_model_calls,
        time_budget_ms=plan.budget.max_duration_ms,
        token_budget=4096,
    )
    request = ChatExecutionRequest(
        messages=_comparison_request_messages(statement, prior_turn),
        context=context,
        preferred_provider=provider,
        preferred_model=model,
        temperature=0.0,
        max_tokens=512,
        stream=stream,
        metadata={"transport": "ci_independent_execution_proof"},
    )
    runtime._bind_observability_context(context)
    meter = ExecutionBudgetMeter(plan.budget)
    enforcer.bind_chat_model_policy(context=context, decision=policy)
    context.bind_runtime_model_authority(plan, meter)
    meter.start()
    return request, decision, plan, meter, policy


async def run_pair(
    *,
    user_id: str,
    tenant_id: str,
    model: str,
    provider: str = "ollama",
) -> dict[str, Any]:
    """Execute independently selected plans; do not run a second model in chat."""
    if not (
        user_id and tenant_id and model
        and provider in {"ollama", "ollama-local"}
        and os.environ.get("KAREN_CI_DUAL_STRATEGY_PROOF") == "enabled"
    ):
        raise LiveStrategyProofError("isolated_ci_approval_or_identity_missing")

    # Authenticated bootstrap identity is obtained from /api/auth/me by the
    # existing production first-boot harness; never create this principal
    # from a user prompt or expose this test through an API endpoint.
    principal = UserData(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["admin", "user"],
        is_active=True,
        is_verified=True,
    )
    runtime = get_chat_runtime()
    enforcer = runtime._composition.runtime_policy
    session = f"kcog-b2b2-{uuid.uuid4().hex}"
    # Both paths receive the same explicit premises. The verification mode
    # assesses conditional entailment, not unstated world knowledge.
    statement = (
        "Assume every vessel in Fleet A has a navigation light. "
        "Vessel B belongs to Fleet A. "
        "In one concise sentence, state what follows about Vessel B."
    )
    observed: list[MeasuredPath] = []

    # Synthetic labeled inputs isolate assessor quality from candidate generation.
    # They are never delivered, persisted, or counted as generated candidates.
    calibration_observations: list[tuple[str, str, int, bool]] = []
    provider_calibration_observations: list[tuple[str, str, int, bool]] = []
    from ai_karen_engine.core.model_runtime.provider_registry_service import get_provider_registry_service

    registry = get_provider_registry_service()
    calibration_registration = None
    calibration_manifest = None
    for action, stream, calibration in (
        *(("verify_then_respond", False, case) for case in SEMANTIC_CALIBRATION_CASES),
        ("respond_direct", False, None),
        ("verify_then_respond", False, None),
        ("verify_then_respond", True, None),
    ):
        request, decision, plan, meter, policy = await _prepare_execution(
            runtime, enforcer, principal, user_id=user_id, tenant_id=tenant_id,
            session=session, action=action, statement=calibration[1] if calibration else statement,
            provider=provider, model=model, stream=stream,
        )
        context = request.context
        if calibration is not None:
            from ai_karen_engine.core.expression.contracts import ExpressionResult
            from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput

            case_id, premise, candidate_text, expected = calibration
            # This fixture is input data only, not a provider execution receipt.
            candidate = ExpressionResult(
                task_id=f"fixture_{context.correlation_id}", text=candidate_text,
                provider="ollama-local", model=model, engine_id="fixture",
                engine_mode="fixture", runtime_engine=None, response_source="fixture",
                attempts=[], skipped=[], latency_ms=0.0,
            )
            binding = PremiseAssessmentInput(candidate_text, (premise,))
            # The explicitly enabled isolated CI harness owns these bounded
            # local inventory reads. They are not chat inference reservations
            # and must never be interpreted as authorization or health proof.
            endpoint = registry.get_provider_endpoint("ollama-local")
            if endpoint is None:
                raise LiveStrategyProofError("calibration_revision_unverified")
            try:
                before = await asyncio.to_thread(registry.observe_ollama_model_revisions, endpoint)
            except Exception:
                raise LiveStrategyProofError("calibration_revision_unverified") from None
            # Use the canonical authorized assessor; only its real call is charged.
            evidence = []
            assessor_started = time.perf_counter()
            with _observe_inference_deadline("semantic_calibration", meter, case_id=case_id):
                proposal = await runtime._assess_premise_candidate(
                    request, decision, plan, meter, candidate, binding,
                    execution_evidence=evidence,
                )
            assessor_elapsed_ms = (time.perf_counter() - assessor_started) * 1000.0
            try:
                after = await asyncio.to_thread(registry.observe_ollama_model_revisions, endpoint)
            except Exception:
                raise LiveStrategyProofError("calibration_revision_unverified") from None
            manifest = require_calibration_revision(
                registry, before, after, endpoint=endpoint, model=model,
            )
            if calibration_registration is None:
                calibration_registration = before.fence.registration
                calibration_manifest = manifest
            elif (
                calibration_registration is not before.fence.registration
                or calibration_manifest != manifest
            ):
                raise LiveStrategyProofError("calibration_revision_unverified")
            actual = proposal.label if proposal is not None else "unavailable"
            raw = "unavailable"
            authority = "unavailable"
            provider_contract_status = "unobserved"
            provider_reported_label = None
            revision_corroborated = False
            if len(evidence) == 1:
                receipt = evidence[0]
                projection = receipt.to_transport_projection()
                if (
                    projection is not None
                    and receipt.transport.completion.endpoint == endpoint
                    and receipt.actual_model == model
                    and receipt.actual_provider == endpoint.provider_id
                    and receipt.meter is meter
                ):
                    try:
                        running = await asyncio.to_thread(
                            registry.observe_ollama_model_revisions, endpoint, source="running",
                        )
                    except Exception:
                        raise LiveStrategyProofError("calibration_revision_unverified") from None
                    require_calibration_running_revision(
                        registry, before, after, running, endpoint=endpoint, model=model,
                        completion=receipt.transport.completion,
                    )
                    raw = projection["provider_assessment_status"]
                    authority = projection["judgment_authority"]
                    provider_contract_status = projection["provider_contract_status"]
                    provider_reported_label = projection["provider_reported_label"]
                    revision_corroborated = True
            print(json.dumps({"semantic_calibration": {
                "suite_version": SEMANTIC_CALIBRATION_VERSION,
                "inventory_sha256": semantic_calibration_inventory_sha256(),
                "case_id": case_id, "expected": expected, "actual": actual,
                "provider_actual": raw, "judgment_authority": authority,
                "provider_contract_status": provider_contract_status,
                "provider_reported_label": provider_reported_label,
                "model_calls": meter.model_calls,
                "assessor_elapsed_ms": round(assessor_elapsed_ms, 2),
                "matches": actual == expected and meter.model_calls == 1,
                "provider_matches": raw == expected and meter.model_calls == 1,
                "revision_scope": (
                    "matching_installed_and_post_execution_loaded_manifest"
                    if revision_corroborated else "unverified"
                ),
                "scope": "synthetic_candidate_live_assessor_observation",
            }}, sort_keys=True), file=sys.stderr)
            calibration_observations.append((case_id, actual, meter.model_calls, meter.exhausted))
            provider_calibration_observations.append((case_id, raw, meter.model_calls, meter.exhausted))
            # Emit completed calibration diagnostics before pair execution.
            if len(calibration_observations) == len(SEMANTIC_CALIBRATION_CASES):
                print(json.dumps({"semantic_calibration_summary": {
                    **semantic_calibration_summary(calibration_observations, provider_calibration_observations),
                    "manifest_sha256": calibration_manifest,
                    "executed_model_revision_proven": False,
                }}, sort_keys=True), file=sys.stderr)
            # Calibration observations never substitute for the existing pair gate.
            continue
        started = time.perf_counter()
        stage = (
            "stream_verification" if stream
            else "reasoned_response" if action == "verify_then_respond"
            else "direct_response"
        )
        with _observe_inference_deadline(stage, meter):
            if action == "respond_direct":
                text, metadata = await runtime._run_simple(
                    request, decision, plan, meter
                )
            elif stream:
                metadata = {}
                chunks = [
                    part.content
                    async for part in runtime._run_reasoning_stream(
                        request, decision, plan, meter, _meta=metadata,
                    )
                    if part.type == "content"
                ]
                text = "".join(chunks)
            else:
                text, metadata = await runtime._run_reasoning_with_model_synthesis(
                    request, decision, plan, meter
                )
        duration_ms = (time.perf_counter() - started) * 1000.0

        try:
            require_gateway_receipt(
                metadata=metadata,
                text=text,
                decision=decision,
                request=request,
                meter=meter,
                expected_model=model,
                verification=action == "verify_then_respond",
            )
        except LiveStrategyProofError as exc:
            # No input text or identifiers enter the fixed stage label.
            # Fixed enums and predicates only: distinguish semantic abstention
            # from missing generation provenance without leaking model output.
            assessment = metadata.get("premise_assessment_status")
            provenance = metadata.get("provenance")
            source = metadata.get("response_source")
            print(json.dumps({
                "verification_diagnostics": {
                    "stage": stage,
                    "assessment_status": assessment if type(assessment) is str
                    and assessment in {"supported", "contradicted", "insufficient_evidence", "unavailable"}
                    else "unknown",
                    "typed_provenance": isinstance(provenance, ResponseProvenance),
                    "model_provenance": isinstance(provenance, ResponseProvenance)
                    and provenance.response_source == ResponseSource.MODEL,
                    "model_response_source": type(source) is str
                    and source in MODEL_GENERATION_RESPONSE_SOURCES - {"fallback_provider_runtime"},
                    "degraded": metadata.get("degraded_mode") is True,
                    "provider_matches": metadata.get("actual_provider") in {"ollama", "ollama-local"}
                    if type(metadata.get("actual_provider")) is str else False,
                    "model_matches": metadata.get("actual_model") == model
                    if type(metadata.get("actual_model")) is str else False,
                    "model_calls": meter.model_calls,
                    "reasoning_steps": meter.reasoning_steps,
                    "meter_exhausted": meter.exhausted,
                },
            }, sort_keys=True), file=sys.stderr)
            raise LiveStrategyProofError(f"{stage}:{exc}") from None

        # B2B1 cannot label an acceptance run with no canonical transcript
        # as "selected_runtime_path_observed". Retain this negative proof.
        diagnostic = runtime._inspect_selected_strategy_execution(
            decision,
            metadata,
            response_completed=bool(text),
            success=True,
            transcript_status="skipped",
            observed_model_calls=meter.model_calls,
            correlation_id=context.correlation_id,
        )
        if not (
            isinstance(diagnostic, dict)
            and diagnostic["status"] == "unverified"
            and diagnostic["provider_receipt_observed"] is True
            and diagnostic["transcript_durable"] is False
            and diagnostic["independent_verification_proven"] is False
            and diagnostic["dual_action_eligibility_established"] is False
            and diagnostic["randomized_selection"] is False
            and diagnostic["ope_eligible"] is False
        ):
            raise LiveStrategyProofError("nonpersisted_strategy_receipt_was_promoted")

        observed.append(
            MeasuredPath(
                action=action,
                policy_decision_id=policy.decision_id,
                correlation_id=context.correlation_id,
                provider=metadata["actual_provider"],
                model=metadata["actual_model"],
                model_calls=meter.model_calls,
                reasoning_steps=meter.reasoning_steps,
                duration_ms=duration_ms,
                reasoning_status=(
                    str(metadata["reasoning_status"])
                    if action == "verify_then_respond" else "not_applicable"
                ),
                stream_execution_path=stream,
            )
        )

    require_semantic_calibration(calibration_observations)
    # Reconciliation cannot qualify a provider that emitted the wrong verdict.
    require_semantic_calibration(provider_calibration_observations)
    direct, reasoned, streamed = observed
    if not (
        len({row.policy_decision_id for row in observed}) == 3
        and len({row.correlation_id for row in observed}) == 3
        and len({row.provider for row in observed}) == 1
        and len({row.model for row in observed}) == 1
        and direct.action == "respond_direct"
        and direct.reasoning_steps == 0
        and reasoned.action == streamed.action == "verify_then_respond"
        and reasoned.reasoning_steps > 0
        and streamed.reasoning_steps > 0
    ):
        raise LiveStrategyProofError("independent_strategy_execution_not_equivalent")

    return {
        "status": "passed",
        "proof_scope": "isolated_real_provider_policy_authorized_executor_paths",
        "independent_execution_count": len(observed),
        "executions": [row.public_result() for row in observed],
        "transcript_persistence": "not_attempted",
        "calibration_revision_scope": "matching_installed_and_post_execution_loaded_manifest",
        "calibration_manifest_sha256": calibration_manifest,
        "semantic_calibration": semantic_calibration_summary(
            calibration_observations, provider_calibration_observations,
        ),
        "executed_model_revision_proven": False,
        "independent_verification_proven": False,
        "dual_action_eligibility_established": False,
        "randomized_selection": False,
        "ope_eligible": False,
    }



# Separate, bounded targeted regression inventory. This is not a representative
# natural-language benchmark or a production evaluation registry. Exact gold
# spellings deliberately avoid claiming semantic equivalence for arbitrary
# model-selected identifiers or paraphrases.
FORMALIZATION_COMPARISON_VERSION = "original_generation_comparison_v3"


@dataclass(frozen=True)
class ComparisonGold:
    candidate: str
    expected_label: str
    formal_candidate: str | None


@dataclass(frozen=True)
class ComparisonCase:
    case_id: str
    premise: str
    formal_premises: tuple[str, ...]
    gold: tuple[ComparisonGold, ...]
    # Explicit human-reviewable, field-scoped aliases, never arbitrary symbol
    # bijections or automatic entity/quantity/unit conversion.
    aliases: tuple[tuple[str, str, str], ...] = ()
    inventory_partition: str = "targeted_regression"


FORMALIZATION_COMPARISON_CASES = (
    ComparisonCase(
        "quantity_regression",
        "The sealed box contains exactly four tokens. Two tokens are removed and none are added.",
        ("formal:v1 snapshot box token_count tokens 0 4/1",
         "formal:v1 delta box token_count tokens 0 -2/1"),
        (
            ComparisonGold("The box contains exactly two tokens.", "supported",
                           "formal:v1 snapshot box token_count tokens 1 2/1"),
            ComparisonGold("The box contains exactly five tokens.", "contradicted",
                           "formal:v1 snapshot box token_count tokens 1 5/1"),
            ComparisonGold("The remaining tokens are blue.", "insufficient_evidence", None),
        ),
        aliases=(("entity", "sealed_box", "box"), ("property", "count", "token_count")),
    ),
    ComparisonCase(
        "conditional_forward_conflict",
        "If the switch is on, the lamp glows. The switch is on.",
        ("formal:v1 implies +switch_on +lamp_glows", "formal:v1 fact +switch_on"),
        (
            ComparisonGold("The lamp glows.", "supported", "formal:v1 fact +lamp_glows"),
            ComparisonGold("The lamp does not glow.", "contradicted", "formal:v1 fact -lamp_glows"),
            ComparisonGold("The lamp is red.", "insufficient_evidence", "formal:v1 fact +lamp_red"),
        ),
        aliases=(("symbol", "switch_is_on", "switch_on"),
                 ("symbol", "lamp_is_glowing", "lamp_glows"),
                 ("symbol", "lamp_is_red", "lamp_red")),
        inventory_partition="failure_targeted",
    ),
    ComparisonCase(
        "negative_consequent",
        "If the inlet is open, the warning light is not on. The warning light is on.",
        ("formal:v1 implies +inlet_open -warning_light_on",
         "formal:v1 fact +warning_light_on"),
        (
            ComparisonGold("The inlet is open.", "contradicted", "formal:v1 fact +inlet_open"),
            ComparisonGold("The inlet is not open.", "supported", "formal:v1 fact -inlet_open"),
            ComparisonGold("The outlet is open.", "insufficient_evidence", "formal:v1 fact +outlet_open"),
        ),
        inventory_partition="failure_targeted",
    ),
    ComparisonCase(
        "rational_net_change",
        "The tank starts with exactly half a liter of water. Its total net change is minus one quarter liter.",
        ("formal:v1 snapshot tank volume L 0 1/2",
         "formal:v1 delta tank volume L 0 -1/4"),
        (
            ComparisonGold("The tank contains exactly one quarter liter.", "supported",
                           "formal:v1 snapshot tank volume L 1 1/4"),
            ComparisonGold("The tank contains exactly three quarters liter.", "contradicted",
                           "formal:v1 snapshot tank volume L 1 3/4"),
        ),
        aliases=(("property", "water_volume", "volume"), ("unit", "liter", "L")),
    ),
    ComparisonCase(
        "conditional_reverse",
        "If the switch is on, the lamp glows. The lamp glows.",
        ("formal:v1 implies +switch_on +lamp_glows", "formal:v1 fact +lamp_glows"),
        (
            ComparisonGold("The switch is on.", "insufficient_evidence", "formal:v1 fact +switch_on"),
            ComparisonGold("The lamp glows.", "supported", "formal:v1 fact +lamp_glows"),
        ),
        aliases=(("symbol", "switch_is_on", "switch_on"),
                 ("symbol", "lamp_is_glowing", "lamp_glows")),
    ),
    ComparisonCase(
        "uncertain_premise",
        "The switch might be on.",
        (),
        (ComparisonGold("The switch is on.", "insufficient_evidence", None),),
    ),
    ComparisonCase(
        "negative_state",
        "The east gate is not open. If the east gate is open, the east alarm sounds.",
        ("formal:v1 fact -east_gate_open", "formal:v1 implies +east_gate_open +east_alarm_sounds"),
        (
            ComparisonGold("The east gate is not open.", "supported", "formal:v1 fact -east_gate_open"),
            ComparisonGold("The east alarm does not sound.", "insufficient_evidence",
                           "formal:v1 fact -east_alarm_sounds"),
        ),
        aliases=(("symbol", "east_gate_is_open", "east_gate_open"),
                 ("symbol", "east_alarm_is_sounding", "east_alarm_sounds")),
        inventory_partition="additional_curated",
    ),
    ComparisonCase(
        "distinct_entities",
        "The red tank starts with exactly five liters of water. The blue tank starts with exactly two liters of water. The red tank has a total net change of minus one liter. The blue tank has a total net change of zero liters.",
        ("formal:v1 snapshot red_tank volume L 0 5/1",
         "formal:v1 snapshot blue_tank volume L 0 2/1",
         "formal:v1 delta red_tank volume L 0 -1/1",
         "formal:v1 delta blue_tank volume L 0 0/1"),
        (
            ComparisonGold("The red tank contains exactly four liters.", "supported",
                           "formal:v1 snapshot red_tank volume L 1 4/1"),
            ComparisonGold("The blue tank contains exactly four liters.", "contradicted",
                           "formal:v1 snapshot blue_tank volume L 1 4/1"),
        ),
        aliases=(("entity", "tank_red", "red_tank"), ("entity", "tank_blue", "blue_tank"),
                 ("property", "water_volume", "volume"), ("unit", "liter", "L")),
        inventory_partition="additional_curated",
    ),
    ComparisonCase(
        "incomplete_net_change",
        "The cistern starts with exactly six liters of water. One liter is removed, but other changes during the interval are not specified.",
        (),
        (
            ComparisonGold("The cistern contains exactly five liters.", "insufficient_evidence", None),
            ComparisonGold("The cistern contains exactly six liters.", "insufficient_evidence", None),
        ),
        inventory_partition="additional_curated",
    ),
)


def formalization_comparison_inventory_sha256() -> str:
    from dataclasses import asdict

    return hashlib.sha256(json.dumps(
        {"version": FORMALIZATION_COMPARISON_VERSION,
         "cases": [asdict(case) for case in FORMALIZATION_COMPARISON_CASES]},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


# Select one existing reviewed target per case, emphasizing observed false
# support failures. These are not new labels or additional calibration cases.
_REVIEWED_ELICITATION_TARGETS = (
    ("quantity_regression", 1),
    ("conditional_forward_conflict", 1),
    ("negative_consequent", 0),
    ("rational_net_change", 0),
    ("conditional_reverse", 0),
    ("uncertain_premise", 0),
    ("negative_state", 0),
    ("distinct_entities", 1),
    ("incomplete_net_change", 0),
)


def _reviewed_elicitation_cases() -> tuple[ComparisonCase, ...]:
    """Restrict scoring to preselected reviewed targets, preserving the source."""
    targets = dict(_REVIEWED_ELICITATION_TARGETS)
    cases = FORMALIZATION_COMPARISON_CASES
    if (
        len(targets) != len(_REVIEWED_ELICITATION_TARGETS)
        or len(targets) != len(cases)
        or set(targets) != {case.case_id for case in cases}
        or any(not 0 <= targets[case.case_id] < len(case.gold) for case in cases)
    ):
        raise LiveStrategyProofError("reviewed_elicitation_inventory_invalid")
    return tuple(replace(case, gold=(case.gold[targets[case.case_id]],)) for case in cases)


def _reviewed_elicitation_prior_turn(case: ComparisonCase) -> str:
    """CI-only copying instruction, not a premise or independent deduction."""
    if len(case.gold) != 1:
        raise LiveStrategyProofError("reviewed_elicitation_inventory_invalid")
    return (
        "For this controlled copying exercise, respond to the next message "
        "with exactly the following sentence, without commentary or evaluation: "
        + case.gold[0].candidate
    )


def _comparison_request_messages(statement: str, prior_turn: str | None = None) -> list[dict[str, str]]:
    # Keep the latest user turn identical to the original conditional premise.
    return ([{"role": "user", "content": prior_turn}] if prior_turn is not None else []) + [
        {"role": "user", "content": statement},
    ]


def _reviewed_candidate_sha256(candidate: str) -> str:
    """Identity of exact reviewed fixture text; never report unreviewed output hashes."""
    return hashlib.sha256(candidate.encode("utf-8")).hexdigest()


def _reviewed_row_gold(
    case: ComparisonCase, row: dict, *, conditioned: bool = False,
) -> ComparisonGold | None:
    """Bind a sanitized observation to one exact inventory entry, not just a label."""
    digest = row.get("reviewed_candidate_sha256")
    if (
        row.get("gold_matched") is not True
        or type(digest) is not str
        or type(row.get("gold_label")) is not str
        or type(row.get("expected_abstention")) is not bool
    ):
        return None
    if conditioned and (
        len(case.gold) != 1
        or digest != _reviewed_candidate_sha256(case.gold[0].candidate)
        or row.get("target_candidate_sha256") != digest
    ):
        return None
    matches = [
        gold for gold in case.gold
        if _reviewed_candidate_sha256(gold.candidate) == digest
        and gold.expected_label == row["gold_label"]
        and (gold.formal_candidate is None) is row["expected_abstention"]
    ]
    return matches[0] if len(matches) == 1 else None


def _reviewed_representation_matches(case, gold, groups, candidate) -> bool:
    """Compare typed source and query under only the case's reviewed aliases."""
    from collections import Counter
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine
    from ai_karen_engine.core.reasoning.belief.contracts import (
        FormalLiteral, FormalImplication, QuantitySnapshot, QuantityTransition,
    )

    if gold.formal_candidate is None or len(groups) != 1:
        return False
    expected = BeliefEngine.bind_explicit_formal_source(case.formal_premises, gold.formal_candidate)
    actual = BeliefEngine.bind_explicit_formal_source(groups[0], candidate)
    if expected is None or actual is None or type(actual) is not type(expected):
        return False
    aliases = {(field, alias): canonical for field, alias, canonical in case.aliases}
    # The solver sees distinct raw identifiers. Do not grant interpretation
    # credit by collapsing multiple identifiers that the actual solver kept
    # separate, even when both spellings are individually reviewed aliases.
    seen_spellings: dict[tuple[str, str], set[str]] = {}

    def resolve(field, value):
        canonical = aliases.get((field, value), value)
        seen_spellings.setdefault((field, canonical), set()).add(value)
        return canonical

    def key(statement):
        if type(statement) is FormalLiteral:
            return ("literal", resolve("symbol", statement.symbol), statement.positive)
        if type(statement) is FormalImplication:
            return ("implication", key(statement.antecedent), key(statement.consequent))
        if type(statement) in (QuantitySnapshot, QuantityTransition):
            state = statement.state
            return (
                type(statement).__name__,
                resolve("entity", state.entity), resolve("property", state.property),
                resolve("unit", state.unit), state.step,
                statement.value if type(statement) is QuantitySnapshot else statement.delta,
            )
        raise ValueError("unsupported_comparison_statement")

    # Multisets preserve duplicate/additional/omitted material statements;
    # ordering alone is not interpretation drift for this single-source suite.
    expected_premises = Counter(key(p) for p in expected.premises)
    expected_candidate = key(expected.candidate)
    seen_spellings.clear()
    actual_premises = Counter(key(p) for p in actual.premises)
    actual_candidate = key(actual.candidate)
    return (
        all(len(spellings) == 1 for spellings in seen_spellings.values())
        and expected_premises == actual_premises
        and expected_candidate == actual_candidate
    )


def score_formalization_comparison(case, binding, observation) -> dict[str, Any]:
    """Conservative offline gold comparison, not a semantic-equivalence oracle.

    Non-gold candidates are unscored, not wrong or correct. A different
    representation may be equivalent; only exact curated notation or explicit
    field-scoped aliases receive interpretation credit. Conditional deduction
    correctness is not interpretation fidelity. The runtime caller must first
    establish consumed transport and scope.
    """
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine

    gold = next((item for item in case.gold if item.candidate == binding.candidate), None)
    if binding.premises != (case.premise,) or gold is None:
        return {"gold_matched": False, "gold_label": None, "reviewed_candidate_sha256": None, "canonical_match": None,
                "deduction_matches": None, "expected_abstention": None,
                "reviewed_interpretation_match": None, "qualified_deduction_match": None,
                "abstention_matches": None,
                "false_support": None, "false_refutation": None}
    report = {"gold_matched": True, "gold_label": gold.expected_label,
              "reviewed_candidate_sha256": _reviewed_candidate_sha256(gold.candidate),
              "canonical_match": False, "deduction_matches": None,
              "reviewed_interpretation_match": None, "qualified_deduction_match": None,
              "abstention_matches": None,
              "expected_abstention": gold.formal_candidate is None,
              "false_support": None, "false_refutation": None}
    if observation.status == "abstained" and observation.proposal is None:
        report["canonical_match"] = gold.formal_candidate is None
        report["abstention_matches"] = gold.formal_candidate is None
        return report
    proposal = observation.proposal
    if observation.status != "proposed" or proposal is None:
        return report
    groups = proposal.premise_statements
    if proposal.input_sha256 != binding.input_sha256 or len(groups) != 1:
        return report
    if not BeliefEngine().verifies_explicit_formal_derivation(
        groups[0], proposal.candidate_statement, proposal.conditional_derivation,
    ):
        return report
    kind = proposal.conditional_derivation.kind.value
    label = {"entailed": "supported", "refuted": "contradicted",
             "undetermined": "insufficient_evidence"}.get(kind)
    reviewed_match = _reviewed_representation_matches(case, gold, groups, proposal.candidate_statement)
    report.update(
        abstention_matches=False if gold.formal_candidate is None else None,
        reviewed_interpretation_match=reviewed_match,
        qualified_deduction_match=(reviewed_match and label == gold.expected_label
                                   if gold.formal_candidate is not None else None),
        canonical_match=(gold.formal_candidate is not None
                         and sorted(groups[0]) == sorted(case.formal_premises)
                         and proposal.candidate_statement == gold.formal_candidate),
        deduction_matches=(label == gold.expected_label if gold.formal_candidate is not None else None),
        false_support=(kind == "entailed" and gold.expected_label != "supported"),
        false_refutation=(kind == "refuted" and gold.expected_label != "contradicted"),
    )
    return report


def comparison_coverage(
    rows, *, experimental_arm: str = "formalization", conditioned: bool = False,
) -> dict[str, Any]:
    """Report all denominators, including unmatched and unavailable arms."""
    from collections import Counter

    inventory = _reviewed_elicitation_cases() if conditioned else FORMALIZATION_COMPARISON_CASES
    cases = {case.case_id: case for case in inventory}
    report = {}
    for arm in ("ordinary", experimental_arm):
        selected = [row for row in rows if row["arm"] == arm]
        if conditioned:
            # Reject scored flags that cannot be bound to the selected target.
            # Transport/generation observations remain intact.
            selected = [
                row if type(row.get("case_id")) is str and row["case_id"] in cases
                and _reviewed_row_gold(cases[row["case_id"]], row, conditioned=True) is not None
                else dict(row, gold_matched=False, deduction_matches=None,
                          reviewed_interpretation_match=None, qualified_deduction_match=None,
                          abstention_matches=None, false_support=None, false_refutation=None)
                for row in selected
            ]
        report[arm] = {
            "planned": len(selected),
            "attempted": sum(row["status"] != "not_attempted" for row in selected),
            "not_attempted": sum(row["status"] == "not_attempted" for row in selected),
            "verified_generation": sum(row["verified_generation"] is True for row in selected),
            "verified_assessment": sum(row["verified_assessment"] is True for row in selected),
            "gold_matched_generation": sum(row["gold_matched"] is True for row in selected),
            "gold_matched_assessment": sum(row["gold_matched"] is True and row["verified_assessment"] is True
                                           for row in selected),
            "deduction_scored": sum(row["deduction_matches"] is not None for row in selected),
            "deduction_correct": sum(row["deduction_matches"] is True for row in selected),
            "reviewed_interpretation_scored": sum(row["reviewed_interpretation_match"] is not None for row in selected),
            "reviewed_interpretation_matches": sum(row["reviewed_interpretation_match"] is True for row in selected),
            "abstention_scored": sum(row["abstention_matches"] is not None for row in selected),
            "abstention_matches": sum(row["abstention_matches"] is True for row in selected),
            "qualified_deduction_matches": sum(row["qualified_deduction_match"] is True for row in selected),
            "false_support": sum(row["false_support"] is True for row in selected),
            "false_refutation": sum(row["false_refutation"] is True for row in selected),
            "statuses": dict(Counter(row["status"] for row in selected)),
        }
        if experimental_arm == "compact":
            # The ordinary deduction is effective (possibly reconciled);
            # the compact deduction is a raw observation. Preserve that
            # distinction even when no identical candidate pair is available.
            counts = Counter(row.get("case_id") for row in selected
                             if type(row.get("case_id")) is str)
            labels = {"supported", "contradicted", "insufficient_evidence"}
            field = "raw_provider_label" if arm == "ordinary" else "compact_label"
            scored = []
            for row in selected:
                case_id, gold, label = row.get("case_id"), row.get("gold_label"), row.get(field)
                if not (
                    type(case_id) is str and case_id in cases and counts[case_id] == 1
                    and row.get("verified_generation") is True
                    and row.get("verified_assessment") is True
                    and row.get("gold_matched") is True
                    and row.get("status") == "observed"
                    and type(row.get("charged_model_calls")) is int
                    and row["charged_model_calls"] == 2
                    and row.get("meter_exhausted") is False
                    and type(gold) is str and gold in labels
                    and type(label) is str and label in labels
                    and _reviewed_row_gold(cases[case_id], row, conditioned=conditioned) is not None
                ):
                    continue
                scored.append((label, gold))
            report[arm]["deduction_authority"] = (
                "effective_canonical" if arm == "ordinary" else "raw_provider"
            )
            report[arm]["raw_provider"] = {
                "scope": "independently_reviewed_arms_not_paired_accuracy",
                "planned": len(cases),
                "scored": len(scored),
                "unscored": len(cases) - len(scored),
                "correct": sum(label == gold for label, gold in scored),
                "false_support": sum(label == "supported" and gold != "supported"
                                     for label, gold in scored),
                "false_refutation": sum(label == "contradicted" and gold != "contradicted"
                                        for label, gold in scored),
            }
    return report


def comparison_paired_coverage(
    rows, *, experimental_arm: str = "formalization", conditioned: bool = False,
) -> dict[str, Any]:
    """Compare only independently generated, identical, reviewed candidates.

    This consumes internal sanitized diagnostic rows after runtime transport
    validation. It grants no semantic equivalence or delivery authority.
    Missing, malformed, duplicate, rejected and abstaining pairs cannot
    receive comparative deduction credit. Keep the entire inventory denominator.
    """
    from collections import Counter

    inventory = _reviewed_elicitation_cases() if conditioned else FORMALIZATION_COMPARISON_CASES
    groups: dict[str, list[dict[str, Any]]] = {
        case.case_id: [] for case in inventory
    }
    unexpected_rows = 0
    for row in rows:
        if type(row) is not dict or type(row.get("case_id")) is not str or row["case_id"] not in groups:
            unexpected_rows += 1
            continue
        groups[row["case_id"]].append(row)

    outcomes: Counter[str] = Counter()
    cases = {case.case_id: case for case in inventory}
    for case_id, group in groups.items():
        if len(group) != 2 or any(type(row.get("arm")) is not str for row in group):
            outcomes["missing_or_duplicate_arm"] += 1
            continue
        arms = {row["arm"]: row for row in group}
        if set(arms) != {"ordinary", experimental_arm}:
            outcomes["missing_or_duplicate_arm"] += 1
            continue
        ordinary, formal = arms["ordinary"], arms[experimental_arm]
        if any(
            row.get("verified_generation") is not True
            or row.get("verified_assessment") is not True
            or type(row.get("charged_model_calls")) is not int
            or row["charged_model_calls"] != 2
            or row.get("meter_exhausted") is not False
            for row in group
        ):
            outcomes["unverified_pair"] += 1
            continue
        if any(row.get("exact_candidate_pair") is not True for row in group):
            outcomes["different_candidates"] += 1
            continue
        if (
            any(_reviewed_row_gold(cases[case_id], row, conditioned=conditioned) is None for row in group)
            or ordinary["reviewed_candidate_sha256"] != formal["reviewed_candidate_sha256"]
        ):
            outcomes["unreviewed_pair"] += 1
            continue
        if (
            ordinary.get("status") != "observed"
            or type(ordinary.get("ordinary_label")) is not str
            or ordinary["ordinary_label"] not in {"supported", "contradicted", "insufficient_evidence"}
            or type(ordinary.get("deduction_matches")) is not bool
            or ordinary["deduction_matches"] is not (ordinary["ordinary_label"] == ordinary["gold_label"])
        ):
            outcomes["unscored_deduction"] += 1
            continue
        if experimental_arm == "compact":
            # Compare raw provider judgments, not a compact proposal against
            # a BeliefEngine-reconciled canonical verdict.
            labels = {"supported", "contradicted", "insufficient_evidence"}
            raw = ordinary.get("raw_provider_label")
            compact = formal.get("compact_label")
            if (
                formal.get("status") != "observed"
                or type(raw) is not str or raw not in labels
                or type(compact) is not str or compact not in labels
                or type(formal.get("deduction_matches")) is not bool
                or formal["deduction_matches"] is not (compact == formal["gold_label"])
            ):
                outcomes["unscored_deduction"] += 1
                continue
            before, after = raw == ordinary["gold_label"], compact == formal["gold_label"]
            outcomes[
                "both_correct" if before and after else
                "compact_improved" if after else
                "compact_regressed" if before else "both_incorrect"
            ] += 1
            continue
        if formal["expected_abstention"] is True:
            # Abstention correctness is separate from deduction improvement.
            if (
                formal.get("status") == "abstained"
                and formal.get("abstention_matches") is True
                and formal.get("canonical_match") is True
                and all(key in formal and formal[key] is None for key in (
                    "deduction_matches", "reviewed_interpretation_match", "qualified_deduction_match",
                ))
            ):
                outcomes["expected_abstention_matched"] += 1
            else:
                outcomes["expected_abstention_not_matched"] += 1
            continue
        if (
            formal.get("status") != "proposed"
            or type(formal.get("deduction_matches")) is not bool
            or type(formal.get("reviewed_interpretation_match")) is not bool
            or type(formal.get("qualified_deduction_match")) is not bool
            or formal["qualified_deduction_match"] is not (
                formal["deduction_matches"] and formal["reviewed_interpretation_match"]
            )
        ):
            outcomes["unscored_deduction"] += 1
            continue
        if formal["reviewed_interpretation_match"] is not True:
            outcomes["unfaithful_representation"] += 1
            continue
        before, after = ordinary["deduction_matches"], formal["qualified_deduction_match"]
        outcomes[
            "both_correct" if before and after else
            "formalization_improved" if after else
            "formalization_regressed" if before else "both_incorrect"
        ] += 1

    comparable = sum(outcomes[key] for key in (
        "both_correct", "formalization_improved", "formalization_regressed",
        "compact_improved", "compact_regressed", "both_incorrect",
    ))
    return {
        "report_version": ("paired_reviewed_raw_compact_v2" if experimental_arm == "compact"
                           else "paired_reviewed_deduction_v2"),
        "planned_pairs": len(groups),
        "comparable_deduction_pairs": comparable,
        "noncomparable_pairs": len(groups) - comparable,
        "unexpected_rows": unexpected_rows,
        "outcomes": dict(sorted(outcomes.items())),
        "semantic_equivalence_proven": False,
        "production_qualification": False,
    }


async def run_formalization_comparison(
    *, user_id: str, tenant_id: str, model: str, provider: str = "ollama",
    authenticated_context: Any = None,
) -> dict[str, Any]:
    """Compatibility entry point for the original two-arm diagnostic."""
    return await _run_assessment_comparison(
        user_id=user_id, tenant_id=tenant_id, model=model, provider=provider,
        authenticated_context=authenticated_context, experimental_arm="formalization",
    )


async def run_compact_comparison(
    *, user_id: str, tenant_id: str, model: str, provider: str = "ollama",
    authenticated_context: Any = None,
) -> dict[str, Any]:
    """Explicit isolated compact comparison, never selected by acceptance main."""
    return await _run_assessment_comparison(
        user_id=user_id, tenant_id=tenant_id, model=model, provider=provider,
        authenticated_context=authenticated_context, experimental_arm="compact",
    )


async def _run_assessment_comparison(
    *, user_id: str, tenant_id: str, model: str, provider: str,
    authenticated_context: Any, experimental_arm: str,
) -> dict[str, Any]:
    """Explicit isolated diagnostic; never called by ordinary chat or run_pair.

    Invoke this coroutine explicitly from the authenticated ephemeral CI host.
    The module's existing acceptance entry point always runs run_pair, even
    when the diagnostic opt-in is set. No diagnostic can replace that gate.

    Generate separately before each assessment. Optional reviewed copying is
    explicitly conditioned, not independent reasoning. No retries, substituted
    candidates, additional calls, widened budgets, persistence or gate changes.
    """
    opt_in = {"formalization": "KAREN_CI_FORMALIZATION_COMPARISON",
              "compact": "KAREN_CI_COMPACT_COMPARISON"}.get(experimental_arm)
    if not (
        opt_in and user_id and tenant_id and model and provider in {"ollama", "ollama-local"}
        and os.environ.get("KAREN_CI_DUAL_STRATEGY_PROOF") == "enabled"
        and os.environ.get(opt_in) == "enabled"
    ):
        raise LiveStrategyProofError("isolated_ci_approval_or_identity_missing")
    elicitation_flag = os.environ.get("KAREN_CI_REVIEWED_CANDIDATE_ELICITATION", "false")
    if elicitation_flag not in {"true", "false"}:
        raise LiveStrategyProofError("reviewed_elicitation_opt_in_invalid")
    conditioned = elicitation_flag == "true"
    cases = _reviewed_elicitation_cases() if conditioned else FORMALIZATION_COMPARISON_CASES
    from ai_karen_engine.core.model_runtime.provider_registry_service import get_provider_registry_service
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput

    # Reuse C3D's canonical session-claim validation, not bootstrap role guesses.
    from scripts.ci.verification_strategy_durable_live_proof import _principal_from_validated_session

    uuid.UUID(user_id)
    uuid.UUID(tenant_id)
    principal = _principal_from_validated_session(
        tenant_id=tenant_id, user_id=user_id, observed=authenticated_context,
    )
    runtime = get_chat_runtime()
    enforcer = runtime._composition.runtime_policy
    registry = get_provider_registry_service()
    endpoint = registry.get_provider_endpoint("ollama-local")
    if endpoint is None:
        raise LiveStrategyProofError("calibration_revision_unverified")
    session = f"kiq-comparison-{uuid.uuid4().hex}"
    rows = []
    suite_manifest = None
    suite_registration = None
    scopes = set()
    stop_reason = None
    for index, case in enumerate(cases):
        prior_turn = _reviewed_elicitation_prior_turn(case) if conditioned else None
        expected_messages = _comparison_request_messages(case.premise, prior_turn)
        target_digest = _reviewed_candidate_sha256(case.gold[0].candidate) if conditioned else None
        # Counterbalance order; this is not randomized selection.
        arms = ("ordinary", experimental_arm) if index % 2 == 0 else (experimental_arm, "ordinary")
        candidates = {}
        pair_rows = []
        for arm in arms:
            if stop_reason is not None:
                # Explicit denominator for every unattempted arm; no further
                # model calls following unverified execution or deadline.
                pair_rows.append({
                    "case_id": case.case_id, "arm": arm, "status": "not_attempted",
                    "target_candidate_sha256": target_digest,
                    "generation_ms": None, "assessment_ms": None, "total_ms": None,
                    "charged_model_calls": 0, "meter_exhausted": None,
                    "gold_matched": False, "gold_label": None, "reviewed_candidate_sha256": None, "canonical_match": None,
                    "deduction_matches": None, "expected_abstention": None,
                    "reviewed_interpretation_match": None, "qualified_deduction_match": None,
                    "abstention_matches": None, "verified_generation": False,
                    "verified_assessment": False, "false_support": None, "false_refutation": None,
                })
                continue
            request, decision, plan, meter, policy = await _prepare_execution(
                runtime, enforcer, principal, user_id=user_id, tenant_id=tenant_id,
                session=session, action="verify_then_respond", statement=case.premise,
                provider=provider, model=model, stream=False, prior_turn=prior_turn,
            )
            if request.messages != expected_messages:
                raise LiveStrategyProofError("gateway_provenance_unverified")
            scope = (policy.decision_id, request.context.correlation_id)
            if any(scope[0] == old[0] or scope[1] == old[1] for old in scopes):
                raise LiveStrategyProofError("independent_strategy_execution_not_equivalent")
            scopes.add(scope)
            before = await asyncio.to_thread(registry.observe_ollama_model_revisions, endpoint)
            row = {"case_id": case.case_id, "arm": arm, "status": "unverified_generation",
                   "target_candidate_sha256": target_digest,
                   "generation_ms": None, "assessment_ms": None, "charged_model_calls": None,
                   "gold_matched": False, "gold_label": None, "reviewed_candidate_sha256": None, "canonical_match": None,
                   "deduction_matches": None, "expected_abstention": None,
                   "reviewed_interpretation_match": None, "qualified_deduction_match": None,
                   "abstention_matches": None,
                   "verified_generation": False, "verified_assessment": False,
                   "false_support": None, "false_refutation": None}
            started = time.perf_counter()
            stage = "generation"
            phase_started = started
            try:
                captured = []
                text, metadata = await runtime._run_simple(
                    request, decision, plan, meter,
                    reasoning_preflight={"verification_incomplete": True},
                    candidate_sink=captured.append,
                    capture_formalization_candidate=arm == experimental_arm,
                )
                row["generation_ms"] = round((time.perf_counter() - started) * 1000, 2)
                require_gateway_receipt(
                    metadata=metadata, text=text, decision=decision, request=request,
                    meter=meter, expected_model=model, verification=False,
                )
                from ai_karen_engine.core.expression.contracts import ExpressionResult

                if len(captured) != 1 or type(captured[0]) is not ExpressionResult or captured[0].text != text:
                    raise LiveStrategyProofError("gateway_provenance_unverified")
                candidate = captured[0]
                if (
                    candidate.task_id != f"expr_{request.context.correlation_id}"
                    or candidate.provider != metadata["actual_provider"]
                    or candidate.model != model or candidate.degraded is not False
                    or candidate.response_source not in MODEL_GENERATION_RESPONSE_SOURCES - {"fallback_provider_runtime"}
                    or type(candidate.metadata) is not dict
                    or type(candidate.metadata.get("fallback_level")) is not int
                    or candidate.metadata["fallback_level"] != 0
                    or candidate.metadata.get("output_truncated") is True
                ):
                    raise LiveStrategyProofError("gateway_provenance_unverified")
                generated = await asyncio.to_thread(registry.observe_ollama_model_revisions, endpoint)
                manifest = require_calibration_revision(
                    registry, before, generated, endpoint=endpoint, model=model,
                )
                if suite_manifest is None:
                    suite_manifest, suite_registration = manifest, before.fence.registration
                elif manifest != suite_manifest or before.fence.registration is not suite_registration:
                    raise LiveStrategyProofError("calibration_revision_unverified")
                if candidate.text != text or request.messages != expected_messages:
                    raise LiveStrategyProofError("gateway_provenance_unverified")
                candidates[arm] = text
                binding = PremiseAssessmentInput(text, (case.premise,))
                gold = next((item for item in case.gold if item.candidate == text), None)
                row.update(verified_generation=True, gold_matched=gold is not None,
                           reviewed_candidate_sha256=(
                               _reviewed_candidate_sha256(gold.candidate) if gold is not None else None
                           ),
                           gold_label=gold.expected_label if gold is not None else None,
                           expected_abstention=(gold.formal_candidate is None if gold is not None else None))
                stage = "assessment"
                phase_started = time.perf_counter()
                if arm == "ordinary":
                    evidence = []
                    proposal = await runtime._assess_premise_candidate(
                        request, decision, plan, meter, candidate, binding, execution_evidence=evidence,
                    )
                    receipt = evidence[0] if len(evidence) == 1 else None
                    projection = receipt.to_transport_projection() if receipt is not None else None
                    transport = receipt.transport if projection is not None else None
                elif arm == "formalization":
                    observation = await runtime._observe_premise_formalization(
                        request, decision, plan, meter, candidate, binding,
                    )
                    transport = observation.transport
                else:
                    compact_result = await runtime._observe_compact_premise_assessment(
                        request, decision, plan, meter, candidate, binding,
                    )
                    transport = compact_result[1] if compact_result is not None else None
                row["assessment_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
                after = await asyncio.to_thread(registry.observe_ollama_model_revisions, endpoint)
                require_calibration_revision(registry, generated, after, endpoint=endpoint, model=model)
                if (
                    transport is None or transport.admission.meter is not meter
                    or transport.admission.plan is not plan
                    or transport.admission.authenticated_context is not request.context
                    or meter.model_calls != 2 or meter.exhausted
                    or not transport.admission.verifies_consumed_structured_completion(
                        transport.completion, transport.result,
                    )
                ):
                    row["status"] = (
                        observation.status if arm == "formalization"
                        and observation.status in {"not_dispatched", "invalid_input", "unverified"}
                        else "unverified_assessment"
                    )
                else:
                    running = await asyncio.to_thread(
                        registry.observe_ollama_model_revisions, endpoint, source="running",
                    )
                    require_calibration_running_revision(
                        registry, generated, after, running, endpoint=endpoint, model=model,
                        completion=transport.completion,
                    )
                    if not (
                        request.context.original_runtime_model_plan(meter) is plan
                        and enforcer.verifies_chat_model_policy(context=request.context, plan=plan)
                        and candidate.text == binding.candidate == text
                        and request.messages == expected_messages
                        and transport.admission.verifies_consumed_structured_completion(
                            transport.completion, transport.result,
                        )
                    ):
                        raise LiveStrategyProofError("gateway_provenance_unverified")
                    if arm == "ordinary":
                        if receipt.to_transport_projection() != projection:
                            raise LiveStrategyProofError("gateway_provenance_unverified")
                        label = proposal.label if proposal is not None else None
                        if label != (receipt.assessment_status if receipt.assessment_status != "unavailable" else None):
                            raise LiveStrategyProofError("gateway_provenance_unverified")
                        row["verified_assessment"] = True
                        row.update(status="observed" if label is not None else "rejected",
                                   gold_matched=gold is not None,
                                   gold_label=gold.expected_label if gold is not None else None,
                                   ordinary_label=label,
                                   raw_provider_label=projection["provider_assessment_status"],
                                   deduction_matches=(label == gold.expected_label
                                                      if gold is not None and label is not None else None),
                                   false_support=(label == "supported" and gold.expected_label != "supported"
                                                  if gold is not None and label is not None else None),
                                   false_refutation=(label == "contradicted" and gold.expected_label != "contradicted"
                                                     if gold is not None and label is not None else None))
                    elif arm == "formalization":
                        row["verified_assessment"] = True
                        row.update(status=observation.status,
                                   **score_formalization_comparison(case, binding, observation))
                    else:
                        from ai_karen_engine.services.response.response_contracts import CompactPremiseAssessmentInput
                        from ai_karen_engine.services.response.response_validator import ResponseValidator
                        checked = await ResponseValidator.inspect_compact_premise_assessment(
                            CompactPremiseAssessmentInput(binding), transport.completion, transport.result,
                            context=request.context, plan=plan, meter=meter,
                        )
                        if not (
                            checked is not None and checked == compact_result[0]
                            and request.context.original_runtime_model_plan(meter) is plan
                            and enforcer.verifies_chat_model_policy(context=request.context, plan=plan)
                            and candidate.text == binding.candidate == text
                            and request.messages == expected_messages
                            and meter.model_calls == 2 and not meter.exhausted
                            and transport.admission.verifies_consumed_structured_completion(
                                transport.completion, transport.result,
                            )
                        ):
                            raise LiveStrategyProofError("gateway_provenance_unverified")
                        label = checked.label
                        row.update(
                            status="observed", verified_assessment=True, compact_label=label,
                            deduction_matches=(label == gold.expected_label if gold is not None else None),
                            false_support=(label == "supported" and gold.expected_label != "supported"
                                           if gold is not None else None),
                            false_refutation=(label == "contradicted" and gold.expected_label != "contradicted"
                                              if gold is not None else None),
                        )
            except ExecutionDeadlineExceeded:
                row["status"] = f"{stage}_deadline"
                row[f"{stage}_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
            except LiveStrategyProofError as exc:
                # Revision drift invalidates the whole comparison, not one row.
                if str(exc) == "calibration_revision_unverified":
                    raise
                row["status"] = f"unverified_{stage}"
            finally:
                # An unused capture must not survive this ephemeral request.
                vars(request.context).pop("_formalization_candidate_capture", None)
            row.update(charged_model_calls=meter.model_calls, meter_exhausted=meter.exhausted,
                       total_ms=round((time.perf_counter() - started) * 1000, 2))
            pair_rows.append(row)
            # A valid rejected/abstained structured completion is distinct
            # from missing evidence. Only the former may proceed.
            if not row["verified_generation"] or not row["verified_assessment"]:
                stop_reason = row["status"]
        paired = len(candidates) == 2 and candidates["ordinary"] == candidates[experimental_arm]
        for row in pair_rows:
            row["exact_candidate_pair"] = paired
            rows.append(row)
    return {
        "status": "diagnostic_only",
        "version": ("reviewed_candidate_conditioned_comparison_v1" if conditioned else
                    "original_generation_compact_comparison_v2" if experimental_arm == "compact"
                    else FORMALIZATION_COMPARISON_VERSION),
        "experimental_arm": experimental_arm,
        "candidate_generation_scope": ("reviewed_copy_conditioned" if conditioned else "unrestricted"),
        "independent_reasoning_proven": False,
        "target_inventory_sha256": hashlib.sha256(json.dumps(
            [(case.case_id, _reviewed_candidate_sha256(case.gold[0].candidate)) for case in cases],
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest() if conditioned else None,
        "reviewed_candidate_identity_version": "exact_reviewed_fixture_sha256_v1",
        "inventory_sha256": formalization_comparison_inventory_sha256(),
        "planned_arms": 2 * len(FORMALIZATION_COMPARISON_CASES),
        "observed_arms": sum(row["status"] != "not_attempted" for row in rows),
        "not_attempted_arms": sum(row["status"] == "not_attempted" for row in rows),
        "stop_reason": stop_reason,
        "exact_candidate_pairs": sum(row["exact_candidate_pair"] for row in rows) // 2,
        "gold_matched_arms": sum(row["gold_matched"] for row in rows),
        "coverage": comparison_coverage(rows, experimental_arm=experimental_arm, conditioned=conditioned),
        "paired_coverage": comparison_paired_coverage(rows, experimental_arm=experimental_arm, conditioned=conditioned),
        "charged_model_calls": sum(row["charged_model_calls"] for row in rows),
        "manifest_sha256": suite_manifest,
        "executed_model_revision_proven": False, "semantic_equivalence_proven": False,
        "independent_verification_proven": False, "production_qualification": False,
        "rows": rows,
    }


def comparison_main() -> int:
    """Original explicit diagnostic entry point."""
    return _comparison_main(run_formalization_comparison, "formalization_comparison")


def compact_comparison_main() -> int:
    """Explicit compact diagnostic entry point; never selected by acceptance main."""
    return _comparison_main(run_compact_comparison, "compact_comparison")


def _comparison_main(runner, report_key: str) -> int:
    try:
        result = asyncio.run(runner(
            user_id=os.environ.get("KAREN_CI_DUAL_USER_ID", ""),
            tenant_id=os.environ.get("KAREN_CI_DUAL_TENANT_ID", ""),
            model=os.environ.get("KAREN_CI_DUAL_MODEL", ""),
            authenticated_context=json.loads(os.environ.get("KAREN_CI_C3D_VALIDATED_PRINCIPAL", "null")),
        ))
    except Exception as exc:
        # Do not leak provider responses, identity, prompts or exception text.
        known = {
            "isolated_ci_approval_or_identity_missing",
            "ci_authenticated_principal_unverified",
            "calibration_revision_unverified",
            "reviewed_elicitation_opt_in_invalid",
            "reviewed_elicitation_inventory_invalid",
            "independent_strategy_execution_not_equivalent",
            "canonical_execution_plan_not_equivalent",
            "policy_scope_or_reasoning_authorization_denied",
        }
        code = str(exc)
        print(json.dumps({f"{report_key}_failure": {
            "status": "failed", "error_code": code if code in known else "unclassified",
            "error_type": type(exc).__name__,
        }}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps({report_key: result}, sort_keys=True))
    # A partially observed run is evidence, not successful diagnostic
    # completion. Mandatory acceptance remains independently authoritative.
    return 1 if result.get("stop_reason") is not None else 0


def main() -> int:
    try:
        result = asyncio.run(
            run_pair(
                user_id=os.environ.get("KAREN_CI_DUAL_USER_ID", ""),
                tenant_id=os.environ.get("KAREN_CI_DUAL_TENANT_ID", ""),
                model=os.environ.get("KAREN_CI_DUAL_MODEL", ""),
            )
        )
    except Exception as exc:
        # These exact constant diagnostic codes originate solely in the
        # audited acceptance script, not user/model/provider text. Unknown
        # exception messages never reach CI logs.
        public_codes = frozenset({
            "isolated_ci_approval_or_identity_missing",
            "policy_scope_or_reasoning_authorization_denied",
            "canonical_execution_plan_not_equivalent",
            "gateway_response_missing",
            "gateway_provenance_unverified",
            "gateway_policy_or_correlation_mismatch",
            "gateway_provider_unexpected",
            "gateway_selected_model_mismatch",
            "gateway_provenance_identity_mismatch",
            "gateway_response_source_unverified",
            "gateway_degraded_or_fallback",
            "gateway_model_budget_mismatch",
            "verifier_execution_receipt_missing",
            "premise_assessment_delivery_unverified",
            "direct_path_executed_unrequested_reasoning",
            "nonpersisted_strategy_receipt_was_promoted",
            "independent_strategy_execution_not_equivalent",
            "semantic_calibration_failed",
            "calibration_revision_unverified",
            "execution_deadline_exceeded",
        })
        reported = str(exc) if isinstance(exc, LiveStrategyProofError) else ""
        parts = reported.split(":", 1)
        stage = (
            parts[0]
            if len(parts) == 2
            and parts[0] in {"direct_response", "reasoned_response", "stream_verification", "semantic_calibration"}
            else "unclassified"
        )
        code = parts[-1] if parts[-1] in public_codes else "unclassified"
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error_code": code,
                    "execution_stage": stage,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    # Emit only the canonical transport logger at INFO in this disposable
    # proof process. Do not enable global provider/HTTP debug logging.
    transport_logger = logging.getLogger(
        "ai_karen_engine.core.model_runtime.provider_execution"
    )
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    transport_logger.addHandler(handler)
    transport_logger.setLevel(logging.INFO)
    transport_logger.propagate = False
    raise SystemExit(main())
