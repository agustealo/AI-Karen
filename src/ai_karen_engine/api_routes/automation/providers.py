"""Authenticated HTTP routes for pluggable automation providers (KAS-EXT-02)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.extensions.automation.contracts import AutomationProviderKind
from ai_karen_engine.extensions.automation.gateway import get_automation_gateway

router = APIRouter(prefix="/automation/providers", tags=["automation-providers"])


class ProviderSelectionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_provider_id: Optional[str] = Field(
        default=None, min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )
    workflow_provider_id: Optional[str] = Field(
        default=None, min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )


def _require_tenant(user: UserData) -> str:
    tenant_id = str(getattr(user, "tenant_id", "") or "").strip()
    if not tenant_id or tenant_id == "default":
        raise HTTPException(status_code=403, detail="explicit_tenant_required")
    return tenant_id


@router.get("")
async def list_automation_providers(
    user: UserData = Depends(get_current_user),
) -> Dict[str, Any]:
    tenant_id = _require_tenant(user)
    gateway = get_automation_gateway()
    providers = gateway.list_providers()
    selection = gateway.get_selection(tenant_id)
    return {
        "selection": selection.model_dump(),
        "providers": [
            {
                "provider_id": p.provider_id,
                "kind": p.kind.value,
                "display_name": p.display_name,
                "deployment": p.deployment,
                "first_party": p.first_party,
                "enabled": p.enabled,
                "status": p.status,
                "capabilities": p.capabilities,
            }
            for p in providers
        ],
    }


@router.get("/capabilities")
async def discover_workflow_capabilities(
    user: UserData = Depends(get_current_user),
) -> Dict[str, Any]:
    tenant_id = _require_tenant(user)
    gateway = get_automation_gateway()
    selection = gateway.get_selection(tenant_id)
    if selection.workflow_provider_id != "karen-jobs":
        raise HTTPException(status_code=400, detail="unsupported_workflow_provider")
    conn = gateway.connection_for(
        tenant_id=tenant_id,
        provider_id="karen-jobs",
        kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
    )
    descriptors = await gateway.native_workflow_provider().discover_capabilities(
        connection=conn, user=user
    )
    return {
        "provider_id": selection.workflow_provider_id,
        "capabilities": [d.model_dump() for d in descriptors],
    }


@router.get("/workflows")
async def list_normalized_workflows(
    user: UserData = Depends(get_current_user),
) -> Dict[str, Any]:
    tenant_id = _require_tenant(user)
    gateway = get_automation_gateway()
    selection = gateway.get_selection(tenant_id)
    if selection.workflow_provider_id != "karen-jobs":
        raise HTTPException(status_code=400, detail="unsupported_workflow_provider")
    conn = gateway.connection_for(
        tenant_id=tenant_id,
        provider_id="karen-jobs",
        kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
    )
    workflows = await gateway.native_workflow_provider().list_workflows(
        connection=conn, user=user
    )
    return {
        "provider_id": selection.workflow_provider_id,
        "workflows": [wf.model_dump() for wf in workflows],
    }


@router.put("/selection")
async def update_automation_provider_selection(
    body: ProviderSelectionUpdateRequest,
    user: UserData = Depends(get_current_user),
) -> Dict[str, Any]:
    tenant_id = _require_tenant(user)
    if not get_rbac_manager().has_permission(user, Permission.ADMIN_PROVIDERS_MANAGE):
        raise HTTPException(status_code=403, detail="automation_provider_selection_forbidden")
    gateway = get_automation_gateway()
    try:
        updated = gateway.update_selection(
            tenant_id=tenant_id,
            task_provider_id=body.task_provider_id,
            workflow_provider_id=body.workflow_provider_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"selection": updated.model_dump(), "migrated_existing_records": False}
