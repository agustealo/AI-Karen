"""A standalone decision takes its duration from the configured policy default.

The standalone branch used a second hardcoded literal (``ExecutionBudget().max_duration_ms``
= 30000) instead of the installed ``expression.policies.default_timeout_ms`` that the
model-call branch already honours. With the shipped default (120000) that clamped
authorized execution to a quarter of the policy's own budget, and it is what made the
real-model qualification proof abort every attempt at ~30s on a CPU host where a single
pass took 36.9s.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.core.runtime.policy import runtime_policy as policy_module


def _decision(**overrides) -> policy_module.PolicyDecision:
    payload = {
        "decision_id": "decision-1",
        "policy_version": "test",
        "allowed": True,
    }
    payload.update(overrides)
    return policy_module.PolicyDecision(**payload)


def test_standalone_decision_uses_the_configured_default(monkeypatch) -> None:
    monkeypatch.setattr(
        policy_module, "resolve_default_execution_budget_ms", lambda: 120000
    )

    decision = _decision(runtime_constraints={}, resource_constraints=None)

    assert decision.authorized_duration_ms == 120000
    assert decision.authorized_budget().max_duration_ms == 120000


def test_standalone_decision_no_longer_uses_the_hardcoded_constant(monkeypatch) -> None:
    monkeypatch.setattr(
        policy_module, "resolve_default_execution_budget_ms", lambda: 45000
    )

    decision = _decision(runtime_constraints={}, resource_constraints=None)

    assert decision.authorized_duration_ms == 45000
    assert decision.authorized_duration_ms != 30000


def test_an_explicit_duration_still_wins(monkeypatch) -> None:
    monkeypatch.setattr(
        policy_module, "resolve_default_execution_budget_ms", lambda: 120000
    )

    decision = _decision(runtime_constraints={"max_duration_ms": 8000})

    assert decision.authorized_duration_ms == 8000


def test_missing_budget_stays_denied(monkeypatch) -> None:
    monkeypatch.setattr(
        policy_module, "resolve_default_execution_budget_ms", lambda: 120000
    )

    denied = policy_module.PolicyDecision(
        policy_version="test", decision_id="d", allowed=False
    )

    assert denied.authorized_duration_ms == 0


@pytest.mark.parametrize("configured", [0, 5000, 120000])
def test_the_configured_value_is_honoured_within_the_ceiling(configured, monkeypatch) -> None:
    monkeypatch.setattr(
        policy_module, "resolve_default_execution_budget_ms", lambda: configured
    )

    decision = _decision(runtime_constraints={}, resource_constraints=None)

    assert decision.authorized_duration_ms == min(
        configured, policy_module.MAX_EXECUTION_TIMEOUT_MS
    )
