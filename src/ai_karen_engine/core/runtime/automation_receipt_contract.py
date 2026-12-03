"""Verified automation proposal and schedule receipt contracts.

These contracts validate only bounded, non-authoritative metadata emitted by
DirectCapabilityExecutor / AutomationDefinitionService for AG-UI streaming and
attested history replay. Validation grants zero execution or scheduling
authority.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, TypedDict

_AGENT_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,96}\Z")
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")

_RECEIPT_REQUIRED_KEYS = frozenset({
    "task_id",
    "cron_id",
    "task_name",
    "schedule",
    "next_run",
    "timestamp_utc",
    "timezone_id",
    "local_time",
    "local_datetime",
    "agent",
    "status",
    "replayed",
})
_RECEIPT_ALLOWED_KEYS = _RECEIPT_REQUIRED_KEYS | frozenset({"web_search_available"})


class StandaloneTaskSaveReceipt(TypedDict):
    """Evidence of definition persistence, not current task or run status."""

    task_id: str
    task_name: str
    agent: str
    persisted_at: str
    status: Literal["saved"]
    replayed: bool


class StandaloneTaskSaveResult(TypedDict):
    """Internal committed definition plus independently validated save evidence."""

    task: dict[str, Any]
    replayed: bool
    save_receipt: StandaloneTaskSaveReceipt


_STANDALONE_RECEIPT_KEYS = frozenset(StandaloneTaskSaveReceipt.__required_keys__)
_STANDALONE_TASK_ID_RE = re.compile(r"task_[0-9a-f]{32}\Z")
_RECEIPT_TIMESTAMP_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)

class StandaloneTaskProposalBinding(TypedDict):
    """Unconfirmed, server-issued save-only proposal; not an execution grant."""

    kind: Literal["standalone_task_save.v1"]
    commitment_id: str
    owner_user_id: str
    owner_tenant_id: str
    owner_conversation_id: str
    original_request_digest: str
    purpose: str
    primary_agent: str
    acceptance_criteria: str
    expires_at: str
    authorization_granted: Literal[False]
    proposal_digest: str


_STANDALONE_BINDING_KEYS = frozenset(StandaloneTaskProposalBinding.__required_keys__)
_STANDALONE_COMMITMENT_RE = re.compile(r"commit_[0-9a-f]{32}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_STANDALONE_PROPOSAL_LIFETIME = timedelta(minutes=30)

_PROPOSAL_REQUIRED_KEYS = frozenset({
    "proposal_id",
    "title",
    "objective",
    "schedule_label",
    "schedule",
    "timezone_id",
    "local_time",
    "agent",
    "required_capabilities",
    "web_search_required",
    "web_search_available",
    "status",
    "confirmed",
    "persisted",
})


def _nonempty_str(value: Any, max_len: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > max_len or any(ord(ch) < 32 for ch in text):
        return None
    return text


def validate_automation_receipt(raw: Any) -> dict[str, Any] | None:
    """Return a clean copy of a persisted automation receipt or None."""
    if not isinstance(raw, Mapping):
        return None
    keys = set(raw)
    if not _RECEIPT_REQUIRED_KEYS.issubset(keys) or (keys - _RECEIPT_ALLOWED_KEYS):
        return None

    task_id = _nonempty_str(raw.get("task_id"), 128)
    cron_id = _nonempty_str(raw.get("cron_id"), 128)
    task_name = _nonempty_str(raw.get("task_name"), 160)
    schedule = _nonempty_str(raw.get("schedule"), 64)
    next_run = _nonempty_str(raw.get("next_run"), 128)
    timestamp_utc = _nonempty_str(raw.get("timestamp_utc"), 128)
    timezone_id = _nonempty_str(raw.get("timezone_id"), 128)
    local_time = _nonempty_str(raw.get("local_time"), 32)
    local_datetime = _nonempty_str(raw.get("local_datetime"), 128)
    agent = _nonempty_str(raw.get("agent"), 96)
    status = raw.get("status")
    replayed = raw.get("replayed")

    if (
        not task_id
        or not _SAFE_ID_RE.fullmatch(task_id)
        or not cron_id
        or not _SAFE_ID_RE.fullmatch(cron_id)
        or not task_name
        or not schedule
        or not next_run
        or not timestamp_utc
        or not timezone_id
        or not local_time
        or not local_datetime
        or not agent
        or not _AGENT_ID_RE.fullmatch(agent)
        or status != "scheduled"
        or type(replayed) is not bool
    ):
        return None

    cleaned: dict[str, Any] = {
        "task_id": task_id,
        "cron_id": cron_id,
        "task_name": task_name,
        "schedule": schedule,
        "next_run": next_run,
        "timestamp_utc": timestamp_utc,
        "timezone_id": timezone_id,
        "local_time": local_time,
        "local_datetime": local_datetime,
        "agent": agent,
        "status": "scheduled",
        "replayed": replayed,
    }
    if "web_search_available" in raw:
        if type(raw["web_search_available"]) is not bool:
            return None
        cleaned["web_search_available"] = raw["web_search_available"]
    return cleaned


def validate_standalone_task_save_receipt(raw: Any) -> StandaloneTaskSaveReceipt | None:
    """Validate a save-only receipt from the trusted persistence boundary.

    Shape validation alone does not prove persistence or grant permission.
    A replay acknowledges the original save, never the task's current status.
    No cron, execution, or pending-state assertions belong in this variant.
    """
    if not isinstance(raw, Mapping) or set(raw) != _STANDALONE_RECEIPT_KEYS:
        return None
    task_id = _nonempty_str(raw.get("task_id"), 37)
    task_name = _nonempty_str(raw.get("task_name"), 120)
    agent = _nonempty_str(raw.get("agent"), 96)
    persisted_at = _nonempty_str(raw.get("persisted_at"), 40)
    replayed = raw.get("replayed")
    if (
        not task_id or not _STANDALONE_TASK_ID_RE.fullmatch(task_id)
        or not task_name
        or not agent or not _AGENT_ID_RE.fullmatch(agent)
        or not persisted_at or not _RECEIPT_TIMESTAMP_RE.fullmatch(persisted_at)
        or raw.get("status") != "saved"
        or type(replayed) is not bool
    ):
        return None
    try:
        stamp = datetime.fromisoformat(persisted_at.replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            return None
        timestamp = stamp.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None
    return {
        "task_id": task_id,
        "task_name": task_name,
        "agent": agent,
        "persisted_at": timestamp,
        "status": "saved",
        "replayed": replayed,
    }


STANDALONE_TASK_SAVE_CAPABILITY = "automation.task.save"
STANDALONE_TASK_PROPOSE_CAPABILITY = "automation.task.propose"


def is_standalone_task_affirmation(answer: Any) -> bool:
    return isinstance(answer, str) and re.fullmatch(
        r"(?:yes(?:,? please)?|confirm|approve|proceed|go ahead|"
        r"save it|save that task|yes,? save it)[.!]?",
        " ".join(answer.casefold().split()),
    ) is not None


def standalone_task_scope_valid(request: Any) -> bool:
    """Require a runtime-owned lease and frozen persona for task authoring."""
    context = request.context
    lease = request.runtime_run_lease
    snapshot = request.persona_snapshot
    return bool(
        not request.attachment_references
        and request.search_retrieval_options is None
        and lease is not None and snapshot is not None
        and snapshot.matches(context) and snapshot.status in {"ready", "none"}
        and (not snapshot.memory_filter_required or snapshot.persona_id)
        and (lease.tenant_id, lease.user_id, lease.conversation_id,
             lease.request_id, lease.correlation_id)
        == (context.tenant_id, context.user_id, context.conversation_id,
            context.request_id, context.correlation_id)
    )


def validated_standalone_confirmation(request: Any) -> StandaloneTaskProposalBinding | None:
    """Recheck the exact internal confirmation, not a client-provided grant.

    This is a consistency and scope check. Execution must independently
    verify the completed-run attestation and fresh authenticated session.
    """
    binding = request.standalone_task_confirmation
    messages = request.messages
    context = request.context
    if binding is None or len(messages) < 3 or not standalone_task_scope_valid(request):
        return None
    original, assistant, current = messages[-3:]
    if (
        original.get("role") != "user" or assistant.get("role") != "assistant"
        or current.get("role") != "user"
        or not is_standalone_task_affirmation(current.get("content"))
    ):
        return None
    metadata = assistant.get("metadata")
    pending = metadata.get("pending_clarification") if isinstance(metadata, dict) else None
    if (
        not isinstance(pending, dict)
        or set(pending) != {"status", "slot", "original_request", "proposal_binding"}
        or pending.get("status") != "awaiting_user"
        or pending.get("slot") != "standalone_task.confirm"
        or pending.get("proposal_binding") != binding
        or not isinstance(original.get("content"), str)
        or pending.get("original_request") != original["content"].strip()
    ):
        return None
    try:
        principal = context.require_authenticated_user()
        conversation = context.require_conversation_id()
        return validate_standalone_task_proposal_binding(
            binding, owner_user_id=str(principal.user_id),
            owner_tenant_id=str(principal.tenant_id),
            owner_conversation_id=conversation, original_request=original["content"],
            now=datetime.now(timezone.utc),
        )
    except (PermissionError, ValueError, TypeError):
        return None


def _standalone_binding_digest(fields: Mapping[str, Any]) -> str:
    """Detect changes to trusted transcript metadata; not a signature."""
    payload = {key: value for key, value in fields.items() if key != "proposal_digest"}
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _proposal_utc_time(now: datetime) -> datetime:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("Standalone proposal clock must be timezone-aware")
    return now.astimezone(timezone.utc)


def _original_request_digest(original_request: str) -> str:
    if not isinstance(original_request, str) or not 1 <= len(original_request.strip()) <= 4000:
        raise ValueError("Standalone proposal requires an original user request")
    return hashlib.sha256(original_request.strip().encode("utf-8")).hexdigest()


def build_standalone_task_proposal_binding(
    *,
    owner_user_id: str,
    owner_tenant_id: str,
    owner_conversation_id: str,
    original_request: str,
    purpose: str,
    primary_agent: str,
    acceptance_criteria: str = "",
    now: datetime,
) -> StandaloneTaskProposalBinding:
    """Create a new logical commitment, once, when staging a server proposal.

    The runtime caller must first verify the owned conversation. Persist this
    exact binding in the canonical transcript; do not mint another commitment
    when accepting or retrying it. Neither this function nor its digest
    authenticates an actor, authorizes an agent, or saves a task.
    """
    clock = _proposal_utc_time(now)
    if not isinstance(purpose, str) or not isinstance(acceptance_criteria, str):
        raise ValueError("Standalone proposal payload is invalid")
    fields: StandaloneTaskProposalBinding = {
        "kind": "standalone_task_save.v1",
        "commitment_id": f"commit_{uuid.uuid4().hex}",
        "owner_user_id": owner_user_id,
        "owner_tenant_id": owner_tenant_id,
        "owner_conversation_id": owner_conversation_id,
        "original_request_digest": _original_request_digest(original_request),
        "purpose": " ".join(purpose.split()),
        "primary_agent": primary_agent,
        "acceptance_criteria": acceptance_criteria.strip(),
        "expires_at": (clock + _STANDALONE_PROPOSAL_LIFETIME).isoformat(),
        "authorization_granted": False,
        "proposal_digest": "",
    }
    fields["proposal_digest"] = _standalone_binding_digest(fields)
    verified = validate_standalone_task_proposal_binding(
        fields, owner_user_id=owner_user_id, owner_tenant_id=owner_tenant_id,
        owner_conversation_id=owner_conversation_id,
        original_request=original_request, now=clock,
    )
    if verified is None:
        raise ValueError("Standalone proposal binding is invalid")
    return verified


def validate_standalone_task_proposal_binding(
    raw: Any,
    *,
    owner_user_id: str,
    owner_tenant_id: str,
    owner_conversation_id: str,
    original_request: str,
    now: datetime,
) -> StandaloneTaskProposalBinding | None:
    """Validate only a server-owned transcript binding, before fresh policy.

    The expected scope and original request must come from authenticated
    canonical history, not the raw proposal or client-supplied messages.
    SHA-256 provides consistency checking, not authenticity. Never accept a
    self-hashed proposal from an untrusted source, or use this result alone
    to authorize persistence or execution.
    """
    if not isinstance(raw, Mapping) or set(raw) != _STANDALONE_BINDING_KEYS:
        return None
    scope = {
        "owner_user_id": owner_user_id,
        "owner_tenant_id": owner_tenant_id,
        "owner_conversation_id": owner_conversation_id,
    }
    for key, expected in scope.items():
        if (
            not isinstance(expected, str) or not _SAFE_ID_RE.fullmatch(expected)
            or raw.get(key) != expected
        ):
            return None
    commitment = raw.get("commitment_id")
    purpose = raw.get("purpose")
    agent = raw.get("primary_agent")
    criteria = raw.get("acceptance_criteria")
    expires = raw.get("expires_at")
    digest = raw.get("proposal_digest")
    original_digest = raw.get("original_request_digest")
    if (
        raw.get("kind") != "standalone_task_save.v1"
        or raw.get("authorization_granted") is not False
        or not isinstance(commitment, str) or not _STANDALONE_COMMITMENT_RE.fullmatch(commitment)
        or not isinstance(purpose, str) or not 1 <= len(purpose) <= 500
        or purpose != " ".join(purpose.split()) or any(ord(ch) < 32 for ch in purpose)
        or not isinstance(agent, str) or not _AGENT_ID_RE.fullmatch(agent)
        or not isinstance(criteria, str) or len(criteria) > 4000
        or criteria != criteria.strip()
        or any(ord(ch) < 32 and ch not in "\n\t" for ch in criteria)
        or not isinstance(expires, str) or not _RECEIPT_TIMESTAMP_RE.fullmatch(expires)
        or not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest)
        or not isinstance(original_digest, str) or not _SHA256_RE.fullmatch(original_digest)
    ):
        return None
    try:
        clock = _proposal_utc_time(now)
        expiry = _proposal_utc_time(datetime.fromisoformat(expires.replace("Z", "+00:00")))
        if not clock < expiry <= clock + _STANDALONE_PROPOSAL_LIFETIME:
            return None
        if not hmac.compare_digest(original_digest, _original_request_digest(original_request)):
            return None
        if not hmac.compare_digest(digest, _standalone_binding_digest(raw)):
            return None
    except (TypeError, ValueError, OverflowError, UnicodeError):
        return None
    return {
        "kind": "standalone_task_save.v1",
        "commitment_id": commitment,
        "owner_user_id": owner_user_id,
        "owner_tenant_id": owner_tenant_id,
        "owner_conversation_id": owner_conversation_id,
        "original_request_digest": original_digest,
        "purpose": purpose,
        "primary_agent": agent,
        "acceptance_criteria": criteria,
        "expires_at": expires,
        "authorization_granted": False,
        "proposal_digest": digest,
    }


def validate_standalone_task_proposal_presentation(raw: Any) -> dict[str, Any] | None:
    """Validate an inert public proposal, never the private confirmation binding."""
    if not isinstance(raw, Mapping) or set(raw) != {
        "purpose", "primary_agent", "acceptance_criteria", "expires_at", "status", "persisted",
    }:
        return None
    purpose = _nonempty_str(raw.get("purpose"), 500)
    agent = _nonempty_str(raw.get("primary_agent"), 96)
    criteria = raw.get("acceptance_criteria")
    expiry = raw.get("expires_at")
    if (
        not purpose or not agent or not _AGENT_ID_RE.fullmatch(agent)
        or not isinstance(criteria, str) or len(criteria) > 4000
        or any(ord(ch) < 32 and ch not in "\n\t" for ch in criteria)
        or not isinstance(expiry, str) or not _RECEIPT_TIMESTAMP_RE.fullmatch(expiry)
        or raw.get("status") != "awaiting_confirmation" or raw.get("persisted") is not False
    ):
        return None
    try:
        timestamp = datetime.fromisoformat(expiry.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None
    return {
        "purpose": purpose, "primary_agent": agent, "acceptance_criteria": criteria,
        "expires_at": timestamp, "status": "awaiting_confirmation", "persisted": False,
    }


STANDALONE_TASK_EVENT_VALIDATORS = {
    "karen.standalone_task_proposal.v1": validate_standalone_task_proposal_presentation,
    "karen.standalone_task_save_receipt.v1": validate_standalone_task_save_receipt,
}


def standalone_task_display_event(metadata: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Shared live and attested replay shape admission; grants no authority."""
    structured = metadata.get("structured_content")
    if (
        metadata.get("runtime_engine") != "direct_capability"
        or metadata.get("actual_provider") is not None
        or metadata.get("actual_model") is not None
        or metadata.get("verified_presentations_v1") is not None
        or metadata.get("degraded_mode") is True
        or not isinstance(structured, Mapping)
    ):
        return None
    for source, capability, status, key, validator in (
        ("standalone_task_proposal", STANDALONE_TASK_PROPOSE_CAPABILITY, "awaiting_confirmation",
         "standalone_task_proposal", validate_standalone_task_proposal_presentation),
        ("standalone_task_save", STANDALONE_TASK_SAVE_CAPABILITY, "saved",
         "standalone_task_save_receipt", validate_standalone_task_save_receipt),
    ):
        if (
            metadata.get("response_source") == source
            and metadata.get("capability_executor") == capability
            and set(structured) == {"status", "required_capability", key}
            and structured.get("status") == status
            and structured.get("required_capability") == capability
        ):
            value = validator(structured.get(key))
            if value is not None:
                return f"karen.{key}.v1", dict(value)
    return None


def validate_automation_proposal(raw: Any) -> dict[str, Any] | None:
    """Return a clean copy of a staged unpersisted automation proposal or None."""
    if not isinstance(raw, Mapping) or set(raw) != _PROPOSAL_REQUIRED_KEYS:
        return None

    proposal_id = _nonempty_str(raw.get("proposal_id"), 128)
    title = _nonempty_str(raw.get("title"), 160)
    objective = _nonempty_str(raw.get("objective"), 500)
    schedule_label = _nonempty_str(raw.get("schedule_label"), 120)
    schedule = _nonempty_str(raw.get("schedule"), 64)
    timezone_id = _nonempty_str(raw.get("timezone_id"), 128)
    local_time = _nonempty_str(raw.get("local_time"), 32)
    agent = _nonempty_str(raw.get("agent"), 96)
    capabilities = raw.get("required_capabilities")
    web_required = raw.get("web_search_required")
    web_available = raw.get("web_search_available")

    if (
        not proposal_id
        or not _SAFE_ID_RE.fullmatch(proposal_id)
        or not title
        or not objective
        or not schedule_label
        or not schedule
        or not timezone_id
        or not local_time
        or not agent
        or not _AGENT_ID_RE.fullmatch(agent)
        or not isinstance(capabilities, list)
        or not 1 <= len(capabilities) <= 8
        or any(_nonempty_str(item, 80) is None for item in capabilities)
        or type(web_required) is not bool
        or type(web_available) is not bool
        or raw.get("status") != "awaiting_confirmation"
        or raw.get("confirmed") is not False
        or raw.get("persisted") is not False
    ):
        return None

    return {
        "proposal_id": proposal_id,
        "title": title,
        "objective": objective,
        "schedule_label": schedule_label,
        "schedule": schedule,
        "timezone_id": timezone_id,
        "local_time": local_time,
        "agent": agent,
        "required_capabilities": [str(item).strip() for item in capabilities],
        "web_search_required": web_required,
        "web_search_available": web_available,
        "status": "awaiting_confirmation",
        "confirmed": False,
        "persisted": False,
    }


__all__ = [
    "StandaloneTaskProposalBinding",
    "StandaloneTaskSaveReceipt",
    "StandaloneTaskSaveResult",
    "build_standalone_task_proposal_binding",
    "validate_standalone_task_proposal_binding",
    "validate_automation_proposal",
    "validate_automation_receipt",
    "validate_standalone_task_save_receipt",
]
