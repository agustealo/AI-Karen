import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const captured = vi.hoisted(() => ({ props: {} as Record<string, unknown> }));

vi.mock("@fullcalendar/react", () => ({
  default: (props: Record<string, unknown>) => {
    captured.props = props;
    return null;
  },
}));

const calendarApi = vi.hoisted(() => ({
  capabilities: vi.fn(), list: vi.fn(), update: vi.fn(),
}));

vi.mock("@/components/calendar/calendar-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/calendar/calendar-api")>();
  return {
    ...actual,
    fetchCalendarCapabilities: calendarApi.capabilities,
    listCalendarWindow: calendarApi.list,
    updateCalendarEvent: calendarApi.update,
  };
});

import CalendarWorkspace from "@/components/calendar/CalendarWorkspace";
import { ApiError } from "@/lib/api";
import type { CalendarEvent } from "@/components/calendar/calendar-api";

const allDay: CalendarEvent = {
  id: "e2", tenant_id: "t1", owner_id: "u1", title: "Birthday",
  description: "", location: "", status: "scheduled",
  starts_at: null, ends_at: null,
  start_date: "2027-01-01", end_date: "2027-01-02",
  timezone: "Pacific/Honolulu", revision: 1,
  created_at: "2027-01-01T00:00:00Z", updated_at: "2027-01-01T00:00:00Z",
};

beforeEach(() => vi.clearAllMocks());

describe("calendar workspace", () => {
  it("explains when the backend calendar surface is disabled", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: false, write: false });
    render(<CalendarWorkspace />);
    expect(await screen.findByText(/not enabled on this runtime/i)).toBeTruthy();
  });

  it("loads the visible window through the API and maps events", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([allDay]);
    render(<CalendarWorkspace />);
    await waitFor(() => expect(captured.props.datesSet).toBeTruthy());
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await waitFor(() => expect(calendarApi.list).toHaveBeenCalledTimes(1));
    const mapped = captured.props.events as Array<{ start: string; allDay: boolean }>;
    expect(mapped[0]).toMatchObject({ start: "2027-01-01", allDay: true });
    expect(screen.getByRole("button", { name: "New event" })).toBeTruthy();
  });

  it("opens the accessible editor from the New event action", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([]);
    render(<CalendarWorkspace />);
    const button = await screen.findByRole("button", { name: "New event" });
    fireEvent.click(button);
    expect(await screen.findByText("New calendar event")).toBeTruthy();
    expect(screen.getByLabelText("Title")).toBeTruthy();
    expect(screen.getByLabelText("Starts")).toBeTruthy();
  });

  it("binds the editor to the refreshed authoritative revision after a conflict", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([allDay]);
    calendarApi.update.mockResolvedValue({
      event: { ...allDay, revision: 2 },
      receipt: {
        event_id: "e2", tenant_id: "t1", revision: 2, idempotency_key: "k",
        persisted_at: "2027-01-01T00:00:00Z", correlation_id: "c",
      },
    });
    render(<CalendarWorkspace />);
    await waitFor(() => expect(captured.props.datesSet).toBeTruthy());
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await waitFor(() => expect((captured.props.events as unknown[]).length).toBe(1));
    act(() => {
      (captured.props.eventClick as (arg: { event: { id: string } }) => void)({
        event: { id: "e2" },
      });
    });
    expect(await screen.findByText("Edit calendar event")).toBeTruthy();

    // The conflict handler refreshes the window and returns revision 2.
    calendarApi.list.mockResolvedValue([{ ...allDay, revision: 2 }]);
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await waitFor(() => {
      const mapped = captured.props.events as Array<{ extendedProps: { revision: number } }>;
      expect(mapped[0].extendedProps.revision).toBe(2);
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    expect(calendarApi.update.mock.calls[0].slice(0, 2)).toEqual(["e2", 2]);
  });

  it("keeps a mutation conflict notice after the authoritative refresh", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([allDay]);
    calendarApi.update.mockRejectedValue(new ApiError(409, "conflict"));
    render(<CalendarWorkspace />);
    await waitFor(() => expect(captured.props.datesSet).toBeTruthy());
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await waitFor(() => expect((captured.props.events as unknown[]).length).toBe(1));
    await act(async () => {
      (captured.props.eventDrop as (arg: unknown) => void)({
        event: {
          id: "e2", allDay: true,
          start: new Date("2027-01-01T00:00:00Z"),
          end: new Date("2027-01-02T00:00:00Z"),
        },
        revert: vi.fn(),
      });
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/Another change/));
    await waitFor(() => expect(calendarApi.list.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(screen.getByRole("alert").textContent).toMatch(/Another change/);
  });

  it("refreshes the active window after a mutation finishes post-navigation", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([allDay]);
    calendarApi.update.mockResolvedValue({
      event: { ...allDay, revision: 2 },
      receipt: {
        event_id: "e2", tenant_id: "t1", revision: 2, idempotency_key: "k",
        persisted_at: "2027-01-01T00:00:00Z", correlation_id: "c",
      },
    });
    render(<CalendarWorkspace />);
    await waitFor(() => expect(captured.props.datesSet).toBeTruthy());
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2027-03-01T00:00:00Z"),
        end: new Date("2027-04-01T00:00:00Z"),
      });
    });
    await act(async () => {
      (captured.props.eventDrop as (arg: unknown) => void)({
        event: {
          id: "e2", allDay: true,
          start: new Date("2027-01-01T00:00:00Z"),
          end: new Date("2027-01-02T00:00:00Z"),
        },
        revert: vi.fn(),
      });
    });
    await waitFor(() => {
      const calls = calendarApi.list.mock.calls;
      expect(String(calls[calls.length - 1][0])).toContain("2027-03-01");
    });
  });

  it("supplies a complete interval when a drag crosses the all-day boundary", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: true });
    calendarApi.list.mockResolvedValue([allDay]);
    calendarApi.update.mockResolvedValue({
      event: { ...allDay, revision: 2 },
      receipt: {
        event_id: "e2", tenant_id: "t1", revision: 2, idempotency_key: "k",
        persisted_at: "2027-01-01T00:00:00Z", correlation_id: "c",
      },
    });
    render(<CalendarWorkspace />);
    await waitFor(() => expect(captured.props.datesSet).toBeTruthy());
    await act(async () => {
      (captured.props.datesSet as (arg: { start: Date; end: Date }) => void)({
        start: new Date("2026-12-28T00:00:00Z"),
        end: new Date("2027-02-01T00:00:00Z"),
      });
    });
    await act(async () => {
      (captured.props.eventDrop as (arg: unknown) => void)({
        event: {
          id: "e2", allDay: true,
          start: new Date(2027, 0, 3),
          end: null,
        },
        revert: vi.fn(),
      });
    });
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    expect(calendarApi.update.mock.calls[0][2]).toMatchObject({
      start_date: "2027-01-03",
      end_date: "2027-01-04",
    });
  });

  it("marks the surface read-only when writes are disabled", async () => {
    calendarApi.capabilities.mockResolvedValue({ read: true, write: false });
    calendarApi.list.mockResolvedValue([]);
    render(<CalendarWorkspace />);
    expect(await screen.findByText(/writes are disabled/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "New event" })).toBeNull();
  });
});
