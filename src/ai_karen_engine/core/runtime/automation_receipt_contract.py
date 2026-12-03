"""Verified automation proposal and schedule receipt contracts.

These contracts validate only bounded, non-authoritative metadata emitted by
DirectCapabilityExecutor / AutomationDefinitionService for AG-UI streaming and
attested history replay. Validation grants zero execution or scheduling
authority.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timezone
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
    "StandaloneTaskSaveReceipt",
    "StandaloneTaskSaveResult",
    "validate_automation_proposal",
    "validate_automation_receipt",
    "validate_standalone_task_save_receipt",
]
