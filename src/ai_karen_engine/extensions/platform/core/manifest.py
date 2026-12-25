"""
Unified Extension Manifest for Prompt-First Plugin System.

This module provides the canonical ExtensionManifest definition that combines
fields from both base.py and manifest.py, resolving the type conflict and
adding prompt-first capabilities.

The manifest supports:
- Prompt-first plugin development (system/user prompt templates)
- Typed prompt contract references (DEFAULT, CUSTOM, NONE)
- Full lifecycle management (install, uninstall, enable, disable, update, restore)
- UI materialization via icon naming conventions
- Marketplace integration with metadata
- RBAC and permissions
- Dependencies and version management
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator


logger = logging.getLogger(__name__)


# Constants
SEMVER_PATTERN = (
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+(?P<buildmetadata>[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
NAME_PATTERN = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"


# The runtime catalog and the GUI installer have distinct manifest authorities.
# Some older backend communication plugins still use manifest.json. Admit that
# filename only when it unambiguously declares a backend entrypoint.
GUI_ONLY_MANIFEST_FIELDS = frozenset(
    {"entry", "entry_file", "plugin_id", "gui_manifest_version"}
)


def backend_manifest_names(extension_dir: Path) -> tuple[str, ...]:
    """Names ordered by the established system-extension/plugin contracts."""
    if "sys_extensions" in extension_dir.parts:
        return (
            "extension_manifest.json",
            "plugin_manifest.json",
            "extension.json",
            "manifest.json",
        )
    return (
        "plugin_manifest.json",
        "extension_manifest.json",
        "extension.json",
        "manifest.json",
    )


def find_backend_manifest_file(extension_dir: Path) -> Optional[Path]:
    """Select an executable manifest without misclassifying a GUI manifest.

    The legacy manifest.json fallback is intentionally narrow until the
    remaining backend communication packages can be migrated separately.
    GUI declarations are owned and validated by the GUI installation path.
    """
    for name in backend_manifest_names(extension_dir):
        candidate = extension_dir / name
        if candidate.is_symlink():
            # Never bypass an unsafe preferred manifest with another file.
            return None
        if not candidate.is_file():
            continue
        if name == "manifest.json":
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                # Let the existing strict parser report malformed backend JSON.
                return candidate
            if not isinstance(data, dict):
                return candidate
            if GUI_ONLY_MANIFEST_FIELDS.intersection(data):
                continue
            if not isinstance(data.get("entrypoint"), str) or not data["entrypoint"]:
                continue
        return candidate
    return None


# Enums
class ExtensionStatus(str, Enum):
    """Extension status enumeration."""

    INACTIVE = "inactive"
    LOADING = "loading"
    ACTIVE = "active"
    ERROR = "error"
    UNLOADING = "unloading"
    INSTALLING = "installing"
    UNINSTALLING = "uninstalling"
    UPDATING = "updating"
    RESTORING = "restoring"


class HookPoint(str, Enum):
    """Standard hook points for KARI extensions."""

    PRE_INTENT_DETECTION = "pre_intent_detection"
    PRE_MEMORY_RETRIEVAL = "pre_memory_retrieval"
    POST_MEMORY_RETRIEVAL = "post_memory_retrieval"
    PRE_LLM_PROMPT = "pre_llm_prompt"
    POST_LLM_RESULT = "post_llm_result"
    POST_RESPONSE = "post_response"


class Permission(str, Enum):
    """Standard permissions for extensions."""

    MEMORY_READ = "memory_read"
    MEMORY_WRITE = "memory_write"
    TOOL_ACCESS = "tool_access"
    USER_DATA_READ = "user_data_read"
    USER_DATA_WRITE = "user_data_write"
    SYSTEM_CONFIG_READ = "system_config_read"
    SYSTEM_CONFIG_WRITE = "system_config_write"


class ExtensionRole(str, Enum):
    """Standard roles for extension RBAC."""

    SYSTEM = "system"
    ADMIN = "admin"
    DEVELOPER = "developer"
    USER = "user"
    GUEST = "guest"


class PromptMode(str, Enum):
    """Prompt contract mode for extensions."""

    DEFAULT = "default"
    CUSTOM = "custom"
    NONE = "none"


# Prompt-First Models
class PromptTemplateConfig(BaseModel):
    """Configuration for prompt templates."""

    variables: List[str] = Field(default_factory=list)
    required_variables: List[str] = Field(default_factory=list)
    optional_variables: List[str] = Field(default_factory=list)


class ExtensionPromptFiles(BaseModel):
    """Prompt file configuration for an extension."""

    system: Optional[str] = None
    user: Optional[str] = None
    templates: Dict[str, str] = Field(default_factory=dict)
    templates_config: Dict[str, PromptTemplateConfig] = Field(default_factory=dict)
    prompt_first: bool = True
    mode: PromptMode = PromptMode.DEFAULT
    contract_id: Optional[str] = None
    action_contracts: Dict[str, Dict[str, str]] = Field(default_factory=dict)
    allowed_overrides: List[str] = Field(default_factory=list)


# Capability Models
class CommunicationChannelDeclaration(BaseModel):
    """Versioned transport declaration, not permission to execute or impersonate."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", pattern=SEMVER_PATTERN)
    transport: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    ingress: List[str] = Field(min_length=1)
    inbound: List[str] = Field(min_length=1)
    outbound: List[str] = Field(min_length=1)
    authentication: str = Field(min_length=1)
    supports_edits: bool = False
    supports_streaming: bool = False
    supports_media: bool = False
    supports_delivery_receipts: bool = False
    # Per-provider raw callback budget, validated by the canonical manifest.
    max_native_body_bytes: StrictInt = Field(default=65_536, ge=1, le=10_485_760)

    @field_validator("ingress")
    @classmethod
    def validate_ingress(cls, modes: List[str]) -> List[str]:
        supported = {"webhook", "polling", "session"}
        if len(modes) != len(set(modes)) or not set(modes) <= supported:
            raise ValueError("Invalid communication channel ingress capability")
        return modes

    @field_validator("inbound", "outbound")
    @classmethod
    def validate_message_kinds(cls, kinds: List[str]) -> List[str]:
        supported = {"text", "media", "command", "event"}
        if len(kinds) != len(set(kinds)) or not set(kinds) <= supported:
            raise ValueError("Invalid communication channel message capability")
        return kinds

    @field_validator("authentication")
    @classmethod
    def validate_authentication(cls, mode: str) -> str:
        if mode not in {"hmac", "token", "oauth2", "session"}:
            raise ValueError("Unsupported communication channel authentication")
        return mode


class VoiceModalityDeclaration(BaseModel):
    """Versioned speech intent, never an execution grant or readiness claim.

    The running VoiceRuntime derives availability from the governed executor
    and real model health. Plugins may not declare arbitrary capability IDs.
    """

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", pattern=SEMVER_PATTERN)
    modalities: List[str] = Field(min_length=1, max_length=3)
    languages: List[str] = Field(min_length=1, max_length=24)
    streaming: bool = False
    voice_cloning: bool = False

    @field_validator("modalities")
    @classmethod
    def validate_modalities(cls, value: List[str]) -> List[str]:
        if len(value) != len(set(value)) or not set(value) <= {"tts", "stt", "vad"}:
            raise ValueError("Unsupported or repeated voice modality")
        return value

    @field_validator("languages")
    @classmethod
    def validate_languages(cls, value: List[str]) -> List[str]:
        if len(value) != len(set(value)) or any(
            not re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?", language)
            for language in value
        ):
            raise ValueError("Invalid or duplicate language codes")
        return value


class GenerativePresentationDeclaration(BaseModel):
    """Bounded host-rendered presentation vocabulary; never an execution grant.

    Existing canonical presentation contracts govern schemas and evidence.
    This declaration cannot register arbitrary frontend code, grant tool
    execution, or mark any renderer healthy or enabled for a particular user.
    """

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", pattern=SEMVER_PATTERN)
    component_types: List[str] = Field(min_length=1, max_length=8)
    surfaces: List[str] = Field(default_factory=lambda: ["chat"], min_length=1, max_length=2)
    interaction_mode: str = "read_only"

    @field_validator("component_types")
    @classmethod
    def validate_component_types(cls, value: List[str]) -> List[str]:
        # Match the existing canonical presentation contract. Future
        # renderers must be admitted there first, not via a plugin manifest.
        supported = {
            "weather.observation", "weather.comparison", "planner.task_list",
            "time.observation", "date.observation", "surface.composition",
            "search.results", "data.table",
        }
        if len(value) != len(set(value)) or not set(value) <= supported:
            raise ValueError("Unsupported or duplicate host presentation type")
        return value

    @field_validator("surfaces")
    @classmethod
    def validate_surfaces(cls, value: List[str]) -> List[str]:
        if len(value) != len(set(value)) or not set(value) <= {"chat", "workspace"}:
            raise ValueError("Unsupported or duplicate presentation surface")
        return value

    @field_validator("interaction_mode")
    @classmethod
    def validate_interaction_mode(cls, value: str) -> str:
        if value != "read_only":
            raise ValueError("Presentation declaration cannot grant interactions")
        return value


class TaskProviderDeclaration(BaseModel):
    """Versioned task-provider manifest declaration; never grants execution."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", pattern=SEMVER_PATTERN)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    deployment: str = Field(default="local")
    authentication: str = Field(default="none")
    supports_create: bool = False
    supports_read: bool = True
    supports_update: bool = False
    supports_delete: bool = False
    supports_search: bool = False

    @field_validator("deployment")
    @classmethod
    def validate_deployment(cls, value: str) -> str:
        if value not in {"builtin", "local", "remote"}:
            raise ValueError("Unsupported task provider deployment mode")
        return value

    @field_validator("authentication")
    @classmethod
    def validate_authentication(cls, value: str) -> str:
        if value not in {"none", "token", "oauth2", "hmac", "session"}:
            raise ValueError("Unsupported task provider authentication mode")
        return value


class WorkflowProviderDeclaration(BaseModel):
    """Versioned workflow-provider manifest declaration; never grants execution."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", pattern=SEMVER_PATTERN)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    deployment: str = Field(default="local")
    authentication: str = Field(default="none")
    supports_create: bool = False
    supports_edit: bool = False
    supports_execute: bool = False
    supports_scheduling: bool = False
    supports_typed_bindings: bool = False
    supports_human_approval: bool = False

    @field_validator("deployment")
    @classmethod
    def validate_deployment(cls, value: str) -> str:
        if value not in {"builtin", "local", "remote"}:
            raise ValueError("Unsupported workflow provider deployment mode")
        return value

    @field_validator("authentication")
    @classmethod
    def validate_authentication(cls, value: str) -> str:
        if value not in {"none", "token", "oauth2", "hmac", "session"}:
            raise ValueError("Unsupported workflow provider authentication mode")
        return value


class ExtensionCapabilities(BaseModel):
    """Extension capability declarations."""

    provides_ui: bool = False
    provides_api: bool = False
    provides_background_tasks: bool = False
    provides_webhooks: bool = False
    communication_channel: Optional[CommunicationChannelDeclaration] = None
    voice_modality: Optional[VoiceModalityDeclaration] = None
    generative_presentations: Optional[GenerativePresentationDeclaration] = None
    task_provider: Optional[TaskProviderDeclaration] = None
    workflow_provider: Optional[WorkflowProviderDeclaration] = None
    prompt_first: bool = True
    allowed_prompt_overrides: List[str] = Field(default_factory=list)


class ExtensionDependencies(BaseModel):
    """Extension dependency declarations."""

    plugins: List[str] = Field(default_factory=list)
    extensions: List[str] = Field(default_factory=list)
    system_services: List[str] = Field(default_factory=list)


class ExtensionPermissions(BaseModel):
    """Extension permission declarations (unified)."""

    # Host permissions (from base.py)
    memory_read: bool = False
    memory_write: bool = False
    tools: List[str] = Field(default_factory=list)
    user_data_read: bool = False
    user_data_write: bool = False
    system_config_read: bool = False
    system_config_write: bool = False

    # Registry permissions (from manifest.py)
    data_access: List[str] = Field(default_factory=list)
    plugin_access: List[str] = Field(default_factory=list)
    system_access: List[str] = Field(default_factory=list)
    network_access: List[str] = Field(default_factory=list)


class ExtensionResources(BaseModel):
    """Extension resource limits."""

    max_memory_mb: int = 256
    max_cpu_percent: int = 10
    max_disk_mb: int = 100
    enforcement_action: str = "default"


class ExtensionRBAC(BaseModel):
    """Role-based access control configuration for an extension."""

    allowed_roles: List[ExtensionRole] = Field(default_factory=list)
    default_enabled: bool = True


class ExtensionConfigSchema(BaseModel):
    """Schema for extension configuration."""

    type: str = "object"
    properties: Dict[str, Any] = Field(default_factory=dict)
    required: List[str] = Field(default_factory=list)
    additional_properties: bool = True


# UI and API Configuration
class ExtensionUIConfig(BaseModel):
    """Extension UI configuration."""

    control_room_pages: List[Dict[str, Any]] = Field(default_factory=list)
    hook_zones: List[Dict[str, Any]] = Field(default_factory=list)


class ExtensionAPIConfig(BaseModel):
    """Extension API configuration."""

    endpoints: List[Dict[str, Any]] = Field(default_factory=list)


class ExtensionBackgroundTask(BaseModel):
    """Extension background task configuration."""

    name: str
    schedule: str
    function: str


# Marketplace Models
class ExtensionMarketplaceInfo(BaseModel):
    """Extension marketplace metadata."""

    price: str = "free"
    support_url: Optional[str] = None
    documentation_url: Optional[str] = None
    screenshots: List[str] = Field(default_factory=list)
    published_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    downloads: int = 0
    rating: float = 0.0
    reviews_count: int = 0


# Unified Extension Manifest
class ExtensionManifest(BaseModel):
    """
    Unified extension manifest combining fields from base.py and manifest.py.

    This is the canonical manifest definition for the prompt-first plugin system.
    All extensions should use this manifest format.
    """

    # Canonical ExtensionManifest uses strict validation.
    # Unknown fields must be rejected at the boundary; legacy normalization
    # happens explicitly in from_dict() before model creation.
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def validate_channel_catalog_boundary(cls, value: Any) -> Any:
        """Strict for new channel contracts without breaking ordinary legacy plugins."""
        if not isinstance(value, dict):
            return value
        capabilities = value.get("capabilities")
        category = value.get("category")
        if not isinstance(capabilities, dict):
            if category == "communication":
                raise ValueError("communication channel capability declaration required")
            return value
        if category == "communication" and "communication_channel" not in capabilities:
            raise ValueError("communication channel capability declaration required")
        if "communication_channel" in capabilities:
            known = set(ExtensionCapabilities.model_fields)
            unexpected = set(capabilities) - known
            if unexpected:
                raise ValueError("Unknown communication channel capability fields")
        return value

    # Basic metadata (from manifest.py)
    name: str = Field(pattern=NAME_PATTERN, min_length=1, max_length=50)
    version: str = Field(pattern=SEMVER_PATTERN)
    display_name: str
    description: str
    purpose: Optional[str] = None
    author: str
    license: str
    category: str
    tags: List[str] = Field(default_factory=list)

    # API compatibility
    api_version: str = "1.0"
    kari_min_version: str = Field(default="0.4.0", pattern=SEMVER_PATTERN)

    # Entry point (from base.py) - optional for prompt-first plugins
    entrypoint: Optional[str] = None

    # Capabilities and configuration
    # Permissions and resources are REQUESTED declarations from the extension.
    # They are not runtime grants. RuntimePolicy decides what is actually granted.
    capabilities: ExtensionCapabilities = Field(default_factory=ExtensionCapabilities)
    dependencies: ExtensionDependencies = Field(default_factory=ExtensionDependencies)
    permissions: ExtensionPermissions = Field(default_factory=ExtensionPermissions)
    resources: ExtensionResources = Field(default_factory=ExtensionResources)
    rbac: ExtensionRBAC = Field(default_factory=ExtensionRBAC)
    governance: Dict[str, Any] = Field(default_factory=dict)

    # Hook points (from base.py)
    hook_points: List[HookPoint] = Field(default_factory=list)

    # Prompt files (from base.py) - critical for prompt-first
    prompt_files: ExtensionPromptFiles = Field(default_factory=ExtensionPromptFiles)

    # Configuration schema (from base.py)
    config_schema: Optional[ExtensionConfigSchema] = None

    # Invocation parameters are a separate contract. A saved configuration
    # schema must never implicitly authorize caller-provided action arguments.
    execution_input_schema: Optional[ExtensionConfigSchema] = None

    @model_validator(mode="after")
    def validate_configuration_invocation_separation(self) -> "ExtensionManifest":
        config = self.config_schema
        invocation = self.execution_input_schema
        if config is not None and invocation is not None:
            collision = set(config.properties) & set(invocation.properties)
            if collision:
                raise ValueError(
                    "Execution inputs must not reuse persistent configuration field names"
                )
            if invocation.additional_properties:
                raise ValueError(
                    "Plugins with configuration must declare closed execution input schemas"
                )
        return self

    # UI and API configuration (from manifest.py)
    ui: ExtensionUIConfig = Field(default_factory=ExtensionUIConfig)
    api: ExtensionAPIConfig = Field(default_factory=ExtensionAPIConfig)
    background_tasks: List[ExtensionBackgroundTask] = Field(default_factory=list)

    # Marketplace metadata (from manifest.py)
    marketplace: ExtensionMarketplaceInfo = Field(
        default_factory=ExtensionMarketplaceInfo
    )

    @field_validator("entrypoint")
    @classmethod
    def validate_entrypoint(cls, v: Optional[str]) -> Optional[str]:
        """Validate that entrypoint is in format 'module:ClassName' if provided."""
        if v and ":" not in v:
            raise ValueError("Entrypoint must be in format 'module:ClassName'")
        return v

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "ExtensionManifest":
        """Load manifest from a JSON file."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(**data)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExtensionManifest":
        """
        Create manifest from dictionary with explicit compatibility translation.

        Legacy fields are normalized into the canonical schema before validation.
        Unknown fields are stripped with a warning; the canonical schema is strict.
        """
        allowed_keys = {
            "name",
            "version",
            "display_name",
            "description",
            "purpose",
            "author",
            "license",
            "category",
            "tags",
            "api_version",
            "kari_min_version",
            "entrypoint",
            "capabilities",
            "dependencies",
            "permissions",
            "resources",
            "rbac",
            "governance",
            "hook_points",
            "prompt_files",
            "config_schema",
            "execution_input_schema",
            "ui",
            "api",
            "background_tasks",
            "marketplace",
        }

        legacy_keys = {
            "plugin_api_version",
            "plugin_type",
            "entry_point",
            "module",
            "intent",
            "required_roles",
            "trusted_ui",
            "enable_external_workflow",
            "prompt_mode",
            "prompt_contract_id",
            "action_prompt_contracts",
            "allowed_prompt_overrides",
            "default_enabled",
        }

        if GUI_ONLY_MANIFEST_FIELDS.intersection(data):
            raise ValueError(
                "GUI entry metadata is not valid in executable extension manifests; "
                "validate manifest.json through the GUI manifest authority"
            )

        declared_id = data.get("id")
        if declared_id is not None and declared_id != data.get("name"):
            raise ValueError("Extension manifest id must match canonical name")

        normalized: Dict[str, Any] = {}
        stripped: List[str] = []
        for key, value in data.items():
            if key in allowed_keys:
                normalized[key] = value
            elif key in legacy_keys or key == "id":
                continue
            else:
                stripped.append(key)

        if stripped:
            logger.warning(
                "Stripped unknown manifest fields: %s. "
                "Legacy fields must be mapped before validation.",
                stripped,
            )

        if "plugin_api_version" in data or "plugin_type" in data:
            normalized.setdefault("name", data.get("name", ""))
            normalized.setdefault("version", data.get("version", "1.0.0"))
            normalized.setdefault("display_name", data.get("display_name", data.get("name", "").replace("-", " ").title()))
            normalized.setdefault("description", data.get("description", ""))
            normalized.setdefault("author", data.get("author", "Unknown"))
            normalized.setdefault("license", data.get("license", "unknown"))
            normalized.setdefault("category", data.get("category", data.get("plugin_type", "general")))
            normalized.setdefault("tags", data.get("tags", []))
            normalized.setdefault("api_version", data.get("api_version", data.get("plugin_api_version", "1.0")))
            normalized.setdefault("kari_min_version", data.get("kari_min_version", "0.4.0"))
            normalized.setdefault("entrypoint", data.get("entry_point"))
            normalized.setdefault("capabilities", {
                "provides_ui": bool(data.get("trusted_ui")),
                "provides_api": False,
                "provides_background_tasks": bool(data.get("enable_external_workflow")),
                "provides_webhooks": False,
                "prompt_first": True,
                "allowed_prompt_overrides": data.get("allowed_prompt_overrides", []),
            })
            normalized.setdefault("prompt_files", {
                "prompt_first": True,
                "mode": data.get("prompt_mode", PromptMode.DEFAULT.value),
                "contract_id": data.get("prompt_contract_id"),
                "action_contracts": data.get("action_prompt_contracts", {}),
                "allowed_overrides": data.get("allowed_prompt_overrides", []),
            })
            normalized.setdefault("rbac", {
                "allowed_roles": data.get("required_roles", []),
                "default_enabled": data.get("default_enabled", True),
            })

        return cls(**normalized)

    def to_dict(self) -> Dict[str, Any]:
        """Convert manifest to dictionary."""
        return self.model_dump()


# Runtime Record Models
@dataclass
class ExtensionContext:
    """Context provided to extensions during initialization."""

    plugin_router: Any  # PluginRouter instance
    db_session: Any  # Database session
    app_instance: Any  # FastAPI app instance
    tenant_id: Optional[str] = None
    user_id: Optional[str] = None
    extension_dir: Optional[Path] = None
    config: Optional[Dict[str, Any]] = None


@dataclass
class ExtensionRecord:
    """Runtime record of a loaded extension."""

    manifest: ExtensionManifest
    instance: Any  # BaseExtension instance
    status: ExtensionStatus
    directory: Path
    loaded_at: Optional[datetime] = None
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert record to dictionary for serialization."""
        return {
            "name": self.manifest.name,
            "version": self.manifest.version,
            "status": self.status.value,
            "directory": str(self.directory),
            "loaded_at": self.loaded_at.isoformat() if self.loaded_at else None,
            "error_message": self.error_message,
            "manifest": self.manifest.to_dict(),
        }


# API Serialization Models
class ExtensionManifestAPI(BaseModel):
    """Pydantic model for API serialization of extension manifest."""

    name: str
    version: str
    display_name: str
    description: str
    author: str
    license: str
    category: str
    tags: List[str] = []
    api_version: str = "1.0"
    kari_min_version: str = "0.4.0"
    capabilities: Dict[str, Any] = {}
    prompt_files: Dict[str, Any] = {}
    marketplace: Dict[str, Any] = {}

    model_config = ConfigDict(extra="forbid")


class ExtensionStatusAPI(BaseModel):
    """Pydantic model for API serialization of extension status."""

    name: str
    version: str
    status: str
    loaded_at: Optional[float] = None
    error_message: Optional[str] = None


# Legacy Compatibility
class HookContext:
    """Context object passed to hook handlers."""

    def __init__(
        self,
        hook_point: HookPoint,
        data: Dict[str, Any],
        user_context: Optional[Dict[str, Any]] = None,
    ):
        self.hook_point = hook_point
        self.data = data
        self.user_context = user_context or {}
        self.timestamp = datetime.utcnow().timestamp()
        self.results: Dict[str, Any] = {}

    def get_data(self, key: str, default: Any = None) -> Any:
        """Get data from the context."""
        return self.data.get(key, default)

    def set_data(self, key: str, value: Any) -> None:
        """Set data in the context."""
        self.data[key] = value

    def get_user_context(self, key: str, default: Any = None) -> Any:
        """Get user context data."""
        return self.user_context.get(key, default)

    def set_result(self, extension_id: str, result: Any) -> None:
        """Set result from an extension."""
        self.results[extension_id] = result


__all__ = [
    # Enums
    "ExtensionStatus",
    "HookPoint",
    "Permission",
    "ExtensionRole",
    "PromptMode",
    # Constants
    "SEMVER_PATTERN",
    "NAME_PATTERN",
    # Models
    "ExtensionManifest",
    "ExtensionManifestAPI",
    "ExtensionStatusAPI",
    "ExtensionRecord",
    "ExtensionContext",
    # Sub-models
    "PromptTemplateConfig",
    "ExtensionPromptFiles",
    "ExtensionCapabilities",
    "CommunicationChannelDeclaration",
    "TaskProviderDeclaration",
    "WorkflowProviderDeclaration",
    "ExtensionDependencies",
    "ExtensionPermissions",
    "ExtensionResources",
    "ExtensionRBAC",
    "ExtensionConfigSchema",
    "ExtensionUIConfig",
    "ExtensionAPIConfig",
    "ExtensionBackgroundTask",
    "ExtensionMarketplaceInfo",
    # Legacy
    "HookContext",
]
