"""Regression tests for allow_user_model_switching policy enforcement."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
    PersonalModelAdmissionDenied,
)
from ai_karen_engine.persistence.repositories.chat_run_repository import (
    ChatRunLease,
    ChatRunModelSelection,
)
from ai_karen_engine.auth.models import UserData


def _make_request(
    *,
    roles: list[str],
    preferred_provider: str | None = None,
    preferred_model: str | None = None,
    lease_model_selection: ChatRunModelSelection | None = None,
    with_lease: bool = False,
) -> ChatExecutionRequest:
    user_id = str(uuid.uuid4())
    tenant_id = str(uuid.uuid4())
    conversation_id = str(uuid.uuid4())
    request_id = str(uuid.uuid4())
    correlation_id = str(uuid.uuid4())
    user = UserData(
        user_id=user_id,
        tenant_id=tenant_id,
        email="user@example.com",
        username="user",
        roles=roles,
        permissions=[],
    )
    ctx = ChatExecutionContext(
        user_id=user_id,
        tenant_id=tenant_id,
        session_id=f"sess-{uuid.uuid4().hex[:8]}",
        conversation_id=conversation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        roles=roles,
        permissions=[],
        authenticated_user=user,
    )
    lease = None
    if with_lease:
        lease = ChatRunLease(
            execution_id=str(uuid.uuid4()),
            lease_token="lease-tok-1",
            tenant_id=tenant_id,
            user_id=user_id,
            conversation_id=conversation_id,
            transport_run_id="run-1",
            request_id=request_id,
            correlation_id=correlation_id,
            submission_id="draft-v1-1",
            model_selection=lease_model_selection,
        )
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "hello"}],
        context=ctx,
        preferred_provider=preferred_provider,
        preferred_model=preferred_model,
        model_connection_scope="shared",
        runtime_run_lease=lease,
    )


@pytest.mark.asyncio
async def test_non_admin_durable_send_with_cleared_admission_preserves_binding():
    """When switching is disabled and AG-UI clears shared selection before durable admission,
    applying workspace defaults succeeds without breaking admitted_model_selection()."""
    req = _make_request(
        roles=["user"],
        preferred_provider=None,
        preferred_model=None,
        lease_model_selection=None,
        with_lease=True,
    )
    fake_settings = MagicMock()
    fake_settings.get_setting.side_effect = lambda key, default=None: (
        False if key == "llm_providers.allow_user_model_switching" else default
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    with (
        patch(
            "ai_karen_engine.services.formatting.settings_manager.get_settings_manager",
            return_value=fake_settings,
        ),
        patch(
            "ai_karen_engine.database.tenant_manager.load_tenant_workspace_model_settings",
            new=AsyncMock(
                return_value={
                    "provider": "ollama",
                    "model": "llama3",
                    "provider_models": {"ollama": "llama3"},
                }
            ),
        ),
        patch(
            "ai_karen_engine.core.model_runtime.provider_registry_service.get_provider_registry_service",
            return_value=SimpleNamespace(
                canonicalize_provider_id=lambda p: p,
                get_provider_endpoint=lambda p: SimpleNamespace(enabled=True),
            ),
        ),
    ):
        await runtime._apply_tenant_and_application_model_settings(req)

    assert req.preferred_provider == "ollama"
    assert req.preferred_model == "llama3"
    assert req.metadata.get("model_selection_policy") == "workspace_default_enforced"
    # Durable binding remains valid because lease.model_selection is None for shared scope.
    assert req.admitted_model_selection() is None


def test_admitted_model_selection_still_rejects_mismatched_binding():
    """Binding protection is not weakened: a mismatched non-None lease binding still raises."""
    req = _make_request(
        roles=["user"],
        preferred_provider="ollama",
        preferred_model="workspace-default",
        lease_model_selection=ChatRunModelSelection("shared", "openai", "gpt-4o", None),
        with_lease=True,
    )
    with pytest.raises(PersonalModelAdmissionDenied):
        req.admitted_model_selection()


@pytest.mark.asyncio
async def test_admin_can_still_switch_models_when_user_switching_disabled():
    """Administrators retain explicit shared model selection even when user switching is disabled."""
    req = _make_request(
        roles=["admin"],
        preferred_provider="openai",
        preferred_model="gpt-4o",
        with_lease=False,
    )
    fake_settings = MagicMock()
    fake_settings.get_setting.side_effect = lambda key, default=None: (
        False if key == "llm_providers.allow_user_model_switching" else default
    )
    runtime = ChatRuntime.__new__(ChatRuntime)
    with patch(
        "ai_karen_engine.services.formatting.settings_manager.get_settings_manager",
        return_value=fake_settings,
    ):
        await runtime._apply_tenant_and_application_model_settings(req)

    assert req.preferred_provider == "openai"
    assert req.preferred_model == "gpt-4o"
    assert "model_selection_policy" not in req.metadata
