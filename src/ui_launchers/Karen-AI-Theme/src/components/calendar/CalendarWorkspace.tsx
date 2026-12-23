"use client";

import * as React from "react";
import FullCalendar from "@fullcalendar/react";
import dayGridPlugin from "@fullcalendar/daygrid";
import interactionPlugin from "@fullcalendar/interaction";
import listPlugin from "@fullcalendar/list";
import timeGridPlugin from "@fullcalendar/timegrid";
import type {
  DateSelectArg, EventClickArg, EventDropArg,
} from "@fullcalendar/core";
import type { EventResizeDoneArg } from "@fullcalendar/interaction";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import {
  browserTimezone, fetchCalendarCapabilities, listCalendarWindow, toFullCalendarEvent,
  updateCalendarEvent, type CalendarCapabilities, type CalendarEvent,
} from "@/components/calendar/calendar-api";
import {
  CalendarEventEditor, type CalendarEditorDefaults,
} from "@/components/calendar/CalendarEventEditor";

type Notice = "" | "unavailable" | "error" | "conflict";

function isoDate(value: Date): string {
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
}

/** FullCalendar 6.1.15 clears end when dragging across the all-day boundary. */
function completeEnd(start: Date | null, end: Date | null, allDay: boolean): Date | null {
  if (!start) return null;
  if (end) return end;
  return new Date(start.getTime() + (allDay ? 24 * 60 * 60 * 1000 : 60 * 60 * 1000));
}

export default function CalendarWorkspace() {
  const timezone = React.useMemo(() => browserTimezone(), []);
  const [capabilities, setCapabilities] = React.useState<CalendarCapabilities | null>(null);
  const [events, setEvents] = React.useState<CalendarEvent[]>([]);
  const [range, setRange] = React.useState<{ start: string; end: string } | null>(null);
  const [notice, setNotice] = React.useState<Notice>("");
  const [mutationNotice, setMutationNotice] = React.useState<Notice>("");
  const [editorOpen, setEditorOpen] = React.useState(false);
  const [mode, setMode] = React.useState<"create" | "edit">("create");
  const [selected, setSelected] = React.useState<CalendarEvent | null>(null);
  const [defaults, setDefaults] = React.useState<CalendarEditorDefaults>({ allDay: false });
  const requestGeneration = React.useRef(0);
  const rangeRef = React.useRef<{ start: string; end: string } | null>(null);

  React.useEffect(() => {
    let active = true;
    fetchCalendarCapabilities()
      .then((result) => { if (active) setCapabilities(result); })
      .catch(() => { if (active) { setCapabilities({ read: false, write: false }); setNotice("unavailable"); } });
    return () => { active = false; };
  }, []);

  const loadRange = React.useCallback(async (start: string, end: string) => {
    rangeRef.current = { start, end };
    setRange({ start, end });
    if (!capabilities?.read) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    try {
      const items = await listCalendarWindow(start, end, { timezone });
      if (generation !== requestGeneration.current) return; // superseded window
      setEvents(items);
      // Keep an open editor bound to the authoritative revision after a
      // conflict-driven refresh; the draft fields live inside the editor.
      setSelected((previous) => (
        previous ? items.find((item) => item.id === previous.id) ?? previous : previous
      ));
      setNotice("");
    } catch {
      if (generation !== requestGeneration.current) return;
      setNotice("error");
    }
  }, [capabilities, timezone]);

  React.useEffect(() => {
    if (!capabilities?.read || !range) return;
    void loadRange(range.start, range.end);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capabilities?.read]);

  const refresh = React.useCallback(() => {
    // Resolve the active window at call time; a mutation may finish after the
    // user has navigated to another month or view.
    const active = rangeRef.current;
    if (active) void loadRange(active.start, active.end);
  }, [loadRange]);

  const findEvent = (id: string) => events.find((item) => item.id === id) ?? null;

  const onSelect = (selection: DateSelectArg) => {
    if (!capabilities?.write) return;
    const start = selection.start;
    const end = selection.end ?? new Date(start.getTime() + 60 * 60 * 1000);
    setMode("create");
    setSelected(null);
    setDefaults({
      allDay: selection.allDay,
      startsAt: selection.allDay ? undefined : start.toISOString(),
      endsAt: selection.allDay ? undefined : end.toISOString(),
      startDate: selection.allDay ? isoDate(start) : undefined,
      endDate: selection.allDay ? isoDate(end) : undefined,
    });
    setEditorOpen(true);
  };

  const onEventClick = (info: EventClickArg) => {
    const found = findEvent(info.event.id);
    if (!found) return;
    setMode("edit");
    setSelected(found);
    setEditorOpen(true);
  };

  const persistMove = async (
    id: string, startIso: string | null, endIso: string | null,
    allDay: boolean, startDate: string | null, endDate: string | null,
  ) => {
    const current = findEvent(id);
    if (!current) return;
    try {
      await updateCalendarEvent(id, current.revision, {
        starts_at: allDay ? null : startIso,
        ends_at: allDay ? null : endIso,
        start_date: allDay ? startDate : null,
        end_date: allDay ? endDate : null,
      });
      setMutationNotice("");
      refresh();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409) setMutationNotice("conflict");
      else setMutationNotice("error");
      refresh();
    }
  };

  const onEventDrop = (info: EventDropArg) => {
    const allDay = info.event.allDay;
    const end = completeEnd(info.event.start, info.event.end, allDay);
    void persistMove(
      info.event.id,
      info.event.start?.toISOString() ?? null,
      end?.toISOString() ?? null,
      allDay,
      allDay && info.event.start ? isoDate(info.event.start) : null,
      allDay && end ? isoDate(end) : null,
    );
  };

  const onEventResize = (info: EventResizeDoneArg) => {
    const allDay = info.event.allDay;
    const end = completeEnd(info.event.start, info.event.end, allDay);
    void persistMove(
      info.event.id,
      info.event.start?.toISOString() ?? null,
      end?.toISOString() ?? null,
      allDay,
      allDay && info.event.start ? isoDate(info.event.start) : null,
      allDay && end ? isoDate(end) : null,
    );
  };

  const header = (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 className="text-lg font-semibold">Calendar</h2>
        <p className="text-xs text-muted-foreground">
          Displayed in {timezone}; all-day events keep their calendar dates.
        </p>
      </div>
      <div className="flex items-center gap-2">
        {!capabilities?.write && capabilities?.read ? (
          <span className="text-xs text-muted-foreground">Read-only: calendar writes are disabled.</span>
        ) : null}
        {capabilities?.write ? (
          <Button type="button" onClick={() => {
            const now = new Date();
            setMode("create");
            setSelected(null);
            setDefaults({
              allDay: false,
              startsAt: now.toISOString(),
              endsAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
            });
            setEditorOpen(true);
          }}>New event</Button>
        ) : null}
      </div>
    </div>
  );

  if (capabilities && !capabilities.read) {
    return (
      <div className="space-y-2">
        {header}
        <p role="status" className="rounded-lg border p-4 text-sm text-muted-foreground">
          Calendar is not enabled on this runtime. Enable the calendar read API to use it.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {header}
      {mutationNotice === "conflict" && (
        <p role="alert" className="rounded-lg border border-amber-500/40 p-2 text-sm">
          Another change updated this event first. Authoritative state was refreshed; retry your change.
        </p>
      )}
      {mutationNotice === "error" && (
        <p role="alert" className="rounded-lg border border-destructive/40 p-2 text-sm">
          Calendar change failed. Authoritative state was refreshed.
        </p>
      )}
      {notice === "error" && (
        <p role="alert" className="rounded-lg border border-destructive/40 p-2 text-sm">
          Calendar request failed. Authoritative state was refreshed.
        </p>
      )}
      <div className="rounded-lg border p-2">
        <FullCalendar
          plugins={[dayGridPlugin, timeGridPlugin, listPlugin, interactionPlugin]}
          initialView="dayGridMonth"
          headerToolbar={{
            left: "prev,next today",
            center: "title",
            right: "dayGridMonth,timeGridWeek,timeGridDay,listWeek",
          }}
          height="auto"
          nowIndicator
          selectable={Boolean(capabilities?.write)}
          editable={Boolean(capabilities?.write)}
          forceEventDuration
          defaultAllDayEventDuration={{ days: 1 }}
          defaultTimedEventDuration="01:00"
          events={events.map(toFullCalendarEvent)}
          datesSet={(info) => { void loadRange(info.start.toISOString(), info.end.toISOString()); }}
          select={onSelect}
          eventClick={onEventClick}
          eventDrop={onEventDrop}
          eventResize={onEventResize}
        />
      </div>
      <CalendarEventEditor
        key={`${mode}-${selected?.id ?? "new"}-${editorOpen}`}
        open={editorOpen}
        mode={mode}
        timezone={timezone}
        event={selected}
        defaults={defaults}
        writable={Boolean(capabilities?.write)}
        onClose={() => setEditorOpen(false)}
        onCommitted={() => { setEditorOpen(false); refresh(); }}
        onConflict={refresh}
      />
    </div>
  );
}
