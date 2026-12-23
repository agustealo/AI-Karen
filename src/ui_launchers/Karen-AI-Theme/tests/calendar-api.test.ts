import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), patch: vi.fn(),
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    details?: unknown;
    constructor(status: number, message: string, details?: unknown) {
      super(message);
      this.status = status;
      this.details = details;
      this.name = "ApiError";
    }
  }
  return { apiClient: api, ApiError };
});

import { ApiError } from "@/lib/api";
import {
  cancelCalendarEvent, createCalendarEvent, fetchCalendarCapabilities,
  listCalendarWindow, toFullCalendarEvent, updateCalendarEvent,
  type CalendarEvent,
} from "@/components/calendar/calendar-api";

const timedEvent: CalendarEvent = {
  id: "e1", tenant_id: "t1", owner_id: "u1", title: "Standup",
  description: "", location: "", status: "scheduled",
  starts_at: "2027-01-04T10:00:00Z", ends_at: "2027-01-04T10:30:00Z",
  start_date: null, end_date: null, timezone: "UTC", revision: 3,
  created_at: "2027-01-01T00:00:00Z", updated_at: "2027-01-02T00:00:00Z",
};

const allDayEvent: CalendarEvent = {
  ...timedEvent, id: "e2", title: "Birthday", starts_at: null, ends_at: null,
  start_date: "2027-01-01", end_date: "2027-01-02", timezone: "Pacific/Honolulu",
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe("calendar api client", () => {
  it("returns a disabled capability surface on 404", async () => {
    api.get.mockRejectedValueOnce(new ApiError(404, "not found"));
    await expect(fetchCalendarCapabilities()).resolves.toEqual({ read: false, write: false });
  });

  it("follows the explicit cursor until the window is complete", async () => {
    api.get
      .mockResolvedValueOnce({ items: [timedEvent], has_more: true, next_cursor: "c1" })
      .mockResolvedValueOnce({ items: [allDayEvent], has_more: false, next_cursor: null });
    const events = await listCalendarWindow(
      "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z", { timezone: "UTC" },
    );
    expect(events.map((event) => event.id)).toEqual(["e1", "e2"]);
    expect(api.get).toHaveBeenCalledTimes(2);
    const secondUrl = api.get.mock.calls[1][0] as string;
    expect(secondUrl).toContain("cursor=c1");
    expect(secondUrl).toContain("timezone=UTC");
    expect(secondUrl).toContain("from=2027-01-01T00%3A00%3A00Z");
  });

  it("fails closed when a page claims more results without a cursor", async () => {
    api.get.mockResolvedValueOnce({ items: [], has_more: true, next_cursor: null });
    await expect(listCalendarWindow("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z"))
      .rejects.toThrow(/without a cursor/);
  });

  it("creates, patches and cancels through the canonical contract", async () => {
    api.post.mockResolvedValueOnce({ event: timedEvent, receipt: { event_id: "e1", revision: 1 } });
    await createCalendarEvent({
      title: "Standup", timezone: "UTC",
      starts_at: "2027-01-04T10:00:00Z", ends_at: "2027-01-04T10:30:00Z",
    });
    const createBody = api.post.mock.calls[0][1] as Record<string, unknown>;
    expect(api.post.mock.calls[0][0]).toBe("/api/calendar/events");
    expect(typeof createBody.idempotency_key).toBe("string");

    api.patch.mockResolvedValueOnce({ event: timedEvent, receipt: { event_id: "e1", revision: 4 } });
    await updateCalendarEvent("e1", 3, { title: "Renamed" });
    expect(api.patch.mock.calls[0][0]).toBe("/api/calendar/events/e1");
    expect(api.patch.mock.calls[0][1]).toMatchObject({ title: "Renamed", expected_revision: 3 });

    api.post.mockResolvedValueOnce({ event: timedEvent, receipt: { event_id: "e1", revision: 5 } });
    await cancelCalendarEvent("e1", 4);
    expect(api.post.mock.calls[1][0]).toBe("/api/calendar/events/e1/cancel");
    expect(api.post.mock.calls[1][1]).toMatchObject({ expected_revision: 4 });
  });
  it("threads the principal scope through every calendar request", async () => {
    const scope = { tenant_id: "t", user_id: "u", revision: 7 };
    api.get.mockResolvedValueOnce({ read: true, write: true });
    await fetchCalendarCapabilities(scope);
    expect(api.get.mock.calls.at(-1)?.[1]).toBe(scope);

    api.get.mockResolvedValueOnce({ items: [], has_more: false, next_cursor: null });
    await listCalendarWindow(
      "2027-01-01T00:00:00Z", "2027-01-02T00:00:00Z", { timezone: "UTC", scope },
    );
    expect(api.get.mock.calls.at(-1)?.[1]).toBe(scope);

    api.post.mockResolvedValueOnce({ event: timedEvent, receipt: {} });
    await createCalendarEvent(
      { title: "x", timezone: "UTC", start_date: "2027-01-01", end_date: "2027-01-02" },
      "k", scope,
    );
    expect(api.post.mock.calls.at(-1)?.[3]).toBe(scope);

    api.patch.mockResolvedValueOnce({ event: timedEvent, receipt: {} });
    await updateCalendarEvent("e1", 3, { title: "y" }, "k", scope);
    expect(api.patch.mock.calls.at(-1)?.[3]).toBe(scope);

    api.post.mockResolvedValueOnce({ event: timedEvent, receipt: {} });
    await cancelCalendarEvent("e1", 3, "k", scope);
    expect(api.post.mock.calls.at(-1)?.[3]).toBe(scope);
  });
});

describe("fullcalendar mapping", () => {
  it("keeps all-day civil dates without timezone shifting", () => {
    const mapped = toFullCalendarEvent(allDayEvent);
    expect(mapped.allDay).toBe(true);
    expect(mapped.start).toBe("2027-01-01");
    expect(mapped.end).toBe("2027-01-02");
    expect(mapped.extendedProps.timezone).toBe("Pacific/Honolulu");
    expect(mapped.extendedProps.revision).toBe(3);
  });

  it("maps timed events to their instants", () => {
    const mapped = toFullCalendarEvent(timedEvent);
    expect(mapped.allDay).toBe(false);
    expect(mapped.start).toBe("2027-01-04T10:00:00Z");
    expect(mapped.end).toBe("2027-01-04T10:30:00Z");
  });
});
