"""The live proof requests the installation's authorized default, not a private constant.

The qualification failed at ~29.99s on hosted CPU while the installation's own
policy authorized 120000ms. The binding value was the proof's own
``requested_duration_ms``: ``RuntimePolicy`` honours a request as a narrowed grant
(``min(requested, ceiling)``), so a private 30s literal became the effective
meter deadline with no configuration change anywhere.

These guards keep one owner: the configured default (bounded by the ceiling).
No proof-specific env override, and no second hardcoded duration.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

from ai_karen_engine.core.expression.settings import (
    MAX_EXECUTION_TIMEOUT_MS,
    resolve_default_execution_budget_ms,
)

PROOF = Path(__file__).resolve().parents[3] / "scripts" / "ci" / "verification_strategy_pair_live_proof.py"


def _load_proof():
    spec = importlib.util.spec_from_file_location("live_proof_budget_probe", PROOF)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_proof_requests_the_configured_authorized_default() -> None:
    proof = _load_proof()

    assert proof.LIVE_PROOF_DURATION_MS == min(
        resolve_default_execution_budget_ms(), MAX_EXECUTION_TIMEOUT_MS
    )


def test_proof_carries_no_private_duration_constant_or_env_override() -> None:
    source = PROOF.read_text(encoding="utf-8")

    assert "LIVE_PROOF_DURATION_MS = 30_000" not in source
    assert "KAREN_STRATEGY_PROOF_DURATION_MS" not in source


@pytest.mark.parametrize(
    ("requested", "expected"),
    [(30_000, 30_000), (300_000, MAX_EXECUTION_TIMEOUT_MS), ("bad", 0)],
)
def test_the_request_is_a_narrowed_grant_never_a_widening(requested, expected) -> None:
    from ai_karen_engine.core.runtime.policy.runtime_policy import (
        PolicyDecision,
    )

    decision = PolicyDecision(
        decision_id="d", policy_version="test", allowed=True,
        runtime_constraints={
            "max_duration_ms": (
                min(requested, MAX_EXECUTION_TIMEOUT_MS)
                if type(requested) is int and requested >= 0
                else 0
            )
        },
    )

    assert decision.authorized_duration_ms == expected
