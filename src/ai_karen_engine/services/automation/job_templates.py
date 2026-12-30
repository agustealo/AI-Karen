"""Portable job template contract (kind ``karen.job-template``, versions 1 and 2).

A job template is the redistributable representation of a saved Job: a
closed-schema JSON document that carries the orchestration (step order,
task references by task-library name, optional instruction overrides and
boolean conditions and V2 typed input declarations) plus provenance, and nothing else. It borrows the
portable-workflow model made familiar by n8n, with the hard boundary n8n
documents for its own exports made explicit here: workspace-scoped
identity, credentials and execution state never travel. Steps reference
saved Task Definitions by name; the importing workspace resolves them
against its own task library, so a template never carries authority,
tenancy or connection material of any kind.

Contract invariants
-------------------
- Export constructs the document from an explicit allowlist. It never
  copies or filters a stored job record, so tenant ids, user ids, job
  ids, revisions, statuses, claim tokens and execution evidence cannot
  leak into a template by construction.
- Import validates the raw document with a secret-shaped key guard
  before schema parsing, a closed schema (unknown fields are rejected,
  not ignored), an explicit version gate and bounded sizes. The rendered
  payload then goes through the canonical ``JobService.create_job``
  path, so every existing create-time gate (RBAC, owned-task resolution,
  unattended eligibility, verification contracts, condition
  qualification) applies to template imports unchanged. Importing
  creates a manual, never-scheduled, never-executed job definition.
- Templates add no second authority, registry, store or execution path.
  PostgreSQL keeps owning the durable job definitions; a template is an
  artifact exchanged between workspaces, not a persisted entity.
"""
from __future__ import annotations

from typing import Any, Dict, Final, List, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from ai_karen_engine.services.automation.job_bindings import MAX_STEP_INPUTS, StepInput

TEMPLATE_KIND: Final = "karen.job-template"
TEMPLATE_V1_API_VERSION: Final = 1
TEMPLATE_API_VERSION: Final = 2
SUPPORTED_TEMPLATE_API_VERSIONS: Final = (TEMPLATE_V1_API_VERSION, TEMPLATE_API_VERSION)

# Structural key fragments that must never appear in a template document.
# Known schema fields are the only legal keys, so this guard is defense in
# depth: it keeps the security property explicit and durable if the schema
# is ever loosened. It checks dictionary keys, never user content values.
_FORBIDDEN_KEY_TOKENS: Final = (
    "credential", "token", "secret", "password", "api_key", "apikey",
    "authorization", "cookie", "private_key", "access_key", "refresh",
)


class JobTemplateError(ValueError):
    """Base class for portable job template contract violations."""


class JobTemplateInvalid(JobTemplateError):
    """The document is not a structurally valid job template."""


class JobTemplateUnsupportedVersion(JobTemplateError):
    """The document declares an apiVersion this runtime cannot import."""


class JobTemplateUnsafeContent(JobTemplateError):
    """The document carries secret-shaped structural keys."""


class JobTemplateReferenceUnresolved(JobTemplateError):
    """A template task reference has no mapping to a saved task library id."""


class JobTemplateExportUnavailable(JobTemplateError):
    """The stored job cannot be represented as a complete portable template."""


def _normalized_key(key: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in key.strip().lower())


def scan_document_for_secret_shaped_keys(node: Any, *, _path: str = "template") -> None:
    """Reject documents whose structure reserves secret-shaped keys.

    Runs on the raw document before schema parsing so the guard holds even
    for shapes the closed schema would also reject. Values are user content
    and are intentionally not inspected.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            normalized = _normalized_key(str(key))
            if any(token in normalized for token in _FORBIDDEN_KEY_TOKENS):
                raise JobTemplateUnsafeContent(
                    f"{_path} contains a forbidden structural key: {key!r}"
                )
            scan_document_for_secret_shaped_keys(value, _path=f"{_path}.{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            scan_document_for_secret_shaped_keys(item, _path=f"{_path}[{index}]")


class JobTemplateCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_step: StrictInt = Field(..., ge=0, description="Zero-based unconditional source step")
    field: str = Field(..., min_length=1, max_length=128, description="Required boolean output property")
    equals: StrictBool


class JobTemplateStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(..., min_length=1, max_length=200, description="Saved task library name reference")
    instructions: Optional[str] = Field(
        None, max_length=4000, description="Optional step-local instruction override",
    )
    when: Optional[JobTemplateCondition] = Field(None, description="Run condition over an earlier boolean output")
    else_task: Optional[str] = Field(
        None, min_length=1, max_length=200, description="Alternate task library name when the condition is false",
    )

    inputs: Optional[List[StepInput]] = Field(
        None, max_length=MAX_STEP_INPUTS,
        description="V2 typed input declarations; never resolved values or execution receipts",
    )

    @model_validator(mode="after")
    def _condition_and_alternate_travel_together(self) -> "JobTemplateStep":
        if self.else_task is not None and self.when is None:
            raise ValueError("An alternate task requires a condition")
        if self.when is not None and self.else_task is None:
            raise ValueError("A condition requires an alternate task")
        return self


class JobTemplateSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: str = Field(..., min_length=1, max_length=64)


class JobTemplateDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    apiVersion: StrictInt
    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=4000)
    trigger: str = Field("Manual Run", max_length=200)
    steps: List[JobTemplateStep] = Field(..., min_length=1, max_length=100)
    exported_at: Optional[str] = Field(None, max_length=64)
    source: Optional[JobTemplateSource] = None

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, value: str) -> str:
        if value != TEMPLATE_KIND:
            raise ValueError(f"Document kind must be {TEMPLATE_KIND!r}")
        return value

    @model_validator(mode="after")
    def _version_matches_steps(self) -> "JobTemplateDocument":
        if self.apiVersion not in SUPPORTED_TEMPLATE_API_VERSIONS:
            raise ValueError("Unsupported job template version")
        if self.apiVersion == TEMPLATE_V1_API_VERSION and any(
            "inputs" in step.model_fields_set for step in self.steps
        ):
            raise ValueError("Template V1 cannot declare input bindings; use V2")
        return self


def parse_job_template_document(document: Any) -> JobTemplateDocument:
    """Validate an untrusted template document into the typed contract.

    Order matters: the version gate answers before schema details, the
    secret-shaped key guard runs on the raw structure before parsing, and
    only then does the closed schema decide.
    """
    if not isinstance(document, dict):
        raise JobTemplateInvalid("A job template must be a JSON object")
    declared_version = document.get("apiVersion")
    if type(declared_version) is not int or declared_version not in SUPPORTED_TEMPLATE_API_VERSIONS:
        raise JobTemplateUnsupportedVersion(
            f"Unsupported job template apiVersion: {declared_version!r}"
        )
    scan_document_for_secret_shaped_keys(document)
    try:
        return JobTemplateDocument.model_validate(document)
    except ValueError as exc:
        raise JobTemplateInvalid(f"Invalid job template document: {exc}") from exc


def job_record_step_to_template_step(
    raw_step: Mapping[str, Any], *, primary_name: str, alternate_name: Optional[str],
) -> JobTemplateStep:
    """Translate one stored job step into its portable representation.

    The stored step is untrusted history; only governed fields are read.
    Task references become library names and bindings use the canonical
    declaration schema, not raw values or receipts.
    """
    condition = raw_step.get("when")
    instructions = str(raw_step.get("instructions") or "").strip()
    raw_inputs = raw_step.get("inputs")
    try:
        if raw_inputs is not None and not isinstance(raw_inputs, list):
            raise ValueError("Stored input bindings must be a list")
        return JobTemplateStep(
            task=primary_name,
            instructions=instructions or None,
            when=JobTemplateCondition.model_validate(condition) if condition is not None else None,
            else_task=alternate_name if condition is not None else None,
            **({"inputs": raw_inputs} if raw_inputs else {}),
        )
    except ValueError as exc:
        raise JobTemplateInvalid("Stored job step has an invalid portable declaration") from exc


def build_job_template_document(
    *, name: str, description: str, trigger: str, steps: List[JobTemplateStep],
    exported_at: str,
) -> Dict[str, Any]:
    """Assemble the portable document from allowlisted inputs only."""
    try:
        document = JobTemplateDocument(
            kind=TEMPLATE_KIND,
            apiVersion=TEMPLATE_API_VERSION if any(step.inputs for step in steps) else TEMPLATE_V1_API_VERSION,
            name=name,
            description=description,
            trigger=trigger,
            steps=steps,
            exported_at=exported_at,
            source=JobTemplateSource(product="AI-Karen"),
        )
    except ValueError as exc:
        raise JobTemplateInvalid(f"Job is not portable as a template: {exc}") from exc
    return document.model_dump(exclude_none=True)


def render_template_to_job_request(
    document: JobTemplateDocument,
    task_map: Mapping[str, str],
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a validated template into the canonical job creation payload.

    ``task_map`` resolves each template task-name reference to a saved
    task definition id owned by the importing principal. Unresolved
    references fail before any job is created; the resulting payload is
    handed to ``JobService.create_job`` unchanged so every create-time
    gate still applies.
    """
    if not isinstance(task_map, Mapping) or not task_map:
        raise JobTemplateReferenceUnresolved(
            "An import requires a task mapping from template task names to saved task ids"
        )
    resolved: Dict[str, str] = {}
    for reference, task_id in task_map.items():
        clean_id = str(task_id or "").strip()
        if not clean_id:
            raise JobTemplateReferenceUnresolved(
                f"Task reference {reference!r} maps to an empty saved task id"
            )
        resolved[str(reference)] = clean_id

    def _resolve(reference: str, step_index: int, role: str) -> str:
        if reference not in resolved:
            raise JobTemplateReferenceUnresolved(
                f"Template step {step_index + 1} {role} task {reference!r} has no saved task mapping"
            )
        return resolved[reference]

    tasks: List[Dict[str, Any]] = []
    for index, step in enumerate(document.steps):
        task: Dict[str, Any] = {
            "task_id": _resolve(step.task, index, "primary"),
            "instructions": str(step.instructions or "").strip(),
        }
        if step.when is not None:
            task["when"] = {
                "source_step": step.when.source_step,
                "field": step.when.field,
                "equals": step.when.equals,
            }
            task["else_task_id"] = _resolve(step.else_task, index, "alternate")
        if step.inputs:
            task["inputs"] = [binding.model_dump(exclude_none=True) for binding in step.inputs]
        tasks.append(task)

    override_name = str(name or "").strip()
    override_description = str(description or "").strip()
    # A template never carries scheduling authority. Its trigger text is
    # informational only; imported jobs always start as manual definitions so
    # an imported document cannot silently schedule itself.
    return {
        "name": override_name or document.name,
        "description": override_description or document.description,
        "trigger": "Manual Run",
        "tasks": tasks,
    }


__all__ = [
    "TEMPLATE_KIND",
    "TEMPLATE_API_VERSION",
    "TEMPLATE_V1_API_VERSION",
    "SUPPORTED_TEMPLATE_API_VERSIONS",
    "JobTemplateError",
    "JobTemplateInvalid",
    "JobTemplateUnsupportedVersion",
    "JobTemplateUnsafeContent",
    "JobTemplateReferenceUnresolved",
    "JobTemplateExportUnavailable",
    "JobTemplateDocument",
    "JobTemplateStep",
    "JobTemplateCondition",
    "JobTemplateSource",
    "parse_job_template_document",
    "scan_document_for_secret_shaped_keys",
    "job_record_step_to_template_step",
    "build_job_template_document",
    "render_template_to_job_request",
]
