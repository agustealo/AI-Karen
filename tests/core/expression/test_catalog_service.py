from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.ai_runtime.default_capabilities import register_default_capabilities
from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
from ai_karen_engine.core.expression import catalog_service as module
from ai_karen_engine.core.expression.catalog_service import ExpressionCatalogService
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext


@pytest.fixture
def harness(monkeypatch):
    tenant, actor = uuid4(), uuid4()
    principal = UserData(user_id=str(actor), tenant_id=str(tenant), roles=["user"])
    context = ChatExecutionContext(user_id=str(actor), tenant_id=str(tenant),
                                   authenticated_user=principal)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalar_one_or_none=lambda: tenant,
    )))
    committed = []

    @asynccontextmanager
    async def transaction(tenant_id, *, user_id):
        assert (tenant_id, user_id) == (str(tenant), str(actor))
        yield session
        committed.append(True)

    monkeypatch.setattr(module, "async_transaction_scope", transaction)
    fence = AsyncMock()
    monkeypatch.setattr(context, "revalidate_runtime_attachment_session", fence)
    account = SimpleNamespace(id=str(actor), tenant_id=str(tenant), roles=["user"])
    auth = SimpleNamespace(lock_user_account_in_transaction=AsyncMock(return_value=account))
    monkeypatch.setattr(module, "get_auth_service", AsyncMock(return_value=auth))
    registry = register_default_capabilities(CapabilityRegistry())
    monkeypatch.setattr(module, "get_capability_registry", lambda: registry)
    repo = SimpleNamespace(put=AsyncMock(side_effect=lambda session, *, record, actor_id,
        expected_version: record), list_visible=AsyncMock(return_value=()))
    return context, account, session, fence, repo, committed


def fields(**changes):
    return dict(scope="personal", expression_id="editorial", expected_version=0,
                name="Editorial", purpose="Draft original text",
                required_capabilities=("text.generate",), optional_capabilities=(),
                enabled=False) | changes


@pytest.mark.asyncio
async def test_own_write_uses_original_session_and_commits(harness):
    context, account, session, fence, repo, committed = harness
    saved = await ExpressionCatalogService(repo).put(context=context, **fields())
    assert saved.definition.version == 1
    assert str(saved.user_id) == context.user_id
    fence.assert_awaited_once_with(db_session=session)
    assert committed == [True]
    assert repo.put.await_count == 1


@pytest.mark.asyncio
async def test_user_cannot_manage_workspace_and_downgrade_wins(harness):
    context, account, _, _, repo, committed = harness
    service = ExpressionCatalogService(repo)
    with pytest.raises(PermissionError):
        await service.put(context=context, **fields(scope="workspace"))
    context.authenticated_user.roles = ["admin"]
    with pytest.raises(PermissionError):
        await service.put(context=context, **fields(scope="workspace"))
    assert not committed and not repo.put.await_count
    account.roles = ["admin"]
    saved = await service.put(context=context, **fields(scope="workspace"))
    assert saved.scope == "workspace" and saved.user_id is None


@pytest.mark.asyncio
async def test_revoked_session_never_touches_repository(harness):
    context, _, _, fence, repo, committed = harness
    fence.side_effect = PermissionError("revoked")
    with pytest.raises(PermissionError):
        await ExpressionCatalogService(repo).put(context=context, **fields())
    assert not repo.put.await_count and not committed


@pytest.mark.asyncio
async def test_capability_and_system_mutation_denied(harness):
    context, _, _, _, repo, committed = harness
    for invalid in (fields(expression_id="conversation"), fields(expression_id="automatic"),
                    fields(required_capabilities=("video.generate",))):
        with pytest.raises(ValueError):
            await ExpressionCatalogService(repo).put(context=context, **invalid)
    assert not repo.put.await_count and not committed


@pytest.mark.asyncio
async def test_list_reports_foundational_definition_from_system(harness):
    context, _, _, fence, repo, committed = harness
    records = await ExpressionCatalogService(repo).list_visible(context=context)
    assert {(row.scope, row.definition.expression_id) for row in records} == {
        ("system", name) for name in ("conversation", "coding", "reasoning", "decision", "research", "image-analysis")
    }
    assert fence.await_count == 1 and committed == [True]


@pytest.mark.asyncio
async def test_role_management_readback_intersects_current_and_original_roles(harness):
    from ai_karen_engine.core.expression.catalog import ScopedExpression
    from ai_karen_engine.core.expression.contracts import ExpressionDefinition

    context, account, _, _, repo, _ = harness
    service = ExpressionCatalogService(repo)
    repo.read_preference_containers = AsyncMock(return_value=({}, {}))
    base = dict(context=context, definition_scope="system", expression_id="coding")
    personal = await service.get_preferences(**base)
    assert personal.can_manage_personal and not personal.can_manage_workspace
    context.authenticated_user.roles = ["admin", "user"]
    # An already-issued admin claim is insufficient after demotion.
    demoted = await service.get_preferences(**base)
    assert demoted.can_manage_personal and not demoted.can_manage_workspace
    account.roles = ["admin", "user"]
    workspace = await service.get_preferences(**base)
    assert workspace.can_manage_personal and workspace.can_manage_workspace
    from uuid import UUID
    repo.get_visible_for_binding = AsyncMock(return_value=ScopedExpression(
        ExpressionDefinition("editorial", 1, "Editorial", "Write"),
        "personal", UUID(context.tenant_id), UUID(context.user_id),
    ))
    restricted = await service.get_preferences(context=context, definition_scope="personal",
                                               expression_id="editorial")
    assert restricted.can_manage_personal and not restricted.can_manage_workspace


@pytest.mark.asyncio
async def test_discovery_survives_missing_optional_capability_registration(harness, monkeypatch):
    context, _, _, fence, repo, committed = harness
    registry = CapabilityRegistry()
    monkeypatch.setattr(module, "get_capability_registry", lambda: registry)
    records = await ExpressionCatalogService(repo).list_visible(context=context)
    assert {row.definition.expression_id for row in records} == {
        "conversation", "coding", "reasoning", "decision", "research", "image-analysis"
    }
    assert fence.await_count == 1 and committed == [True]
    # Discovery must not relax validation of newly authored references.
    with pytest.raises(ValueError):
        await ExpressionCatalogService(repo).put(context=context, **fields())
    assert not repo.put.await_count
