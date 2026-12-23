"use client";

import { apiClient, ApiError, type ApiPrincipalScope } from "@/lib/api";

export type CalendarEventStatus = "scheduled" | "cancelled";

export type CalendarEvent = {
  id: string;
  tenant_id: string;
  owner_id: string;
  title: string;
  description: string;
  location: string;
  status: CalendarEventStatus;
  starts_at: string | null;
  ends_at: string | null;
  start_date: string | null;
  end_date: string | null;
  timezone: string;
  revision: number;
  created_at: string;
  updated_at: string;
};

export type CalendarReceipt = {
  event_id: string;
  tenant_id: string;
  revision: number;
  idempotency_key: string;
  persisted_at: string;
  correlation_id: string;
};

export type CalendarPage = {
  items: CalendarEvent[];
  next_cursor: string | null;
  has_more: boolean;
};

export type CalendarMutation = {
  event: CalendarEvent;
  receipt: CalendarReceipt;
};

export type CalendarCapabilities = { read: boolean; write: boolean };

export type CalendarEventInput = {
  title: string;
  description?: string;
  location?: string;
  timezone: string;
  starts_at?: string | null;
  ends_at?: string | null;
  start_date?: string | null;
  end_date?: string | null;
};

export const CALENDAR_MAX_PAGES = 50;

export function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  // RFC 4122 v4 fallback for older jsdom/browsers.
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

export async function fetchCalendarCapabilities(
  scope?: ApiPrincipalScope,
): Promise<CalendarCapabilities> {
  try {
    return await apiClient.get<CalendarCapabilities>("/api/calendar/capabilities", scope);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      return { read: false, write: false };
    }
    throw error;
  }
}

export type ListWindowOptions = {
  timezone?: string;
  includeCancelled?: boolean;
  limit?: number;
  scope?: ApiPrincipalScope;
};

/** Fetch every event in the visible window, following the explicit cursor. */
export async function listCalendarWindow(
  fromIso: string,
  toIso: string,
  options: ListWindowOptions = {},
): Promise<CalendarEvent[]> {
  const timezone = options.timezone || browserTimezone();
  const limit = options.limit ?? 200;
  const collected: CalendarEvent[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < CALENDAR_MAX_PAGES; page += 1) {
    const params = new URLSearchParams({
      from: fromIso, to: toIso, timezone, limit: String(limit),
    });
    if (options.includeCancelled) params.set("include_cancelled", "true");
    if (cursor) params.set("cursor", cursor);
    const result = await apiClient.get<CalendarPage>(
      `/api/calendar/events?${params.toString()}`, options.scope,
    );
    collected.push(...result.items);
    if (!result.has_more) return collected;
    if (!result.next_cursor) {
      throw new Error("Calendar pagination reported more results without a cursor");
    }
    cursor = result.next_cursor;
  }
  throw new Error("Calendar pagination did not converge");
}

export async function createCalendarEvent(
  input: CalendarEventInput, idempotencyKey: string = newIdempotencyKey(),
  scope?: ApiPrincipalScope,
): Promise<CalendarMutation> {
  return apiClient.post<CalendarMutation>("/api/calendar/events", {
    ...input, idempotency_key: idempotencyKey,
  }, {}, scope);
}

export type CalendarEventPatch = Partial<Omit<CalendarEventInput, "timezone">> & {
  title?: string;
  timezone?: string;
};

export async function updateCalendarEvent(
  eventId: string, expectedRevision: number, patch: CalendarEventPatch,
  idempotencyKey: string = newIdempotencyKey(),
  scope?: ApiPrincipalScope,
): Promise<CalendarMutation> {
  return apiClient.patch<CalendarMutation>(
    `/api/calendar/events/${encodeURIComponent(eventId)}`,
    { ...patch, expected_revision: expectedRevision, idempotency_key: idempotencyKey },
    {}, scope,
  );
}

export async function cancelCalendarEvent(
  eventId: string, expectedRevision: number,
  idempotencyKey: string = newIdempotencyKey(),
  scope?: ApiPrincipalScope,
): Promise<CalendarMutation> {
  return apiClient.post<CalendarMutation>(
    `/api/calendar/events/${encodeURIComponent(eventId)}/cancel`,
    { expected_revision: expectedRevision, idempotency_key: idempotencyKey },
    {}, scope,
  );
}

export type FullCalendarShape = {
  id: string;
  title: string;
  start: string;
  end?: string;
  allDay: boolean;
  extendedProps: {
    revision: number;
    timezone: string;
    status: CalendarEventStatus;
    description: string;
    location: string;
  };
};

/** Map the CAL-02 record onto FullCalendar without shifting all-day dates. */
export function toFullCalendarEvent(event: CalendarEvent): FullCalendarShape {
  const allDay = event.start_date !== null;
  return {
    id: event.id,
    title: event.title,
    start: (allDay ? event.start_date : event.starts_at) as string,
    end: (allDay ? event.end_date : event.ends_at) || undefined,
    allDay,
    extendedProps: {
      revision: event.revision,
      timezone: event.timezone,
      status: event.status,
      description: event.description,
      location: event.location,
    },
  };
}
