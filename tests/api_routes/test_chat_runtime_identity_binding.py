"""Regression tests for verified chat execution identity in observability context.

Background: ``RuntimeLoggingMiddleware`` binds only correlation/request
identifiers into the platform observability context. Runtime execution
evidence (outcome receipts, operational learning) therefore persisted with an
empty ``tenant_id`` and the ``OutcomeStore`` correctly rejected every write
(``OutcomeStoreError: Explicit tenant_id is required for outcome
persistence``). The canonical chat route context builder must merge the
authenticated, verified scope into the observability context so scoped
evidence is owner-bound. It must never synthesize identity beyond the
authenticated request.
"""

from __future__ import annotations

import pytest

from ai_karen_engine.api_routes.chat.runtime import _execution_context
from ai_karen_engine.platform.observability.context import (
    clear_correlation_context,
    get_correlation_context,
)


AUTH_USER = {
    "user_id": "faaf997c-d8bd-42be-997f-95f51718b6b0",
    "tenant_id": "ca522123-fa15-4e0b-ae5c-1929b726b73d",
    "roles": ["user"],
    "permissions": [],
}


@pytest.fixture(autouse=True)
def _clean_observability_context():
    clear_correlation_context()
    yield
    clear_correlation_context()


def _build_context(**overrides):
    return _execution_context(
        user={**AUTH_USER, **overrides.get("user", {})},
        session_id=overrides.get("session_id", "sess-1"),
        conversation_id=overrides.get("conversation_id", None),
        request_id=overrides.get("request_id", "req-1"),
        correlation_id=overrides.get("correlation_id", "corr-1"),
    )


def test_execution_context_binds_verified_identity_into_observability_context() -> None:
    _build_context(conversation_id="conv-1")

    observed = get_correlation_context()
    assert observed.tenant_id == AUTH_USER["tenant_id"]
    assert observed.user_id == AUTH_USER["user_id"]
    assert observed.session_id == "sess-1"
    assert observed.conversation_id == "conv-1"
    assert observed.request_id == "req-1"
    assert observed.correlation_id == "corr-1"


def test_execution_context_preserves_ingress_correlation_while_binding_identity() -> None:
    """The middleware binds correlation/request first; the merge must keep them."""
    from ai_karen_engine.platform.observability.context import (
        bind_correlation_context,
    )

    bind_correlation_context(
        request_id="ingress-request",
        correlation_id="ingress-correlation",
    )
    _build_context(request_id="req-2", correlation_id="corr-2", conversation_id=None)

    observed = get_correlation_context()
    assert observed.tenant_id == AUTH_USER["tenant_id"]
    assert observed.user_id == AUTH_USER["user_id"]
    assert observed.request_id == "req-2"
    assert observed.correlation_id == "corr-2"
    assert observed.session_id == "sess-1"


def test_execution_context_without_identity_does_not_bind_any_scope() -> None:
    """Missing authenticated identity must fail closed and bind nothing."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        _build_context(user={"user_id": "", "tenant_id": ""})

    assert excinfo.value.status_code == 401
    observed = get_correlation_context()
    assert observed.tenant_id is None
    assert observed.user_id is None


def test_outcome_payload_from_bound_context_carries_explicit_tenant() -> None:
    """The recorder's payload must be tenant-scoped when built inside the bound
    request context; the store rejects evidence without explicit ownership."""
    from ai_karen_engine.core.runtime.outcome.contracts import ExecutionStatus
    from ai_karen_engine.core.runtime.outcome.recorder import OutcomeRecorder
    from ai_karen_engine.core.runtime.outcome.store import PostgresOutcomeStore

    _build_context(conversation_id="conv-3")
    recorder = OutcomeRecorder(store=None)
    payload = recorder._execution_payload(
        status=ExecutionStatus.SUCCESS,
    )

    assert payload["tenant_id"] == AUTH_USER["tenant_id"]
    assert payload["user_id"] == AUTH_USER["user_id"]
    # The exact store-side guard that rejected unscoped evidence previously.
    assert PostgresOutcomeStore._require_tenant(payload.get("tenant_id")) == (
        AUTH_USER["tenant_id"]
    )
