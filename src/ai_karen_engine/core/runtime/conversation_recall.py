"""Grounded, revision-bound conversation summaries and read-only work resumption (KSR-SUMMARY / KSR-RESUME).

Derives strictly factual, provenance-linked recall briefs from canonical
Conversation + Message records without invoking inference, repeating tools,
or writing to personal memory.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Sequence

from ai_karen_engine.core.runtime.conversation_title import (
    derive_deterministic_conversation_title,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation,
    Message,
)

RECALL_SUMMARY_SCHEMA_VERSION = "recall_summary_v1"
RECALL_PREVIEW_MAX_LENGTH = 200
RECALL_ITEM_TEXT_MAX_LENGTH = 200
RECALL_EXECUTION_NOTICE = (
    "Read-only resumption summary. Opening or refreshing this view does not "
    "repeat any previous tool call, schedule, or agent run."
)

_VERIFIED_RESPONSE_SOURCES = frozenset(
    {
        "runtime_registry_observation",
        "tool",
        "grounded_observation_model",
        "postgresql_automation_schedule",
    }
)
_VERIFIED_STRUCTURED_STATUSES = frozenset({"observed", "ok", "completed", "success"})
_USER_DECISION_PREFIX_RE = re.compile(
    r"^(?:yes(?:,?\s*please)?|yeah|yep|sure|ok(?:ay)?|confirm(?:ed)?|"
    r"go\s+ahead|do\s+it|let'?s\s+(?:do|use)|use\s+|choose\s+|pick\s+|"
    r"using\s+agent\s+|schedule\s+(?:it|this)|i\s+(?:prefer|want\s+to\s+use)\s+)\b",
    re.IGNORECASE,
)


def _clean_snippet(text: Any, max_len: int = RECALL_ITEM_TEXT_MAX_LENGTH) -> str:
    collapsed = " ".join(str(text or "").strip().split())
    if len(collapsed) <= max_len:
        return collapsed
    cut = collapsed[: max(1, max_len - 1)].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= max(16, max_len // 2):
        cut = cut[:last_space].rstrip(" ,;:-")
    return f"{cut}…"


def compute_transcript_digest(messages: Sequence[Message]) -> str:
    """Return a deterministic SHA-256 digest of ordered canonical transcript messages."""
    compact = [
        [
            str(getattr(msg, "id", "")),
            str(getattr(msg, "role", "")),
            hashlib.sha256(str(getattr(msg, "content", "") or "").encode("utf-8")).hexdigest(),
        ]
        for msg in messages
    ]
    encoded = json.dumps(
        compact,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def is_stored_recall_summary_current(
    metadata: Optional[Dict[str, Any]],
    *,
    message_count: int,
    last_message_id: Optional[str],
    transcript_digest: str,
    persona_scope_id: Optional[str],
) -> bool:
    """Verify whether stored recall_summary_v1 metadata matches the current transcript state."""
    if not isinstance(metadata, dict):
        return False
    envelope = metadata.get(RECALL_SUMMARY_SCHEMA_VERSION)
    if not isinstance(envelope, dict):
        return False
    if envelope.get("schema_version") != RECALL_SUMMARY_SCHEMA_VERSION:
        return False
    if type(envelope.get("message_count")) is not int or envelope.get("message_count") != message_count:
        return False
    if envelope.get("last_message_id") != last_message_id:
        return False
    if envelope.get("transcript_digest") != transcript_digest:
        return False
    if envelope.get("persona_scope_id") != persona_scope_id:
        return False
    return True


def _extract_unsent_draft(draft_info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(draft_info, dict):
        return {"present": False, "char_count": 0, "attachment_count": 0}
    raw_text = str(draft_info.get("text") or "")
    attachments = draft_info.get("attachment_references")
    attachment_count = len(attachments) if isinstance(attachments, list) else 0
    char_count = len(raw_text.strip())
    return {
        "present": bool(char_count > 0 or attachment_count > 0),
        "char_count": char_count,
        "attachment_count": attachment_count,
    }


def _describe_verified_outcome(msg: Message) -> Optional[Dict[str, Any]]:
    meta = dict(getattr(msg, "metadata", {}) or {})
    sc = meta.get("structured_content")
    sc_dict = sc if isinstance(sc, dict) else {}
    engine = str(meta.get("runtime_engine") or "")
    resp_src = str(meta.get("response_source") or "")
    sources = meta.get("sources") if isinstance(meta.get("sources"), list) else []

    if sc_dict.get("automation_created") is True and isinstance(
        sc_dict.get("automation_receipt"), dict
    ):
        receipt = sc_dict["automation_receipt"]
        task_id = str(receipt.get("task_id") or "")
        cron_id = str(receipt.get("cron_id") or "")
        tz = str(receipt.get("timezone_id") or "")
        agent = str(receipt.get("agent") or "")
        summary = f"Scheduled recurring task {task_id} ({tz}, agent {agent})".strip()
        return {
            "kind": "scheduled_task",
            "summary": _clean_snippet(summary),
            "verified": True,
            "source_message_id": str(msg.id),
            "task_id": task_id or None,
            "cron_id": cron_id or None,
            "timezone_id": tz or None,
            "agent": agent or None,
            "source_count": None,
        }

    is_direct_or_verified_source = (
        engine == "direct_capability" or resp_src in _VERIFIED_RESPONSE_SOURCES
    )
    if not is_direct_or_verified_source:
        return None

    status = str(sc_dict.get("status") or "")
    if status not in _VERIFIED_STRUCTURED_STATUSES and not sources:
        return None

    required_cap = str(sc_dict.get("required_capability") or "")
    if resp_src == "runtime_registry_observation" or required_cap == "runtime.inspect":
        kind = "runtime_observation"
    elif sources or sc_dict.get("results") or sc_dict.get("citations"):
        kind = "verified_retrieval"
    else:
        kind = "capability_result"

    summary = _clean_snippet(getattr(msg, "content", ""))
    if not summary:
        return None
    return {
        "kind": kind,
        "summary": summary,
        "verified": True,
        "source_message_id": str(msg.id),
        "task_id": None,
        "cron_id": None,
        "timezone_id": None,
        "agent": None,
        "source_count": len(sources) if sources else None,
    }


def build_conversation_recall_summary(
    conversation: Conversation,
    messages: Sequence[Message],
    *,
    draft_info: Optional[Dict[str, Any]] = None,
    expected_persona_scope_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a bounded, provenance-backed Recall & Work Resumption brief."""
    conv_meta = dict(getattr(conversation, "metadata", {}) or {})
    conv_persona = conv_meta.get("persona_scope_id")
    if conv_persona != expected_persona_scope_id:
        raise PermissionError("conversation_persona_scope_mismatch")

    canonical_messages: List[Message] = []
    for msg in messages:
        msg_meta = dict(getattr(msg, "metadata", {}) or {})
        if msg_meta.get("persona_scope_id") != expected_persona_scope_id:
            raise PermissionError("conversation_persona_scope_mismatch")
        if str(getattr(msg, "role", "")).lower() in {"user", "assistant"}:
            canonical_messages.append(msg)

    msg_count = len(canonical_messages)
    last_message_id = str(canonical_messages[-1].id) if canonical_messages else None
    transcript_digest = compute_transcript_digest(canonical_messages)
    unsent_draft = _extract_unsent_draft(draft_info)
    stored_current = (
        msg_count > 0
        and is_stored_recall_summary_current(
            conv_meta,
            message_count=msg_count,
            last_message_id=last_message_id,
            transcript_digest=transcript_digest,
            persona_scope_id=expected_persona_scope_id,
        )
    )
    stored_envelope = conv_meta.get(RECALL_SUMMARY_SCHEMA_VERSION)
    stored_at = (
        str(stored_envelope.get("stored_at"))
        if stored_current and isinstance(stored_envelope, dict) and stored_envelope.get("stored_at")
        else None
    )

    outstanding_work: List[Dict[str, Any]] = []
    if msg_count == 0:
        if unsent_draft["present"]:
            outstanding_work.append(
                {
                    "kind": "unsent_draft",
                    "summary": (
                        f"Unsent composer draft ({unsent_draft['char_count']} chars"
                        + (
                            f", {unsent_draft['attachment_count']} attachments"
                            if unsent_draft["attachment_count"] > 0
                            else ""
                        )
                        + ")."
                    ),
                    "slot": None,
                    "missing_fields": [],
                    "source_message_id": None,
                }
            )
        return {
            "schema_version": RECALL_SUMMARY_SCHEMA_VERSION,
            "conversation_id": str(conversation.id),
            "title": conversation.title or "New Conversation",
            "status": "empty",
            "read_only": True,
            "execution_notice": RECALL_EXECUTION_NOTICE,
            "preview": None,
            "last_verified_objective": None,
            "subjects": list(conversation.tags or [])[:6],
            "user_decisions": [],
            "verified_outcomes": [],
            "assistant_recommendations": [],
            "outstanding_work": outstanding_work,
            "blockers": [],
            "unsent_draft": unsent_draft,
            "source_message_ids": [],
            "summary_revision": {
                "message_count": 0,
                "last_message_id": None,
                "transcript_digest": transcript_digest,
                "is_current": False,
                "stored_at": None,
            },
            "envelope": {},
        }

    user_msgs = [m for m in canonical_messages if str(m.role).lower() == "user"]
    cited_ids: List[str] = []

    def _cite(msg_id: Optional[str]) -> None:
        if msg_id and msg_id not in cited_ids and len(cited_ids) < 20:
            cited_ids.append(msg_id)

    # Objective: first substantive user message (fallback to first user message).
    objective_msg = next(
        (m for m in user_msgs if derive_deterministic_conversation_title(m.content)),
        user_msgs[0] if user_msgs else None,
    )
    last_verified_objective = None
    if objective_msg is not None:
        obj_text = _clean_snippet(objective_msg.content)
        if obj_text:
            last_verified_objective = {
                "text": obj_text,
                "actor": "user",
                "source_message_id": str(objective_msg.id),
            }
            _cite(str(objective_msg.id))

    # Subjects from meaningful user turns + explicit tags
    subjects: List[str] = []
    seen_subjects: set[str] = set()
    for tag in conversation.tags or []:
        cleaned_tag = _clean_snippet(tag, 48)
        if cleaned_tag and cleaned_tag.casefold() not in seen_subjects and len(subjects) < 6:
            seen_subjects.add(cleaned_tag.casefold())
            subjects.append(cleaned_tag)
    for m in user_msgs:
        topic = derive_deterministic_conversation_title(m.content)
        if topic and topic.casefold() not in seen_subjects and len(subjects) < 6:
            seen_subjects.add(topic.casefold())
            subjects.append(topic)

    # Verified outcomes vs recommendations vs decisions vs blockers
    verified_outcomes: List[Dict[str, Any]] = []
    assistant_recommendations: List[Dict[str, Any]] = []
    user_decisions: List[Dict[str, Any]] = []
    resolved_capabilities: set[str] = set()
    latest_pending_clarification: Optional[tuple[Dict[str, Any], str, str]] = None
    blocker_candidates: List[tuple[str, Dict[str, Any]]] = []

    for idx, msg in enumerate(canonical_messages):
        role = str(msg.role).lower()
        meta = dict(getattr(msg, "metadata", {}) or {})
        if role == "user":
            prev_pending = (
                dict(getattr(canonical_messages[idx - 1], "metadata", {}) or {}).get("pending_clarification")
                if idx > 0 and str(canonical_messages[idx - 1].role).lower() == "assistant"
                else None
            )
            cleaned_user = _clean_snippet(msg.content)
            is_decision = (
                bool(meta.get("clarification_resolved"))
                or (isinstance(prev_pending, dict) and prev_pending.get("status") == "awaiting_user")
                or bool(_USER_DECISION_PREFIX_RE.match(cleaned_user))
            )
            if is_decision and cleaned_user and len(user_decisions) < 5:
                user_decisions.append(
                    {
                        "text": cleaned_user,
                        "actor": "user",
                        "source_message_id": str(msg.id),
                    }
                )
                _cite(str(msg.id))
            continue

        # Assistant message analysis
        sc = meta.get("structured_content")
        sc_dict = sc if isinstance(sc, dict) else {}
        required_cap = str(sc_dict.get("required_capability") or "")
        outcome = _describe_verified_outcome(msg)
        if outcome is not None:
            if outcome["kind"] == "scheduled_task":
                resolved_capabilities.add("automation.create")
                latest_pending_clarification = None
            elif required_cap:
                resolved_capabilities.add(required_cap)
            if len(verified_outcomes) < 6:
                verified_outcomes.append(outcome)
                _cite(str(msg.id))

        proposal = sc_dict.get("action_proposal")
        if (
            isinstance(proposal, dict)
            and proposal.get("authorization_granted") is False
            and len(assistant_recommendations) < 4
        ):
            suggested_text = _clean_snippet(
                proposal.get("suggested_purpose")
                or proposal.get("canonical_command")
                or msg.content
            )
            if suggested_text:
                assistant_recommendations.append(
                    {
                        "text": suggested_text,
                        "actor": "assistant",
                        "executed": False,
                        "source_message_id": str(msg.id),
                    }
                )
                _cite(str(msg.id))

        pending = meta.get("pending_clarification")
        if isinstance(pending, dict) and pending.get("status") == "awaiting_user":
            slot = str(pending.get("slot") or "")
            cap_hint = (
                "automation.create"
                if slot in {"automation.details", "action_proposal.automation.create"}
                else required_cap
            )
            latest_pending_clarification = (pending, str(msg.id), cap_hint)

        status = str(sc_dict.get("status") or "")
        reason = str(meta.get("degradation_reason") or sc_dict.get("error") or status or "")
        if (status in {"needs_input", "unavailable"} or (meta.get("degraded_mode") is True and reason)):
            blocker_text = _clean_snippet(msg.content)
            if blocker_text:
                blocker_candidates.append(
                    (
                        required_cap,
                        {
                            "kind": "capability_blocker",
                            "reason": reason or "capability_unavailable",
                            "summary": blocker_text,
                            "source_message_id": str(msg.id),
                        },
                    )
                )

    # Keep only blockers whose capability was not later verified succeeded
    blockers: List[Dict[str, Any]] = []
    for req_cap, item in blocker_candidates:
        if req_cap and req_cap in resolved_capabilities:
            continue
        if len(blockers) < 5:
            blockers.append(item)
            _cite(item["source_message_id"])

    # Unresolved pending clarification -> outstanding work
    if latest_pending_clarification is not None and len(outstanding_work) < 5:
        pending, msg_id, cap_hint = latest_pending_clarification
        if not cap_hint or cap_hint not in resolved_capabilities:
            slot = str(pending.get("slot") or "clarification")
            raw_missing = pending.get("missing_fields")
            missing_fields = (
                [str(f) for f in raw_missing if isinstance(f, str)][:6]
                if isinstance(raw_missing, list)
                else []
            )
            detail_parts = []
            if missing_fields:
                detail_parts.append(f"missing: {', '.join(missing_fields)}")
            elif pending.get("suggested_purpose"):
                detail_parts.append(_clean_snippet(pending["suggested_purpose"], 90))
            summary_str = f"Awaiting user input ({slot})" + (
                f": {'; '.join(detail_parts)}" if detail_parts else ""
            )
            outstanding_work.append(
                {
                    "kind": "pending_clarification",
                    "summary": _clean_snippet(summary_str),
                    "slot": slot,
                    "missing_fields": missing_fields,
                    "source_message_id": msg_id,
                }
            )
            _cite(msg_id)

    if str(canonical_messages[-1].role).lower() == "user" and len(outstanding_work) < 5:
        outstanding_work.append(
            {
                "kind": "unanswered_user_message",
                "summary": _clean_snippet(canonical_messages[-1].content),
                "slot": None,
                "missing_fields": [],
                "source_message_id": str(canonical_messages[-1].id),
            }
        )
        _cite(str(canonical_messages[-1].id))

    if unsent_draft["present"] and len(outstanding_work) < 5:
        outstanding_work.append(
            {
                "kind": "unsent_draft",
                "summary": (
                    f"Unsent composer draft ({unsent_draft['char_count']} chars"
                    + (
                        f", {unsent_draft['attachment_count']} attachments"
                        if unsent_draft["attachment_count"] > 0
                        else ""
                    )
                    + ")."
                ),
                "slot": None,
                "missing_fields": [],
                "source_message_id": None,
            }
        )

    # Concise grounded 1-line preview (never exaggerates unexecuted suggestions)
    preview_parts: List[str] = []
    if subjects:
        preview_parts.append(subjects[0])
    elif last_verified_objective:
        preview_parts.append(last_verified_objective["text"])
    if verified_outcomes:
        count = len(verified_outcomes)
        preview_parts.append(f"{count} verified result{'s' if count != 1 else ''}")
    if outstanding_work:
        first_open = outstanding_work[0]
        if first_open["kind"] == "pending_clarification":
            preview_parts.append("awaiting input")
        elif first_open["kind"] == "unsent_draft":
            preview_parts.append("unsent draft")
        elif first_open["kind"] == "unanswered_user_message":
            preview_parts.append("reply pending")
    preview = _clean_snippet(" · ".join(preview_parts), RECALL_PREVIEW_MAX_LENGTH) if preview_parts else None

    envelope = {
        "schema_version": RECALL_SUMMARY_SCHEMA_VERSION,
        "message_count": msg_count,
        "last_message_id": last_message_id,
        "transcript_digest": transcript_digest,
        "persona_scope_id": expected_persona_scope_id,
        "preview": preview,
        "subjects": subjects,
        "verified_outcome_count": len(verified_outcomes),
        "outstanding_count": len(outstanding_work),
        "blocker_count": len(blockers),
        "source_message_ids": cited_ids,
    }

    return {
        "schema_version": RECALL_SUMMARY_SCHEMA_VERSION,
        "conversation_id": str(conversation.id),
        "title": conversation.title or "Untitled conversation",
        "status": "ready",
        "read_only": True,
        "execution_notice": RECALL_EXECUTION_NOTICE,
        "preview": preview,
        "last_verified_objective": last_verified_objective,
        "subjects": subjects,
        "user_decisions": user_decisions,
        "verified_outcomes": verified_outcomes,
        "assistant_recommendations": assistant_recommendations,
        "outstanding_work": outstanding_work,
        "blockers": blockers,
        "unsent_draft": unsent_draft,
        "source_message_ids": cited_ids,
        "summary_revision": {
            "message_count": msg_count,
            "last_message_id": last_message_id,
            "transcript_digest": transcript_digest,
            "is_current": stored_current,
            "stored_at": stored_at,
        },
        "envelope": envelope,
    }
