import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const calendarApi = vi.hoisted(() => ({
  create: vi.fn(), update: vi.fn(), cancel: vi.fn(),
}));

vi.mock("@/components/calendar/calendar-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/calendar/calendar-api")>();
  return {
    ...actual,
    createCalendarEvent: calendarApi.create,
    updateCalendarEvent: calendarApi.update,
    cancelCalendarEvent: calendarApi.cancel,
  };
});

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return { ApiError };
});

import { ApiError } from "@/lib/api";
import { CalendarEventEditor } from "@/components/calendar/CalendarEventEditor";
import type { CalendarEvent } from "@/components/calendar/calendar-api";

const receipt = {
  event_id: "e1", tenant_id: "t1", revision: 2,
  idempotency_key: "k", persisted_at: "2027-01-01T00:00:00Z", correlation_id: "c",
};

const created: CalendarEvent = {
  id: "e1", tenant_id: "t1", owner_id: "u1", title: "Dentist",
  description: "", location: "", status: "scheduled",
  starts_at: "2027-01-05T09:00:00Z", ends_at: "2027-01-05T10:00:00Z",
  start_date: null, end_date: null, timezone: "UTC", revision: 1,
  created_at: "2027-01-01T00:00:00Z", updated_at: "2027-01-01T00:00:00Z",
};

beforeEach(() => vi.clearAllMocks());

describe("calendar event editor", () => {
  it("creates a timed event with the canonical payload and shows the receipt", async () => {
    calendarApi.create.mockResolvedValue({ event: created, receipt });
    const onCommitted = vi.fn();
    render(
      <CalendarEventEditor
        open mode="create" timezone="UTC" writable
        defaults={{
          allDay: false,
          startsAt: "2027-01-05T09:00:00Z",
          endsAt: "2027-01-05T10:00:00Z",
        }}
        onClose={vi.fn()} onCommitted={onCommitted} onConflict={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Dentist" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.create).toHaveBeenCalledTimes(1));
    expect(calendarApi.create.mock.calls[0][0]).toMatchObject({
      title: "Dentist", timezone: "UTC",
      starts_at: expect.any(String), ends_at: expect.any(String),
      start_date: null, end_date: null,
    });
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
    expect(onCommitted).toHaveBeenCalledWith(receipt);
  });

  it("keeps user input and refreshes authoritative state on a conflict", async () => {
    calendarApi.create.mockRejectedValue(new ApiError(409, "conflict"));
    const onConflict = vi.fn();
    render(
      <CalendarEventEditor
        open mode="create" timezone="UTC" writable
        defaults={{ allDay: true, startDate: "2027-01-01", endDate: "2027-01-02" }}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={onConflict}
      />,
    );
    const title = screen.getByLabelText("Title");
    fireEvent.change(title, { target: { value: "Keep me" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onConflict).toHaveBeenCalledTimes(1));
    expect((title as HTMLInputElement).value).toBe("Keep me");
    expect(screen.getByRole("alert").textContent).toMatch(/changed elsewhere/i);
  });

  it("cancels an event only after explicit confirmation", async () => {
    calendarApi.cancel.mockResolvedValue({ event: { ...created, status: "cancelled" }, receipt });
    const onCommitted = vi.fn();
    render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={created}
        onClose={vi.fn()} onCommitted={onCommitted} onConflict={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel event" }));
    expect(calendarApi.cancel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm cancel" }));
    await waitFor(() => expect(calendarApi.cancel).toHaveBeenCalled());
    expect(calendarApi.cancel.mock.calls[0].slice(0, 2)).toEqual(["e1", 1]);
    expect(onCommitted).toHaveBeenCalledWith(receipt);
  });

  it("reuses the retry key for the same draft and rotates it when the draft changes", async () => {
    calendarApi.create
      .mockRejectedValueOnce(new Error("network lost"))
      .mockRejectedValueOnce(new Error("network lost"))
      .mockResolvedValueOnce({ event: created, receipt });
    render(
      <CalendarEventEditor
        open mode="create" timezone="UTC" writable
        defaults={{ allDay: true, startDate: "2027-01-01", endDate: "2027-01-02" }}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    const title = screen.getByLabelText("Title");
    fireEvent.change(title, { target: { value: "Same draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.create).toHaveBeenCalledTimes(1));
    const firstKey = calendarApi.create.mock.calls[0][1];
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.create).toHaveBeenCalledTimes(2));
    expect(calendarApi.create.mock.calls[1][1]).toBe(firstKey);
    fireEvent.change(title, { target: { value: "Edited draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.create).toHaveBeenCalledTimes(3));
    expect(calendarApi.create.mock.calls[2][1]).not.toBe(firstKey);
  });

  it("preserves unchanged instants when only metadata changes", async () => {
    const dstEvent: CalendarEvent = {
      ...created,
      starts_at: "2026-11-01T06:30:00Z",
      ends_at: "2026-11-01T07:30:00Z",
    };
    calendarApi.update.mockResolvedValue({ event: dstEvent, receipt });
    render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={dstEvent}
        onCommitted={vi.fn()} onClose={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Renamed only" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    expect(calendarApi.update.mock.calls[0][2]).toEqual({ title: "Renamed only" });
  });

  it("labels the timezone that actually interprets the inputs", () => {
    render(
      <CalendarEventEditor
        open mode="edit" timezone="America/New_York" writable event={created}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    expect(screen.getByText(/Times are entered in America\/New_York/)).toBeTruthy();
    expect(screen.getByText(/Stored event timezone: UTC/)).toBeTruthy();
  });

  it("blocks dismissal while a mutation is pending", async () => {
    let release: (value: unknown) => void = () => {};
    calendarApi.create.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    render(
      <CalendarEventEditor
        open mode="create" timezone="UTC" writable
        defaults={{ allDay: true, startDate: "2027-01-01", endDate: "2027-01-02" }}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Pending" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      const closes = screen.getAllByRole("button", { name: "Close" });
      expect(closes.some((button) => (button as HTMLButtonElement).disabled)).toBe(true);
    });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByText("New calendar event")).toBeTruthy();
    await act(async () => {
      release({ event: created, receipt });
    });
  });

  it("sends complete pairs when switching representation", async () => {
    calendarApi.update.mockResolvedValue({ event: created, receipt });
    render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={created}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("switch"));
    fireEvent.change(screen.getByLabelText("Start date"), { target: { value: "2027-01-05" } });
    fireEvent.change(screen.getByLabelText("End date (exclusive)"), { target: { value: "2027-01-06" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    expect(calendarApi.update.mock.calls[0][2]).toMatchObject({
      start_date: "2027-01-05",
      end_date: "2027-01-06",
      starts_at: null,
      ends_at: null,
    });
  });

  it("binds retry keys to the operation and revision", async () => {
    calendarApi.update.mockRejectedValue(new Error("network lost"));
    calendarApi.cancel.mockResolvedValue({ event: { ...created, status: "cancelled" }, receipt });
    render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={created}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Changed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    const updateKey = calendarApi.update.mock.calls[0][3];

    fireEvent.click(screen.getByRole("button", { name: "Cancel event" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm cancel" }));
    await waitFor(() => expect(calendarApi.cancel).toHaveBeenCalled());
    const cancelKey = calendarApi.cancel.mock.calls[0][2];
    expect(cancelKey).not.toBe(updateKey);
  });

  it("omits untouched metadata when a conflict refresh changed it elsewhere", async () => {
    const refreshed: CalendarEvent = {
      ...created, title: "Renamed by someone else", revision: 2,
    };
    calendarApi.update.mockResolvedValue({ event: refreshed, receipt });
    const { rerender } = render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={created}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText("Location"), { target: { value: "Room 9" } });
    rerender(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable event={refreshed}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calendarApi.update).toHaveBeenCalled());
    expect(calendarApi.update.mock.calls[0][1]).toBe(2);
    expect(calendarApi.update.mock.calls[0][2]).toEqual({ location: "Room 9" });
  });

  it("is read-only when writes are disabled", () => {
    render(
      <CalendarEventEditor
        open mode="edit" timezone="UTC" writable={false} event={created}
        onClose={vi.fn()} onCommitted={vi.fn()} onConflict={vi.fn()}
      />,
    );
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Cancel event" })).toBeNull();
  });
});
