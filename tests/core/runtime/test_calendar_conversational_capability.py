"""CAL-05 conversational calendar: routing, parsing, confirmation, executor."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.calendar.contracts import CalendarEvent, CalendarEventPage
from ai_karen_engine.core.calendar.agenda import (
    AgendaItem, AgendaPage, AgendaSourceStatus, AgendaSourceType, AgendaTemporalKind,
)
from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.core.runtime import personal_calendar_capability as cap
from ai_karen_engine.server.config import settings

NY = __import__("zoneinfo").ZoneInfo("America/New_York")


def _user() -> UserData:
    return UserData(
        user_id=str(uuid4()), tenant_id=str(uuid4()), roles=["user"], is_active=True,
    )


def _event(title: str = "Dentist appointment", *, hour: int = 9) -> CalendarEvent:
    start = (datetime.now(NY) + timedelta(days=1)).replace(
        hour=hour, minute=0, second=0, microsecond=0,
    )
    now = datetime.now(timezone.utc)
    return CalendarEvent(
        id=uuid4(), tenant_id=uuid4(), owner_id=uuid4(), title=title,
        description="", location="", status="scheduled",
        starts_at=start, ends_at=start + timedelta(hours=1),
        timezone="America/New_York", revision=3, created_at=now, updated_at=now,
    )


class _Service:
    def __init__(self, items=None):
        self.items = list(items or [])
        self.calls: list[tuple[str, dict]] = []

    async def list_owned(self, **kwargs):
        self.calls.append(("list", kwargs))
        return CalendarEventPage(items=self.items, next_cursor=None, has_more=False)

    async def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        event = _event(kwargs["payload"].title)
        return event, _Receipt(event)

    async def update(self, **kwargs):
        self.calls.append(("update", kwargs))
        event = _event("Moved")
        return event, _Receipt(event)

    async def cancel(self, **kwargs):
        self.calls.append(("cancel", kwargs))
        event = _event("Cancelled")
        return event, _Receipt(event)


class _Receipt:
    def __init__(self, event):
        self._event = event

    def model_dump(self, mode="python"):
        return {"event_id": str(self._event.id), "revision": self._event.revision}


def _request(text: str, user=None, metadata=None):
    return type("Request", (), {
        "messages": [{"role": "user", "content": text}],
        "metadata": metadata if metadata is not None else {
            "timezone": "America/New_York", "timezone_source": "user_selected",
        },
        "context": SimpleNamespace(
            require_authenticated_user=lambda: user,
            correlation_id="cal05-test",
        ),
    })()


class _Meter:
    def __init__(self, allow=True):
        self.allow = allow
        self.used = 0

    async def consume_tool_call(self):
        if not self.allow:
            return False
        self.used += 1
        return True


def _plan(*capabilities: str):
    return SimpleNamespace(allowed_capabilities=list(capabilities))


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(settings, "enable_personal_calendar_read_api", True)
    monkeypatch.setattr(settings, "enable_personal_calendar_write_api", True)


def test_routing_covers_calendar_intents_without_model_only_success():
    cases = {
        "What am I doing today?": "calendar.read",
        "What is on my calendar tomorrow?": "calendar.read",
        "Show my agenda for Friday": "calendar.read",
        "What is Karen doing today?": "calendar.read",
        "What did Karen complete yesterday?": "calendar.read",
        "Schedule a meeting tomorrow at 10.": "calendar.create",
        "Move my dentist appointment to Monday at 3pm": "calendar.update",
        "Cancel my dentist appointment on Friday": "calendar.cancel",
        "Confirm ABCDEFGHIJKLMNOPQRSTUVWXYZ123456": "calendar.cancel",
        "Find a free hour next week": "calendar.availability",
    }
    for text, intent in cases.items():
        decision = resolve_capability_decision(text)
        assert decision.intent == intent, text
        assert decision.requires_tool is True
        assert decision.allow_llm_only is False
    assert resolve_capability_decision("I keep a paper calendar") .intent == "general.chat"


def test_parser_resolves_days_times_and_titles():
    today = date(2027, 3, 3)  # Wednesday
    assert cap.parse_day("what am i doing today", today) == today
    assert cap.parse_day("tomorrow", today) == today + timedelta(days=1)
    assert cap.parse_day("on 2027-04-01", today) == date(2027, 4, 1)
    assert cap.parse_day("next friday", today) == date(2027, 3, 5)
    assert cap.parse_time("schedule at 10", ) == (10, 0)
    assert cap.parse_time("from 2:30pm to 3:30pm") == (14, 30)
    assert cap.parse_time("at 25:00") is None
    title, _, _ = cap.parse_create("Schedule a meeting tomorrow at 10.")
    assert title == "meeting"
    phrase, day_text, occurrence = cap.parse_cancel("Cancel my dentist appointment on Friday")
    assert phrase == "dentist appointment"
    assert day_text == "Friday"
    assert occurrence is False
    phrase, day_text, occurrence = cap.parse_cancel("Cancel only this occurrence of standup on Friday")
    assert phrase == "standup"
    assert occurrence is True


def test_confirmation_is_bound_and_expires():
    user = _user()
    token = cap.issue_confirmation(
        secret=settings.secret_key, principal=user, event_id=uuid4(),
        revision=2, occurrence_key=None,
    )
    payload = cap.verify_confirmation(token, secret=settings.secret_key, principal=user)
    assert payload["rev"] == 2 and payload["act"] == "cancel"

    with pytest.raises(ValueError):
        cap.verify_confirmation(token, secret=settings.secret_key, principal=_user())
    tampered = token[:-2] + ("aa" if not token.endswith("aa") else "bb")
    with pytest.raises(ValueError):
        cap.verify_confirmation(tampered, secret=settings.secret_key, principal=user)
    issued = datetime.now(timezone.utc) - timedelta(seconds=cap.CONFIRM_TTL_SECONDS + 5)
    expired = cap.issue_confirmation(
        secret=settings.secret_key,
        principal=user, event_id=uuid4(), revision=1, occurrence_key=None,
        now=issued,
    )
    with pytest.raises(ValueError):
        cap.verify_confirmation(expired, secret=settings.secret_key, principal=user)


@pytest.mark.asyncio
async def test_flag_and_authorization_fail_closed(monkeypatch):
    service = _Service()
    request = _request("What am I doing today?", _user())
    monkeypatch.setattr(settings, "enable_personal_calendar_read_api", False)
    out = await cap.execute_calendar_capability(
        request=request, decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan("calendar.read"), meter=_Meter(), service=service,
    )
    assert out.success is False and out.error == "calendar_disabled"
    assert service.calls == []

    monkeypatch.setattr(settings, "enable_personal_calendar_read_api", True)
    out = await cap.execute_calendar_capability(
        request=request, decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan(), meter=_Meter(), service=service,
    )
    assert out.success is False and out.error == "calendar_not_authorized"
    assert service.calls == []


@pytest.mark.asyncio
async def test_timezone_is_required_before_any_calendar_call():
    service = _Service()
    request = _request("What am I doing today?", _user(), metadata={})
    out = await cap.execute_calendar_capability(
        request=request, decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan("calendar.read"), meter=_Meter(), service=service,
    )
    assert out.error == "calendar_timezone_required"
    assert service.calls == []


@pytest.mark.asyncio
async def test_unified_agenda_read_reports_every_authorized_source():
    page = AgendaPage(
        window_start=datetime.now(timezone.utc),
        window_end=datetime.now(timezone.utc) + timedelta(days=1),
        timezone="America/New_York",
        items=[
            AgendaItem(
                source_type=AgendaSourceType.SCHEDULER, source_id="cron-1",
                occurrence_id="2026-12-24T12:00:00Z", title="Jamaica news",
                temporal_kind=AgendaTemporalKind.SCHEDULE,
                starts_at=datetime.now(timezone.utc), timezone="America/New_York",
                status="scheduled", allowed_actions=["pause"], revision=1,
            ),
            AgendaItem(
                source_type=AgendaSourceType.PLANNER, source_id="commitment-1",
                title="Submit report", temporal_kind=AgendaTemporalKind.DEADLINE,
                starts_at=datetime.now(timezone.utc) + timedelta(hours=2),
                timezone="America/New_York", status="todo",
                allowed_actions=["complete"], revision=1,
            ),
        ],
        sources=[
            AgendaSourceStatus(source_type=AgendaSourceType.CALENDAR, status="ok"),
            AgendaSourceStatus(source_type=AgendaSourceType.PLANNER, status="ok"),
            AgendaSourceStatus(source_type=AgendaSourceType.SCHEDULER, status="ok"),
            AgendaSourceStatus(source_type=AgendaSourceType.EXECUTION, status="ok"),
        ],
        partial=False,
    )

    class _Agenda:
        def __init__(self):
            self.calls = []

        async def agenda(self, **kwargs):
            self.calls.append(kwargs)
            return page

    agenda = _Agenda()
    out = await cap.execute_calendar_capability(
        request=_request("What am I doing today?", _user()),
        decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan("calendar.read"), meter=_Meter(), agenda_service=agenda,
    )
    assert out.success is True
    assert "[Automation]" in out.text and "[Due]" in out.text
    assert out.payload["agenda_partial"] is False
    assert len(out.payload["agenda_sources"]) == 4
    assert len(agenda.calls) == 1


@pytest.mark.asyncio
async def test_unified_agenda_read_discloses_a_failed_source():
    page = AgendaPage(
        window_start=datetime.now(timezone.utc),
        window_end=datetime.now(timezone.utc) + timedelta(days=1),
        timezone="America/New_York",
        items=[],
        sources=[
            AgendaSourceStatus(source_type=AgendaSourceType.CALENDAR, status="ok"),
            AgendaSourceStatus(
                source_type=AgendaSourceType.PLANNER, status="unavailable",
                error="planner_projection_failed",
            ),
        ],
        partial=True,
    )

    class _Agenda:
        async def agenda(self, **kwargs):
            return page

    out = await cap.execute_calendar_capability(
        request=_request("What am I doing today?", _user()),
        decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan("calendar.read"), meter=_Meter(), agenda_service=_Agenda(),
    )
    assert out.success is True
    assert "Some sources were unavailable: planner" in out.text
    assert out.payload["agenda_partial"] is True


@pytest.mark.asyncio
async def test_read_and_create_use_the_canonical_service():
    event = _event()
    service = _Service([event])
    out = await cap.execute_calendar_capability(
        request=_request("What am I doing today?", _user()),
        decision=SimpleNamespace(intent="calendar.read"),
        plan=_plan("calendar.read"), meter=_Meter(), service=service,
    )
    assert out.success is True and "Dentist appointment" in out.text
    assert service.calls[0][0] == "list" and service.calls[0][1]["limit"] == 100

    out = await cap.execute_calendar_capability(
        request=_request("Schedule a meeting tomorrow at 10.", _user()),
        decision=SimpleNamespace(intent="calendar.create"),
        plan=_plan("calendar.create"), meter=_Meter(), service=service,
    )
    assert out.success is True
    assert service.calls[-1][0] == "create"
    payload = service.calls[-1][1]["payload"]
    assert payload.title == "meeting"
    assert payload.starts_at.astimezone(NY).hour == 10

    out = await cap.execute_calendar_capability(
        request=_request("Schedule a meeting tomorrow.", _user()),
        decision=SimpleNamespace(intent="calendar.create"),
        plan=_plan("calendar.create"), meter=_Meter(), service=service,
    )
    assert out.error == "calendar_missing_fields"
    assert "time" in out.payload["missing_fields"]


@pytest.mark.asyncio
async def test_update_and_availability_use_parsed_targets():
    event = _event()
    service = _Service([event])
    user = _user()
    update = await cap.execute_calendar_capability(
        request=_request("Move my dentist appointment to Monday at 3pm", user),
        decision=SimpleNamespace(intent="calendar.update"),
        plan=_plan("calendar.update"), meter=_Meter(), service=service,
    )
    assert update.success is True, update.error
    call = [entry for call_name, entry in service.calls if call_name == "update"][-1]
    assert call["event_id"] == event.id
    assert call["payload"].starts_at.astimezone(NY).hour == 15
    assert call["payload"].expected_revision == event.revision

    availability = await cap.execute_calendar_capability(
        request=_request("Find a free hour next week", user),
        decision=SimpleNamespace(intent="calendar.availability"),
        plan=_plan("calendar.availability"), meter=_Meter(), service=service,
    )
    assert availability.success is True
    assert len(availability.payload["calendar_free_slots"]) == 3


@pytest.mark.asyncio
async def test_cancel_requires_confirmation_before_mutation():
    event = _event()
    service = _Service([event])
    user = _user()
    step_one = await cap.execute_calendar_capability(
        request=_request("Cancel my dentist appointment", user),
        decision=SimpleNamespace(intent="calendar.cancel"),
        plan=_plan("calendar.cancel"), meter=_Meter(), service=service,
    )
    assert step_one.payload["calendar_status"] == "confirmation_required"
    assert not any(name == "cancel" for name, _ in service.calls)
    token = step_one.payload["calendar_confirmation"]["token"]

    step_two = await cap.execute_calendar_capability(
        request=_request(f"Confirm {token}", user),
        decision=SimpleNamespace(intent="calendar.cancel"),
        plan=_plan("calendar.cancel"), meter=_Meter(), service=service,
    )
    assert step_two.success is True
    assert service.calls[-1][0] == "cancel"
    assert service.calls[-1][1]["event_id"] == event.id

    wrong_user = _user()
    rejected = await cap.execute_calendar_capability(
        request=_request(f"Confirm {token}", wrong_user),
        decision=SimpleNamespace(intent="calendar.cancel"),
        plan=_plan("calendar.cancel"), meter=_Meter(), service=service,
    )
    assert rejected.error == "calendar_confirmation_invalid"
