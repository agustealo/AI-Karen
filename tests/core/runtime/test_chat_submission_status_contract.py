"""Governed chat submission status and connection-observation contracts.

Team-visible pin of the exact read contracts the governed chat send path
depends on BEFORE any model execution (incident record: PR #1605 comments,
2026-12-18): the admission absence receipt the UI requires before sending,
the exact observation envelope behind ``validSubmissionStatus``, the
default status view's honest 404 for a never-admitted submission, the
connection-observation receipt the CopilotKit proxy revalidates with
``parseConnectionObservation``, and the run-ledger repository's honest
``not_admitted`` tuple plus exact selection projection round-trip.

These are the server-side counterparts of the client contracts in
``KarenCopilotControlledChat.tsx`` and the proxy validation in
``_lib/owned-run-stop.ts``/``_lib/chat-model-connection.ts``. A mismatch
on any of them is what surfaces to users as "Karen could not verify the
draft connection. No message was sent." or the honest recovery feedback
"No existing submission could be verified. This does not confirm that no
run exists.".

Route-level only: the real ``ChatRunCoordinator`` principal fencing and
the PostgreSQL ledger semantics are separate contracts (no database, no
engine, no production behavior change here).

GitHub code search is unreliable on this repository (documented in
#1605); every claim below was made by reading the live files directly.
"""

from __future__ import annotations

import json
from contextlib import ExitStack, asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.chat.runtime import (
    get_ag_ui_chat_submission_status,
)
from ai_karen_engine.config.runtime import RuntimeSettings
from ai_karen_engine.persistence.repositories.chat_run_repository import (
    ChatRunModelSelection,
    SqlChatRunRepository,
)

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER = "11111111-1111-1111-1111-111111111111"
CONVERSATION = "22222222-2222-2222-2222-222222222222"
SUBMISSION = "draft-v1-7"
PREDECESSOR = "draft-v1-6"
TRANSPORT_RUN = "agui-run-1"

USER_PRINCIPAL = {
    "user_id": USER,
    "tenant_id": TENANT,
    "roles": ["user"],
    "permissions": [],
}


# ---------------------------------------------------------------------------
# Fixtures (mirror route-level conventions; no database, no engine)
# ---------------------------------------------------------------------------


def _settings(*, bridge: bool = True, durable: bool = True) -> RuntimeSettings:
    settings = RuntimeSettings()
    settings.features.enable_ag_ui_bridge = bridge
    settings.features.enable_ag_ui_durable_runs = durable
    return settings


def _coordinator(**returns) -> SimpleNamespace:
    return SimpleNamespace(
        **{name: AsyncMock(return_value=value) for name, value in returns.items()}
    )


def _route(settings: RuntimeSettings, coordinator):
    """Patch the two runtime-module authorities and hand back their stack."""
    stack = ExitStack()
    stack.enter_context(patch(
        "ai_karen_engine.api_routes.chat.runtime.get_runtime_settings",
        return_value=settings,
    ))
    stack.enter_context(patch(
        "ai_karen_engine.api_routes.chat.runtime.get_chat_run_coordinator",
        return_value=coordinator,
    ))
    return stack


def _body(response) -> dict:
    assert response.status_code == 200
    return json.loads(response.body)


def _read_route(view, *, submission_id: str = SUBMISSION, settings=None, coordinator):
    stack = _route(settings or _settings(), coordinator)
    with stack:
        return get_ag_ui_chat_submission_status(
            thread_id=CONVERSATION,
            submission_id=submission_id,
            user=USER_PRINCIPAL,
            view=view,
        )


# ---------------------------------------------------------------------------
# Admission view: the exact absence receipt the UI requires before sending
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admission_view_attests_absence_with_exact_two_key_receipt() -> None:
    """A never-admitted submission yields exactly {submissionId, status}.

    The proxy forwards this verbatim and the client's
    ``validSubmissionAbsence`` accepts only a two-key object with
    ``status == 'not_admitted'``; any third key must be rejected as
    unusable evidence rather than guessed into an admission.
    """
    response = await _read_route(
        "admission",
        coordinator=_coordinator(read_submission_status=None),
    )
    body = _body(response)
    assert set(body) == {"submissionId", "status"}
    assert body == {"submissionId": SUBMISSION, "status": "not_admitted"}


@pytest.mark.asyncio
async def test_submission_view_projects_exact_observation_envelope() -> None:
    """An admitted submission exposes only the fixed observation fields."""
    row = {
        "status": "running",
        "cancel_requested": False,
        "cancellation_confirmed": False,
        "runId": TRANSPORT_RUN,
        "submissionId": SUBMISSION,
    }
    response = await _read_route(
        "admission",
        coordinator=_coordinator(read_submission_status=row),
    )
    body = _body(response)
    assert set(body) == {
        "status", "cancel_requested", "cancellation_confirmed",
        "runId", "submissionId",
    }
    assert body["runId"] == TRANSPORT_RUN
    assert body["submissionId"] == SUBMISSION
    assert body["cancel_requested"] is False
    assert body["cancellation_confirmed"] is False


@pytest.mark.asyncio
async def test_submission_view_fail_closed_on_unverifiable_ledger_row() -> None:
    """A ledger row missing its typed boolean facts is never projected."""
    coordinator = _coordinator(
        read_submission_status={"status": "running", "runId": TRANSPORT_RUN,
                                "submissionId": SUBMISSION},
    )
    with pytest.raises(HTTPException) as excinfo:
        await _read_route("admission", coordinator=coordinator)
    assert excinfo.value.status_code == 503
    assert excinfo.value.detail == "Chat run status unavailable"


# ---------------------------------------------------------------------------
# Default status view (recovery scan): honest absence, never a guessed run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_view_honestly_404s_a_never_admitted_submission() -> None:
    """Without an exact ledger row the default view denies, not implies.

    This is the server side of the UI's honest recovery feedback: absence
    is attestable only through the admission view; the unviewed read must
    NOT manufacture a not_admitted-looking success.
    """
    with pytest.raises(HTTPException) as excinfo:
        await _read_route(
            None,
            coordinator=_coordinator(read_submission_status=None),
        )
    assert excinfo.value.status_code == 404
    assert excinfo.value.detail == "Chat run unavailable"


@pytest.mark.asyncio
async def test_default_view_rejects_malformed_submission_identity() -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _read_route(
            None,
            submission_id="not a valid id!",
            coordinator=_coordinator(),
        )
    assert excinfo.value.status_code == 422
    assert excinfo.value.detail == "Invalid run identity"


# ---------------------------------------------------------------------------
# Connection observation view (the read behind the draft-connection banner)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge,durable", [(False, True), (True, False), (False, False)])
async def test_connection_view_requires_both_durable_flags(bridge, durable) -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _read_route(
            "connection",
            settings=_settings(bridge=bridge, durable=durable),
            coordinator=_coordinator(),
        )
    assert excinfo.value.status_code == 404
    assert excinfo.value.detail == "Connection recovery unavailable"


@pytest.mark.asyncio
async def test_connection_view_returns_honest_not_admitted_observation() -> None:
    """The exact receipt shape ``parseConnectionObservation`` must accept."""
    response = await _read_route(
        "connection",
        coordinator=_coordinator(
            read_submission_model_connection={
                "binding_source": "not_admitted",
                "source_submission_id": None,
                "model_connection_selection": None,
                "connection_check": "not_applicable",
            },
        ),
    )
    body = _body(response)
    assert set(body) == {
        "submissionId", "binding_source", "source_submission_id",
        "model_connection_selection", "connection_check",
    }
    assert body == {
        "submissionId": SUBMISSION,
        "binding_source": "not_admitted",
        "source_submission_id": None,
        "model_connection_selection": None,
        "connection_check": "not_applicable",
    }


@pytest.mark.asyncio
async def test_connection_view_projects_exact_shared_selection_receipt() -> None:
    """An admitted shared locator round-trips through ChatRunModelSelection."""
    selection = ChatRunModelSelection(
        "shared", "ollama-local", "qwen3:4b-instruct", None,
    )
    response = await _read_route(
        "connection",
        coordinator=_coordinator(
            read_submission_model_connection={
                "binding_source": "admitted",
                "source_submission_id": SUBMISSION,
                "model_connection_selection": selection.to_json(),
                "connection_check": "not_applicable",
            },
        ),
    )
    body = _body(response)
    assert body["binding_source"] == "admitted"
    assert body["source_submission_id"] == SUBMISSION
    assert body["model_connection_selection"] == {
        "scope": "shared",
        "provider": "ollama-local",
        "model": "qwen3:4b-instruct",
        "credential_id": None,
    }
    assert body["connection_check"] == "not_applicable"


@pytest.mark.asyncio
async def test_connection_view_fail_closed_on_foreign_admission_identity() -> None:
    """An 'admitted' source pointing at another submission is not evidence."""
    selection = ChatRunModelSelection("shared", "ollama-local", "m", None)
    with pytest.raises(HTTPException) as excinfo:
        await _read_route(
            "connection",
            coordinator=_coordinator(
                read_submission_model_connection={
                    "binding_source": "admitted",
                    "source_submission_id": PREDECESSOR,
                    "model_connection_selection": selection.to_json(),
                    "connection_check": "not_applicable",
                },
            ),
        )
    assert excinfo.value.status_code == 503
    assert excinfo.value.detail == "Connection recovery unavailable"


@pytest.mark.asyncio
async def test_connection_view_rejects_non_draft_submission_identity() -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _read_route(
            "connection",
            submission_id="run-123",
            coordinator=_coordinator(),
        )
    assert excinfo.value.status_code == 422
    assert excinfo.value.detail == "Invalid draft identity"


# ---------------------------------------------------------------------------
# Run-ledger repository: honest not_admitted tuple and exact projection
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, row) -> None:
        self._row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self._row


class _FakeSession:
    def __init__(self, row) -> None:
        self._row = row

    async def execute(self, *_args, **_kwargs):
        return _FakeResult(self._row)


def _fake_scope(row):
    @asynccontextmanager
    async def scope(tenant_id, user_id=None):
        yield _FakeSession(row)

    return scope


def _read_connection(submission_id: str):
    return SqlChatRunRepository().read_submission_model_connection(
        tenant_id=TENANT,
        user_id=USER,
        conversation_id=CONVERSATION,
        submission_id=submission_id,
    )


@pytest.mark.asyncio
async def test_repository_reports_honest_not_admitted_without_ledger_row() -> None:
    """No exact row means ('not_admitted', None, None) — never a raise."""
    with patch(
        "ai_karen_engine.persistence.repositories.chat_run_repository"
        ".async_transaction_scope",
        _fake_scope(None),
    ):
        result = await _read_connection(SUBMISSION)
    assert result == ("not_admitted", None, None)


@pytest.mark.asyncio
async def test_repository_round_trips_exact_admitted_selection() -> None:
    selection = ChatRunModelSelection(
        "shared", "ollama-local", "qwen3:4b-instruct", None,
    )
    row = {
        "submission_id": SUBMISSION,
        "selection_json": selection.to_json(),
    }
    with patch(
        "ai_karen_engine.persistence.repositories.chat_run_repository"
        ".async_transaction_scope",
        _fake_scope(row),
    ):
        source, source_id, parsed = await _read_connection(SUBMISSION)
    assert source == "admitted"
    assert source_id == SUBMISSION
    assert parsed == selection
    assert parsed.scope == "shared" and parsed.credential_id is None


@pytest.mark.asyncio
async def test_repository_fail_closed_on_corrupted_selection_projection() -> None:
    corrupted = json.dumps({
        "scope": "shared", "provider": "ollama-local",
        "model": "qwen3:4b-instruct", "credential_id": None, "extra": 1,
    })
    row = {"submission_id": SUBMISSION, "selection_json": corrupted}
    with patch(
        "ai_karen_engine.persistence.repositories.chat_run_repository"
        ".async_transaction_scope",
        _fake_scope(row),
    ):
        with pytest.raises(RuntimeError, match="invalid_durable_model_connection"):
            await _read_connection(SUBMISSION)


@pytest.mark.asyncio
async def test_repository_rejects_non_draft_submission_identity() -> None:
    with pytest.raises(ValueError, match="invalid_chat_submission_id"):
        await _read_connection("run-123")


# ---------------------------------------------------------------------------
# ChatRunModelSelection: the locator contract both sides share
# ---------------------------------------------------------------------------


def test_model_selection_json_is_the_exact_four_key_projection() -> None:
    personal_uuid = "c9a2f26e-1111-4111-8111-111111111111"
    selection = ChatRunModelSelection(
        "personal", "ollama-local", "qwen3:4b-instruct", __import__("uuid").UUID(personal_uuid),
    )
    payload = json.loads(selection.to_json())
    assert set(payload) == {"scope", "provider", "model", "credential_id"}
    assert payload["credential_id"] == personal_uuid


@pytest.mark.parametrize(
    "kwargs",
    [
        # shared scope must never carry a credential locator
        {"scope": "shared", "provider": "openai", "model": "gpt-4o-mini",
         "credential_id": "not-none"},
        # personal scope requires a real non-zero UUID locator
        {"scope": "personal", "provider": "openai", "model": "gpt-4o-mini",
         "credential_id": None},
        # 'auto' is never an explicit connection
        {"scope": "shared", "provider": "auto", "model": "gpt-4o-mini",
         "credential_id": None},
        {"scope": "shared", "provider": "openai", "model": "auto",
         "credential_id": None},
    ],
)
def test_model_selection_rejects_ambiguous_locators(kwargs) -> None:
    with pytest.raises(ValueError, match="invalid_chat_run_model_selection"):
        ChatRunModelSelection(**kwargs)
