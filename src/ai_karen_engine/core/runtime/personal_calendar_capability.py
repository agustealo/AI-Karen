"""CAL-05 governed conversational calendar capabilities.

One implementation used by DirectCapabilityExecutor. Parsing is deterministic
and bounded; mutations call the canonical CalendarEventService with the
authenticated principal. No model output is trusted for dates, identity or
success. Cancellation requires a signed, principal-bound, short-lived
confirmation token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time as time_module
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Any, Optional
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai_karen_engine.core.calendar.contracts import (
    CalendarEventCancel,
    CalendarEventCreate,
    CalendarEventUpdate,
    OccurrenceCancel,
)
from ai_karen_engine.core.calendar.recurrence import (
    RecurrenceError,
    expand_series,
    occurrence_key as build_occurrence_key,
)
from ai_karen_engine.core.runtime.location_context import resolve_location
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarConflictError,
    CalendarNotFoundError,
)
from ai_karen_engine.server.config import settings
from ai_karen_engine.services.calendar_events import CalendarEventService

CALENDAR_CAPABILITIES = frozenset({
    "calendar.read", "calendar.create", "calendar.update",
    "calendar.cancel", "calendar.availability",
})
CONFIRM_TTL_SECONDS = 300
AGENDA_SUMMARY_LIMIT = 20
MAX_TITLE_WORDS = 8

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}
_ISO_DAY = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_TIME = re.compile(r"\b(?:at|from)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
_CREATE_VERB = re.compile(
    r"^(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?"
    r"(?:schedule|create|add|set\s+up)\s+(?:me\s+)?(?:a|an|the)?\s*(.*)$",
    re.I,
)
_WHEN_CUT = re.compile(
    r"\b(?:today|tomorrow|next\s+\w+|on\s+\w+|at\s+\d|from\s+\d)\b", re.I,
)


def latest_user_text(request: Any) -> str:
    for message in reversed(list(getattr(request, "messages", None) or [])):
        if isinstance(message, dict) and message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


def resolve_timezone(request: Any, resolved_context: Optional[dict]) -> Optional[str]:
    located = resolve_location(
        getattr(request, "metadata", None) or {}, resolved_context, kind="time",
    )
    if located is None:
        return None
    try:
        ZoneInfo(located.value)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return located.value


def parse_day(text: str, today: date) -> Optional[date]:
    iso = _ISO_DAY.search(text)
    if iso:
        try:
            return date.fromisoformat(iso.group(1))
        except ValueError:
            return None
    lowered = text.casefold()
    if re.search(r"\byesterday\b", lowered):
        return today - timedelta(days=1)
    if re.search(r"\btoday\b", lowered):
        return today
    if re.search(r"\btomorrow\b", lowered):
        return today + timedelta(days=1)
    for name, index in _WEEKDAYS.items():
        if re.search(rf"\b(?:next\s+)?{name}\b", lowered):
            delta = (index - today.weekday()) % 7
            if delta == 0:
                delta = 7
            return today + timedelta(days=delta)
    return None


def parse_time(text: str) -> Optional[tuple[int, int]]:
    match = _TIME.search(text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = (match.group(3) or "").casefold()
    if hour > 23 or minute > 59:
        return None
    if suffix == "pm" and hour < 12:
        hour += 12
    elif suffix == "am" and hour == 12:
        hour = 0
    return hour, minute


def parse_create(text: str) -> tuple[Optional[str], Optional[date], Optional[tuple[int, int]]]:
    match = _CREATE_VERB.match(text.strip())
    if not match:
        return None, None, None
    rest = match.group(1).strip()
    title_raw = _WHEN_CUT.split(rest, maxsplit=1)[0].strip(" ,.-")
    title_words = [word for word in title_raw.split() if word]
    title = " ".join(title_words)
    if not title:
        title = "meeting"
    if len(title_words) > MAX_TITLE_WORDS:
        return None, None, None
    return title[:240], None, None


def parse_move(text: str) -> tuple[Optional[str], str]:
    match = re.match(
        r"^(?:please\s+)?(?:move|reschedule)\s+(?:my\s+)?(.*?)\s+to\s+(.*)$",
        text.strip(), re.I,
    )
    if not match:
        return None, ""
    return match.group(1).strip(" ,."), match.group(2).strip()


def parse_cancel(text: str) -> tuple[Optional[str], str, bool]:
    normalized = text.strip()
    if re.match(r"^confirm\s+", normalized, re.I):
        token = re.sub(r"^confirm\s+", "", normalized, flags=re.I).strip()
        return None, "", True if token else False
    match = re.match(
        r"^(?:please\s+)?cancel\s+(?:only\s+)?(?:this\s+)?(?:occurrence\s+)?"
        r"(?:of\s+)?(?:my\s+)?(.*)$",
        normalized, re.I,
    )
    if not match:
        return None, "", False
    rest = match.group(1).strip()
    occurrence = bool(re.search(r"\bonly\s+this\s+occurrence\b|\boccurrence\b", normalized, re.I))
    split = re.split(r"\s+(?:on|for)\s+", rest, maxsplit=1, flags=re.I)
    phrase = split[0].strip(" ,.")
    day_text = split[1].strip() if len(split) == 2 else ""
    return phrase or None, day_text, occurrence


def parse_confirm_token(text: str) -> Optional[str]:
    match = re.match(r"^confirm\s+([A-Za-z0-9_.-]{16,})$", text.strip(), re.I)
    return match.group(1) if match else None


def _sign(secret: str, payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") + "." + \
        base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return token


def issue_confirmation(
    *, secret: str, principal: Any, event_id: UUID, revision: int,
    occurrence_key: Optional[str], action: str = "cancel",
    now: Optional[datetime] = None,
) -> str:
    moment = now or datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(principal.user_id), "tid": str(principal.tenant_id),
        "eid": str(event_id), "rev": int(revision),
        "key": occurrence_key or "", "act": action,
        "exp": int(moment.timestamp()) + CONFIRM_TTL_SECONDS,
        "nonce": uuid4().hex,
    }
    return _sign(secret, payload)


def verify_confirmation(
    token: str, *, secret: str, principal: Any,
    now: Optional[datetime] = None,
) -> dict:
    try:
        body_b64, signature_b64 = token.split(".", 1)
        raw = base64.urlsafe_b64decode(body_b64 + "=" * (-len(body_b64) % 4))
        signature = base64.urlsafe_b64decode(
            signature_b64 + "=" * (-len(signature_b64) % 4)
        )
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid confirmation token") from exc
    expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("Invalid confirmation signature")
    payload = json.loads(raw.decode("utf-8"))
    moment = now or datetime.now(dt_timezone.utc)
    if int(payload.get("exp", 0)) < int(moment.timestamp()):
        raise ValueError("Confirmation token expired")
    if payload.get("sub") != str(principal.user_id) or payload.get("tid") != str(principal.tenant_id):
        raise ValueError("Confirmation token is not bound to this principal")
    if payload.get("act") != "cancel":
        raise ValueError("Unsupported confirmation action")
    return payload


def _local_date(event: Any, zone: ZoneInfo) -> Optional[date]:
    if event.starts_at is not None:
        return event.starts_at.astimezone(zone).date()
    return event.start_date


async def _candidates(
    service: Any, principal: Any, zone_name: str, now_local: datetime,
    phrase: str, day: Optional[date] = None,
) -> list:
    zone = ZoneInfo(zone_name)
    start = datetime.combine(now_local.date() - timedelta(days=1), time.min, tzinfo=zone)
    end = start + timedelta(days=32)
    page = await service.list_owned(
        user=principal, window_start=start.astimezone(dt_timezone.utc),
        window_end=end.astimezone(dt_timezone.utc), timezone=zone_name,
        include_cancelled=False, limit=200, cursor=None,
    )
    tokens = [token.casefold() for token in re.findall(r"[a-z0-9]{3,}", phrase.casefold())]
    items = [item for item in page.items if item.status == "scheduled"]
    if tokens:
        items = [item for item in items if all(token in item.title.casefold() for token in tokens)]
    if day is not None:
        items = [item for item in items if _local_date(item, zone) == day]
    return items


async def execute_calendar_capability(
    *, request: Any, decision: Any, plan: Any, meter: Any,
    resolved_context: Optional[dict] = None,
    service: Any = None,
    agenda_service: Any = None,
) -> Any:
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        DirectCapabilityResult,
    )

    started = time_module.perf_counter()
    intent = str(decision.intent or "")

    def result(**kwargs: Any) -> Any:
        kwargs.setdefault("handled", True)
        kwargs.setdefault("source", "calendar")
        kwargs.setdefault("source_id", intent)
        kwargs.setdefault("attempts", [{
            "type": "capability", "id": intent,
            "status": "success" if kwargs.get("success") else "denied",
        }])
        kwargs.setdefault("latency_ms", (time_module.perf_counter() - started) * 1000.0)
        return DirectCapabilityResult(**kwargs)

    def unavailable(reason: str, text: str, **extra: Any) -> Any:
        extra.setdefault("degraded", True)
        extra.setdefault("success", False)
        return result(error=reason, text=text, **extra)

    read_intent = intent in {"calendar.read", "calendar.availability"}
    enabled = (
        settings.enable_personal_calendar_read_api if read_intent
        else settings.enable_personal_calendar_write_api
    )
    if not enabled:
        return unavailable("calendar_disabled", "Calendar access is disabled.")
    if intent not in set(getattr(plan, "allowed_capabilities", []) or []):
        return unavailable("calendar_not_authorized", "Calendar access is not authorized for this request.")
    try:
        principal = request.context.require_authenticated_user()
    except Exception:
        return unavailable("calendar_authentication_required", "Please sign in to use your calendar.")
    zone_name = resolve_timezone(request, resolved_context)
    if zone_name is None:
        return unavailable(
            "calendar_timezone_required",
            "Which IANA timezone should I use, for example America/New_York?",
            payload={"missing_fields": ["timezone"]},
        )
    if not await meter.consume_tool_call():
        return unavailable("execution_budget_exhausted", "Calendar budget exhausted.")
    calendar = service or CalendarEventService()
    zone = ZoneInfo(zone_name)
    now_local = datetime.now(zone)
    text = latest_user_text(request).strip()
    correlation_id = str(getattr(request.context, "correlation_id", "") or "")

    try:
        if intent == "calendar.read":
            day = parse_day(text, now_local.date()) or now_local.date()
            start = datetime.combine(day, time.min, tzinfo=zone)
            end = start + timedelta(days=7 if re.search(r"\bweek\b", text, re.I) else 1)
            if agenda_service is not None or service is None:
                # One authorized unified projection over calendar, planner,
                # scheduler and execution owners. The calendar never executes
                # a scheduled entry just because it appears in the window.
                from ai_karen_engine.core.calendar.agenda import TemporalAgendaService

                agenda = agenda_service or TemporalAgendaService()
                page = await agenda.agenda(
                    user=principal,
                    window_start=start.astimezone(dt_timezone.utc),
                    window_end=end.astimezone(dt_timezone.utc),
                    timezone=zone_name,
                )
                if not page.items:
                    # A partial read and an empty day are different answers.
                    if page.partial:
                        summary = (
                            f"I could not build a complete agenda for {day.isoformat()}."
                        )
                    else:
                        summary = f"You have nothing scheduled for {day.isoformat()}."
                else:
                    labels = {
                        "calendar": "Event", "planner": "Due",
                        "scheduler": "Automation", "execution": "Run",
                    }
                    lines = []
                    shown = page.items[:AGENDA_SUMMARY_LIMIT]
                    for item in shown:
                        if item.starts_at is not None:
                            when = item.starts_at.astimezone(zone).strftime("%a %H:%M")
                        elif item.start_date is not None:
                            when = f"all day {item.start_date.isoformat()}"
                        else:
                            when = "no time"
                        lines.append(f"- {when}: [{labels.get(item.source_type.value, item.source_type.value)}] {item.title}")
                    summary = "Agenda for " + day.isoformat() + ":\n" + "\n".join(lines)
                    if len(page.items) > len(shown):
                        summary += (
                            f"\nShowing the first {len(shown)} of {len(page.items)} entries."
                        )
                failed = [s.source_type.value for s in page.sources if s.status != "ok"]
                if failed:
                    summary += "\nSome sources were unavailable: " + ", ".join(failed) + "."
                truncated = [
                    s.source_type.value for s in page.sources
                    if s.status == "ok" and not s.complete
                ]
                if truncated:
                    summary += (
                        "\nSome results were truncated: " + ", ".join(truncated) + "."
                    )
                return result(
                    success=True, text=summary, payload={
                        "agenda_items": [item.model_dump(mode="json") for item in page.items],
                        "agenda_sources": [s.model_dump(mode="json") for s in page.sources],
                        "agenda_partial": page.partial,
                        "calendar_status": "read",
                    },
                )
            page = await calendar.list_owned(
                user=principal, window_start=start.astimezone(dt_timezone.utc),
                window_end=end.astimezone(dt_timezone.utc), timezone=zone_name,
                include_cancelled=False, limit=100, cursor=None,
            )
            items = page.items
            if not items:
                summary = f"You have nothing scheduled for {day.isoformat()}."
            else:
                lines = []
                for item in items[:20]:
                    when = (
                        item.starts_at.astimezone(zone).strftime("%a %H:%M")
                        if item.starts_at is not None else f"all day {item.start_date}"
                    )
                    lines.append(f"- {when}: {item.title}")
                summary = "Calendar for " + day.isoformat() + ":\n" + "\n".join(lines)
            return result(
                success=True, text=summary, payload={
                    "calendar_items": [item.model_dump(mode="json") for item in items],
                    "calendar_status": "read",
                },
            )

        if intent == "calendar.create":
            title, _, _ = parse_create(text)
            day = parse_day(text, now_local.date())
            clock = parse_time(text)
            if not title or day is None or clock is None:
                return unavailable(
                    "calendar_missing_fields",
                    "What title, date and time should I use? For example: schedule a meeting tomorrow at 10.",
                    payload={"missing_fields": [
                        field for field, value in (
                            ("title", title), ("date", day), ("time", clock),
                        ) if not value
                    ]},
                )
            start = datetime.combine(day, time(*clock), tzinfo=zone)
            end = start + timedelta(hours=1)
            event, receipt = await calendar.create(
                user=principal, correlation_id=correlation_id,
                payload=CalendarEventCreate(
                    idempotency_key=uuid4(), title=title,
                    timezone=zone_name, starts_at=start, ends_at=end,
                ),
            )
            return result(
                success=True,
                text=f"Scheduled \"{event.title}\" for {start.astimezone(zone).strftime('%a %d %b %H:%M')}.",
                payload={"calendar_receipt": receipt.model_dump(mode="json"),
                         "calendar_status": "created"},
            )

        if intent == "calendar.update":
            phrase, target = parse_move(text)
            if not phrase:
                return unavailable("calendar_missing_fields", "Which event should I move?",
                                   payload={"missing_fields": ["event"]})
            candidates = await _candidates(calendar, principal, zone_name, now_local, phrase)
            if len(candidates) != 1:
                return unavailable(
                    "calendar_ambiguous_event" if candidates else "calendar_not_found",
                    "I found multiple matching events; which one?" if candidates
                    else "I couldn't find a matching event.",
                    payload={"calendar_items": [item.model_dump(mode="json") for item in candidates]},
                )
            event = candidates[0]
            day = parse_day(target, now_local.date())
            if day is None:
                return unavailable("calendar_missing_fields", "Which day should I move it to?",
                                   payload={"missing_fields": ["date"]})
            clock = parse_time(target)
            if clock is None and event.starts_at is not None:
                local = event.starts_at.astimezone(zone)
                clock = (local.hour, local.minute)
            if clock is None:
                return unavailable("calendar_missing_fields", "What time should I move it to?",
                                   payload={"missing_fields": ["time"]})
            start = datetime.combine(day, time(*clock), tzinfo=zone)
            if start <= now_local:
                return unavailable("calendar_time_in_past", "That time is in the past.")
            duration = (
                event.ends_at - event.starts_at
                if event.starts_at is not None and event.ends_at is not None
                else None
            )
            if duration is None:
                return unavailable("calendar_all_day_move_unsupported",
                                   "All-day moves are not supported here; use the calendar workspace.")
            end = start + duration
            updated, receipt = await calendar.update(
                user=principal, event_id=event.id, correlation_id=correlation_id,
                payload=CalendarEventUpdate(
                    idempotency_key=uuid4(), expected_revision=event.revision,
                    starts_at=start, ends_at=end,
                ),
            )
            return result(
                success=True,
                text=f"Moved \"{updated.title}\" to {start.astimezone(zone).strftime('%a %d %b %H:%M')}.",
                payload={"calendar_receipt": receipt.model_dump(mode="json"),
                         "calendar_status": "updated"},
            )

        if intent == "calendar.cancel":
            token = parse_confirm_token(text)
            if token:
                try:
                    pending = verify_confirmation(
                        token, secret=settings.secret_key, principal=principal,
                    )
                except ValueError as exc:
                    return unavailable("calendar_confirmation_invalid", str(exc))
                event_id = UUID(str(pending["eid"]))
                occurrence = str(pending.get("key") or "")
                if occurrence:
                    occurrence_event, receipt = await calendar.cancel_occurrence(
                        user=principal, series_id=event_id,
                        occurrence_key=occurrence, correlation_id=correlation_id,
                        payload=OccurrenceCancel(
                            idempotency_key=uuid4(),
                            expected_series_revision=int(pending["rev"]),
                        ),
                    )
                    return result(
                        success=True,
                        text="Cancelled that occurrence.",
                        payload={"calendar_receipt": receipt.model_dump(mode="json"),
                                 "calendar_status": "cancelled"},
                    )
                event, receipt = await calendar.cancel(
                    user=principal, event_id=event_id, correlation_id=correlation_id,
                    payload=CalendarEventCancel(
                        idempotency_key=uuid4(), expected_revision=int(pending["rev"]),
                    ),
                )
                return result(
                    success=True, text=f"Cancelled \"{event.title}\".",
                    payload={"calendar_receipt": receipt.model_dump(mode="json"),
                             "calendar_status": "cancelled"},
                )

            phrase, day_text, only_occurrence = parse_cancel(text)
            if not phrase:
                return unavailable("calendar_missing_fields", "Which event should I cancel?",
                                   payload={"missing_fields": ["event"]})
            day = parse_day(day_text or text, now_local.date())
            candidates = await _candidates(
                calendar, principal, zone_name, now_local, phrase, day,
            )
            if len(candidates) != 1:
                return unavailable(
                    "calendar_ambiguous_event" if candidates else "calendar_not_found",
                    "I found multiple matching events; which one?" if candidates
                    else "I couldn't find a matching event.",
                    payload={"calendar_items": [item.model_dump(mode="json") for item in candidates]},
                )
            event = candidates[0]
            occurrence_key = None
            if only_occurrence and event.recurrence_rule:
                if day is None:
                    return unavailable("calendar_missing_fields",
                                       "Which date is the occurrence on?",
                                       payload={"missing_fields": ["date"]})
                start = datetime.combine(day, time.min, tzinfo=zone)
                occurrences = expand_series(
                    series_id=event.id, rule=event.recurrence_rule,
                    starts_at=event.starts_at, ends_at=event.ends_at,
                    start_date=event.start_date, end_date=event.end_date,
                    timezone_name=event.timezone,
                    window_start=start.astimezone(dt_timezone.utc),
                    window_end=(start + timedelta(days=1)).astimezone(dt_timezone.utc),
                    viewer_timezone=zone_name,
                )
                if len(occurrences) != 1:
                    return unavailable("calendar_ambiguous_occurrence",
                                       "I couldn't identify exactly one occurrence on that date.")
                occurrence_key = occurrences[0]["occurrence_key"]
            summary_time = (
                event.starts_at.astimezone(zone).strftime("%a %d %b %H:%M")
                if event.starts_at is not None else f"all day {event.start_date}"
            )
            confirm_token = issue_confirmation(
                secret=settings.secret_key, principal=principal,
                event_id=event.id, revision=event.revision,
                occurrence_key=occurrence_key,
            )
            return result(
                success=True,
                text=(
                    f"Cancel \"{event.title}\" ({summary_time})? "
                    f"Reply: confirm {confirm_token}"
                ),
                payload={
                    "calendar_confirmation": {
                        "token": confirm_token,
                        "event_id": str(event.id),
                        "occurrence_key": occurrence_key,
                        "revision": event.revision,
                    },
                    "calendar_status": "confirmation_required",
                },
            )

        if intent == "calendar.availability":
            days = 7
            duration = timedelta(hours=1)
            start_day = now_local.date() + timedelta(days=1)
            window_start = datetime.combine(start_day, time(9), tzinfo=zone)
            window_end = datetime.combine(start_day + timedelta(days=days), time(17), tzinfo=zone)
            page = await calendar.list_owned(
                user=principal, window_start=window_start.astimezone(dt_timezone.utc),
                window_end=window_end.astimezone(dt_timezone.utc), timezone=zone_name,
                include_cancelled=False, limit=200, cursor=None,
            )
            slots: list[dict] = []
            for offset in range(days):
                day = start_day + timedelta(days=offset)
                busy: list[tuple[datetime, datetime]] = []
                for item in page.items:
                    if item.starts_at is None:
                        if item.start_date is not None and item.start_date <= day < (item.end_date or item.start_date):
                            busy.append((datetime.combine(day, time(0), tzinfo=zone),
                                         datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)))
                        continue
                    local_start = item.starts_at.astimezone(zone)
                    local_end = item.ends_at.astimezone(zone)
                    if local_start.date() <= day <= local_end.date():
                        busy.append((max(local_start, datetime.combine(day, time(0), tzinfo=zone)),
                                     min(local_end, datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone))))
                cursor = datetime.combine(day, time(9), tzinfo=zone)
                day_end = datetime.combine(day, time(17), tzinfo=zone)
                while cursor + duration <= day_end and len(slots) < 3:
                    if cursor <= now_local:
                        cursor += timedelta(minutes=30)
                        continue
                    conflict = next((end for start, end in busy if cursor < end and cursor + duration > start), None)
                    if conflict is None:
                        slots.append({"start": cursor.isoformat(), "end": (cursor + duration).isoformat()})
                        cursor += duration
                    else:
                        cursor = conflict + timedelta(minutes=15)
            if not slots:
                text_summary = "I couldn't find a free hour in the next 7 days between 09:00 and 17:00."
            else:
                text_summary = "Free slots:\n" + "\n".join(
                    f"- {datetime.fromisoformat(slot['start']).strftime('%a %d %b %H:%M')}"
                    for slot in slots
                )
            return result(
                success=True, text=text_summary,
                payload={"calendar_free_slots": slots, "calendar_status": "availability"},
            )

        return result(handled=False)
    except CalendarNotFoundError:
        return unavailable("calendar_not_found", "I couldn't find that calendar event.")
    except CalendarConflictError:
        return unavailable(
            "calendar_conflict",
            "That event changed elsewhere. Reload the calendar and try again.",
        )
    except (ValueError, RecurrenceError) as exc:
        return unavailable("calendar_invalid_request", f"Calendar request rejected: {exc}")
    except Exception:
        return unavailable("calendar_unavailable", "The calendar is unavailable right now.")
