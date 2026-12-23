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
import useAuth from "@/lib/useAuth";
import {
  ApiError, captureApiPrincipalScope, isCurrentApiPrincipalScope,
  type ApiPrincipalScope,
} from "@/lib/api";
import {
  browserTimezone, fetchCalendarCapabilities, listCalendarWindow, newIdempotencyKey,
  toFullCalendarEvent, updateCalendarEvent,
  type CalendarCapabilities, type CalendarEvent,
} from "@/components/calendar/calendar-api";
import {
  CalendarEventEditor, type CalendarEditorDefaults,
} from "@/components/calendar/CalendarEventEditor";

type LoadNotice = "" | "unavailable" | "error";
type MutationNotice = { kind: "conflict" | "error"; refreshFailed: boolean } | null;

function isoDate(value: Date): string {
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
}

/**
 * FullCalendar 6.1.15 clears end when dragging across the all-day boundary.
 * All-day fallbacks advance the civil date (a 25-hour DST day is not 24h of
 * elapsed time); timed fallbacks keep elapsed-hour arithmetic.
 */
export function completeEnd(
  start: Date | null, end: Date | null, allDay: boolean,
): Date | null {
  if (!start) return null;
  if (end) return end;
  if (allDay) {
    return new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1);
  }
  return new Date(start.getTime() + 60 * 60 * 1000);
}

export default function CalendarWorkspace() {
  const { user } = useAuth();
  const timezone = React.useMemo(() => browserTimezone(), []);
  const [capabilities, setCapabilities] = React.useState<CalendarCapabilities | null>(null);
  const [events, setEvents] = React.useState<CalendarEvent[]>([]);
  const [range, setRange] = React.useState<{ start: string; end: string } | null>(null);
  const [notice, setNotice] = React.useState<LoadNotice>("");
  const [mutationNotice, setMutationNotice] = React.useState<MutationNotice>(null);
  const [editorOpen, setEditorOpen] = React.useState(false);
  const [mode, setMode] = React.useState<"create" | "edit">("create");
  const [selected, setSelected] = React.useState<CalendarEvent | null>(null);
  const [defaults, setDefaults] = React.useState<CalendarEditorDefaults>({ allDay: false });
  const requestGeneration = React.useRef(0);
  const rangeRef = React.useRef<{ start: string; end: string } | null>(null);
  const dragKeys = React.useRef(new Map<string, string>());

  const captureScope = React.useCallback((): ApiPrincipalScope | null => {
    if (!user?.tenant_id || !user?.user_id) return null;
    return captureApiPrincipalScope(user.tenant_id, user.user_id);
  }, [user?.tenant_id, user?.user_id]);

  React.useEffect(() => {
    let active = true;
    const scope = captureScope();
    fetchCalendarCapabilities(scope ?? undefined)
      .then((result) => {
        if (!active) return;
        if (scope && !isCurrentApiPrincipalScope(scope)) return;
        setCapabilities(result);
      })
      .catch(() => {
        if (!active) return;
        if (scope && !isCurrentApiPrincipalScope(scope)) return;
        setCapabilities({ read: false, write: false });
        setNotice("unavailable");
      });
    return () => { active = false; };
  }, [captureScope]);

  const loadRange = React.useCallback(async (start: string, end: string): Promise<boolean> => {
    rangeRef.current = { start, end };
    setRange({ start, end });
    if (!capabilities?.read) return true;
    const scope = captureScope();
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    try {
      const items = await listCalendarWindow(start, end, {
        timezone, scope: scope ?? undefined,
      });
      if (generation !== requestGeneration.current) return true; // superseded window
      if (scope && !isCurrentApiPrincipalScope(scope)) return true; // principal changed
      setEvents(items);
      // Keep an open editor bound to the authoritative revision after a
      // conflict-driven refresh; the draft fields live inside the editor.
      setSelected((previous) => (
        previous ? items.find((item) => item.id === previous.id) ?? previous : previous
      ));
      setNotice("");
      return true;
    } catch {
      if (generation !== requestGeneration.current) return true;
      if (scope && !isCurrentApiPrincipalScope(scope)) return true;
      setNotice("error");
      return false;
    }
  }, [capabilities, captureScope, timezone]);

  React.useEffect(() => {
    if (!capabilities?.read || !range) return;
    void loadRange(range.start, range.end);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capabilities?.read]);

  const refresh = React.useCallback(async (): Promise<boolean> => {
    // Resolve the active window at call time; a mutation may finish after the
    // user has navigated to another month or view.
    const active = rangeRef.current;
    if (!active) return true;
    return loadRange(active.start, active.end);
  }, [loadRange]);

  const findEvent = (id: string) => events.find((item) => item.id === id) ?? null;

  const onSelect = (selection: DateSelectArg) => {
    if (!capabilities?.write) return;
    const start = selection.start;
    const end = selection.end ?? completeEnd(start, null, selection.allDay);
    setMode("create");
    setSelected(null);
    setDefaults({
      allDay: selection.allDay,
      startsAt: selection.allDay ? undefined : start.toISOString(),
      endsAt: selection.allDay || !end ? undefined : end.toISOString(),
      startDate: selection.allDay ? isoDate(start) : undefined,
      endDate: selection.allDay && end ? isoDate(end) : undefined,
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

  const dragKey = (id: string, revision: number, payload: unknown): string => {
    const signature = `drag|${id}|${revision}|${JSON.stringify(payload)}`;
    const existing = dragKeys.current.get(signature);
    if (existing) return existing;
    const key = newIdempotencyKey();
    dragKeys.current.set(signature, key);
    return key;
  };

  const persistMove = async (
    id: string, startIso: string | null, endIso: string | null,
    allDay: boolean, startDate: string | null, endDate: string | null,
    revert: () => void,
  ) => {
    const current = findEvent(id);
    if (!current) return;
    const scope = captureScope();
    const payload = {
      starts_at: allDay ? null : startIso,
      ends_at: allDay ? null : endIso,
      start_date: allDay ? startDate : null,
      end_date: allDay ? endDate : null,
    };
    try {
      await updateCalendarEvent(
        id, current.revision, payload, dragKey(id, current.revision, payload),
        scope ?? undefined,
      );
      if (scope && !isCurrentApiPrincipalScope(scope)) return;
      setMutationNotice(null);
      await refresh();
    } catch (failure) {
      revert();
      const refreshed = await refresh();
      if (scope && !isCurrentApiPrincipalScope(scope)) return;
      setMutationNotice({
        kind: failure instanceof ApiError && failure.status === 409 ? "conflict" : "error",
        refreshFailed: !refreshed,
      });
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
      () => info.revert(),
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
      () => info.revert(),
    );
  };

  const openCreate = () => {
    const now = new Date();
    setMode("create");
    setSelected(null);
    setDefaults({
      allDay: false,
      startsAt: now.toISOString(),
      endsAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
    });
    setEditorOpen(true);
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
          <Button type="button" onClick={openCreate}>New event</Button>
        ) : null}
      </div>
    </div>
  );

  if (capabilities && !capabilities.read) {
    return (
      <div className="space-y-2">
        {header}
        <p role="status" className="rounded-lg border p-4 text-sm text-muted-foreground">
          Calendar is not available for this account. Enable the calendar API and
          calendar permissions to use it.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {header}
      {mutationNotice?.kind === "conflict" && (
        <p role="alert" className="rounded-lg border border-amber-500/40 p-2 text-sm">
          Another change updated this event first.
          {mutationNotice.refreshFailed
            ? " The authoritative refresh also failed; reload the calendar before retrying."
            : " Authoritative state was refreshed; retry your change."}
        </p>
      )}
      {mutationNotice?.kind === "error" && (
        <p role="alert" className="rounded-lg border border-destructive/40 p-2 text-sm">
          Calendar change failed.
          {mutationNotice.refreshFailed
            ? " The authoritative refresh also failed; reload the calendar."
            : " Authoritative state was refreshed."}
        </p>
      )}
      {notice === "error" && (
        <p role="alert" className="rounded-lg border border-destructive/40 p-2 text-sm">
          Calendar request failed.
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
        captureScope={captureScope}
        onClose={() => setEditorOpen(false)}
        onCommitted={() => { setEditorOpen(false); void refresh(); }}
        onConflict={() => { void refresh(); }}
      />
    </div>
  );
}
