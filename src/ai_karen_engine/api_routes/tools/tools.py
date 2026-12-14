"""
FastAPI routes for Tool service integration.
"""

from datetime import datetime
import logging
from typing import Any, Dict, List, Optional

from ai_karen_engine.auth.rbac_middleware import (
    Permission, get_rbac_manager, require_permission,
)
from ai_karen_engine.core.services.dependencies import (
    get_current_tenant_id,
    bypass_user_context_func,
    get_tool_service,
)
from ai_karen_engine.core.errors.handlers import handle_api_exception
from ai_karen_engine.services.tooling.tool_service import BaseTool, ToolInput, ToolService, ToolStatus
from ai_karen_engine.utils.dependency_checks import import_fastapi, import_pydantic

APIRouter, Depends, HTTPException, Query = import_fastapi(
    "APIRouter", "Depends", "HTTPException", "Query"
)
BaseModel, Field = import_pydantic("BaseModel", "Field")

router = APIRouter(tags=["tools"])
logger = logging.getLogger(__name__)


async def _require_platform_tool_diagnostics(
    user=Depends(require_permission(Permission.ADMIN_RUNTIME_READ)),
):
    """Process-wide tool state is not tenant-scoped."""
    if not user.get("user_id") or not get_rbac_manager().has_super_admin_role(user):
        raise HTTPException(status_code=403, detail="Platform administrator required")
    return user


# Alias core dependencies for convenience
get_current_user = bypass_user_context_func
get_current_tenant = get_current_tenant_id


# Request/Response Models
class ExecuteToolRequest(BaseModel):
    """Request model for tool execution."""

    tool_name: str = Field(..., description="Name of tool to execute")
    parameters: Dict[str, Any] = Field(
        default_factory=dict, description="Tool parameters"
    )
    user_context: Optional[Dict[str, Any]] = Field(
        None, description="Deprecated client context; server supplies tool identity"
    )


class ToolInfoResponse(BaseModel):
    """Response model for tool information."""

    name: str
    description: str
    category: str
    parameters: Dict[str, Any]
    return_type: str
    examples: List[Dict[str, Any]] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    version: str = "1.0.0"
    author: str = "AI Karen"
    enabled: bool = True


class ToolExecutionResponse(BaseModel):
    """Response model for tool execution."""

    success: bool
    result: Any
    error: Optional[str] = None
    execution_time: float
    metadata: Optional[Dict[str, Any]] = None
    tool_name: str
    timestamp: str


class ToolListResponse(BaseModel):
    """Response model for tool list."""

    tools: List[ToolInfoResponse]
    total_count: int
    categories: List[str]


class ToolSchemaResponse(BaseModel):
    """Response model for tool schema."""

    tool_name: str
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]
    description: str
    examples: List[Dict[str, Any]]


class ToolMetricsResponse(BaseModel):
    """Response model for tool metrics."""

    total_tools: int
    total_executions: int
    successful_executions: int
    failed_executions: int
    average_execution_time: float
    tools_by_category: Dict[str, int]
    most_used_tools: List[Dict[str, Any]]
    recent_executions: List[Dict[str, Any]]


@router.get("/", response_model=ToolListResponse)
async def list_tools(
    category: Optional[str] = Query(None, description="Filter by category"),
    tool_service: ToolService = Depends(get_tool_service),
):
    """List all available tools."""
    try:
        tool_names = tool_service.list_tools()
        tools = []
        categories = set()

        for tool_name in tool_names:
            tool_info = await _get_tool_info(tool_service, tool_name)
            if tool_info:
                if not category or tool_info.category.lower() == category.lower():
                    tools.append(tool_info)
                categories.add(tool_info.category)

        return ToolListResponse(
            tools=tools, total_count=len(tools), categories=sorted(list(categories))
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("tool.catalog_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Tool catalog unavailable") from None


@router.post("/{tool_name}/execute", response_model=ToolExecutionResponse)
async def execute_tool(
    tool_name: str,
    request: ExecuteToolRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
    tenant_id: str = Depends(get_current_tenant),
    tool_service: ToolService = Depends(get_tool_service),
):
    """Execute a tool with given parameters."""
    try:
        # Never derive tool identity or session from caller-supplied context.
        # This compatibility route has no verified execution-session binding,
        # so its ToolInput deliberately remains ineligible for result caching.
        actor = current_user["user_id"]
        tool_input = ToolInput(
            tool_name=tool_name,
            parameters=request.parameters,
            user_id=actor,
            user_context={
                "user_id": actor,
                "tenant_id": tenant_id,
                "roles": list(current_user.get("roles", [])),
            },
        )

        # Execute the tool
        start_time = datetime.utcnow()
        result = await tool_service.execute_tool(tool_input)

        return ToolExecutionResponse(
            success=result.success,
            result=result.result,
            error=result.error,
            execution_time=result.execution_time,
            metadata=result.metadata,
            tool_name=tool_name,
            timestamp=start_time.isoformat(),
        )

    except Exception as e:
        return handle_api_exception(e, "Failed to execute tool")


@router.get("/{tool_name}/schema", response_model=ToolSchemaResponse)
async def get_tool_schema(
    tool_name: str, tool_service: ToolService = Depends(get_tool_service)
):
    """Get input/output schema for a tool."""
    try:
        if tool_name not in tool_service.list_tools():
            raise HTTPException(status_code=404, detail=f"Tool {tool_name} not found")

        # Get tool instance to extract schema information
        tool_instance = tool_service.tools.get(tool_name)
        if not tool_instance:
            raise HTTPException(
                status_code=404, detail=f"Tool {tool_name} not available"
            )

        # Extract schema information
        input_schema = _get_tool_input_schema(tool_instance)
        output_schema = _get_tool_output_schema(tool_instance)
        description = getattr(tool_instance, "__doc__", f"Tool: {tool_name}")
        examples = _get_tool_examples(tool_instance)

        return ToolSchemaResponse(
            tool_name=tool_name,
            input_schema=input_schema,
            output_schema=output_schema,
            description=description,
            examples=examples,
        )

    except HTTPException:
        raise
    except Exception as e:
        return handle_api_exception(e, "Failed to get tool schema")


@router.get("/categories")
async def get_tool_categories(tool_service: ToolService = Depends(get_tool_service)):
    """Return counts of registered tools by authoritative metadata category."""
    try:
        categories: Dict[str, int] = {}
        for tool_name in tool_service.list_tools():
            metadata = tool_service.get_tool_metadata(tool_name)
            if metadata is None:
                raise HTTPException(status_code=503, detail="Tool catalog changed; retry")
            category = metadata.category.value
            categories[category] = categories.get(category, 0) + 1

        return {
            "categories": sorted(categories),
            "category_counts": categories,
            "total_categories": len(categories),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("tool.catalog_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Tool catalog unavailable") from None


@router.get(
    "/metrics",
    response_model=ToolMetricsResponse,
    responses={503: {"description": "Complete tool metrics are unavailable"}},
)
async def get_tool_metrics(
    _user=Depends(_require_platform_tool_diagnostics),
):
    """Fail closed until the legacy metrics projection has a real history source."""
    # ToolService exposes get_service_stats(), not get_metrics(). The legacy
    # response requires recent execution history and most-used projections;
    # service counters alone cannot truthfully satisfy that contract.
    raise HTTPException(status_code=503, detail="Complete tool metrics unavailable")


@router.post("/register")
async def register_tool(
    tool_name: str,
    tool_class: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
    tenant_id: str = Depends(get_current_tenant),
    tool_service: ToolService = Depends(get_tool_service),
):
    """Register a new tool (admin only)."""
    try:
        # Check if user has admin privileges
        if "admin" not in current_user.get("roles", []):
            raise HTTPException(status_code=403, detail="Admin privileges required")

        # This would require dynamic class loading
        # For now, return a placeholder response
        return {
            "success": False,
            "message": "Dynamic tool registration not yet implemented",
            "tool_name": tool_name,
        }

    except HTTPException:
        raise
    except Exception as e:
        return handle_api_exception(e, "Failed to register tool")


@router.get("/health")
async def health_check(
    _user=Depends(_require_platform_tool_diagnostics),
    tool_service: ToolService = Depends(get_tool_service),
):
    """Return the existing service's observed health, not fabricated readiness."""
    try:
        health = await tool_service.health_check()
        if health.get("status") == "unhealthy" or "error" in health:
            raise HTTPException(status_code=503, detail="Tool service unhealthy")
        return health
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("tool.health_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Tool service health unavailable") from None


# Literal GET routes must precede the single-segment dynamic detail route.
# The explicit /info form preserves access to tools named like static routes.
@router.get("/{tool_name}", response_model=ToolInfoResponse)
@router.get("/{tool_name}/info", response_model=ToolInfoResponse)
async def get_tool_info(
    tool_name: str, tool_service: ToolService = Depends(get_tool_service)
):
    """Get detailed information about a specific tool."""
    try:
        tool_info = await _get_tool_info(tool_service, tool_name)

        if not tool_info:
            raise HTTPException(status_code=404, detail=f"Tool {tool_name} not found")

        return tool_info

    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("tool.catalog_unavailable", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Tool catalog unavailable") from None


# Helper functions
async def _get_tool_info(
    tool_service: ToolService, tool_name: str
) -> Optional[ToolInfoResponse]:
    """Project actual registry metadata; registration is not policy eligibility."""
    if tool_name not in tool_service.list_tools():
        return None
    metadata = tool_service.get_tool_metadata(tool_name)
    if metadata is None:
        raise HTTPException(status_code=503, detail="Tool catalog changed; retry")
    parameters = tool_service.get_tool_schema(tool_name)
    if parameters is None:
        raise HTTPException(status_code=503, detail="Tool schema unavailable")
    return ToolInfoResponse(
        name=metadata.name,
        description=metadata.description,
        category=metadata.category.value,
        parameters=parameters,
        return_type=getattr(metadata.return_type, "__name__", str(metadata.return_type)),
        examples=metadata.examples,
        tags=metadata.tags,
        version=metadata.version,
        author=metadata.author,
        enabled=metadata.status == ToolStatus.AVAILABLE,
    )


def _get_tool_input_schema(tool_instance: BaseTool) -> Dict[str, Any]:
    """Extract input schema from tool instance."""
    # This would analyze the tool's execute method signature
    # For now, return a basic schema
    return {
        "type": "object",
        "properties": {
            "parameters": {"type": "object", "description": "Tool-specific parameters"}
        },
        "required": ["parameters"],
    }


def _get_tool_output_schema(tool_instance: BaseTool) -> Dict[str, Any]:
    """Extract output schema from tool instance."""
    return {
        "type": "object",
        "properties": {
            "success": {"type": "boolean"},
            "result": {"type": "any"},
            "error": {"type": "string", "nullable": True},
        },
        "required": ["success", "result"],
    }


def _get_tool_return_type(tool_instance: BaseTool) -> str:
    """Get tool return type."""
    return getattr(tool_instance, "return_type", "any")


def _get_tool_examples(tool_instance: BaseTool) -> List[Dict[str, Any]]:
    """Get tool usage examples."""
    return getattr(tool_instance, "examples", [])
