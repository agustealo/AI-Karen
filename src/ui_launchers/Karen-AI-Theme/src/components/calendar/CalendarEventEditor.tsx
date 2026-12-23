"use client";

import * as React from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import {
  cancelCalendarEvent, createCalendarEvent, newIdempotencyKey, updateCalendarEvent,
  type CalendarEvent, type CalendarReceipt,
} from "@/components/calendar/calendar-api";

export type CalendarEditorDefaults = {
  allDay: boolean;
  startsAt?: string;
  endsAt?: string;
  startDate?: string;
  endDate?: string;
};

type Props = {
  open: boolean;
  mode: "create" | "edit";
  timezone: string;
  event?: CalendarEvent | null;
  defaults?: CalendarEditorDefaults;
  writable: boolean;
  onClose: () => void;
  onCommitted: (receipt: CalendarReceipt) => void;
  onConflict: () => void;
};

function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + `T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalInput(value: string): string {
  return new Date(value).toISOString();
}

export function CalendarEventEditor({
  open, mode, timezone, event, defaults, writable,
  onClose, onCommitted, onConflict,
}: Props) {
  const initialAllDay = event ? event.start_date !== null : Boolean(defaults?.allDay);
  const [title, setTitle] = React.useState(event?.title ?? "");
  const [description, setDescription] = React.useState(event?.description ?? "");
  const [location, setLocation] = React.useState(event?.location ?? "");
  const [allDay, setAllDay] = React.useState(initialAllDay);
  const [startsAt, setStartsAt] = React.useState(
    toLocalInput(event?.starts_at ?? defaults?.startsAt),
  );
  const [endsAt, setEndsAt] = React.useState(
    toLocalInput(event?.ends_at ?? defaults?.endsAt),
  );
  const [startDate, setStartDate] = React.useState(
    event?.start_date ?? defaults?.startDate ?? "",
  );
  const [endDate, setEndDate] = React.useState(
    event?.end_date ?? defaults?.endDate ?? "",
  );
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState("");
  const [conflict, setConflict] = React.useState(false);
  const [confirmCancel, setConfirmCancel] = React.useState(false);
  const [receipt, setReceipt] = React.useState<CalendarReceipt | null>(null);
  const [idempotencyKey, setIdempotencyKey] = React.useState(() => newIdempotencyKey());
  const lastAttempt = React.useRef<{ payload: string; key: string } | null>(null);
  // Minute-precision local inputs must not reschedule unchanged instants
  // (repeated DST hours, stored seconds); compare against the initial draft.
  const initialTimed = React.useRef({
    startsAt: toLocalInput(event?.starts_at ?? defaults?.startsAt),
    endsAt: toLocalInput(event?.ends_at ?? defaults?.endsAt),
  });
  const initialDates = React.useRef({
    startDate: event?.start_date ?? defaults?.startDate ?? "",
    endDate: event?.end_date ?? defaults?.endDate ?? "",
  });

  React.useEffect(() => {
    if (!open) return;
    setConflict(false);
    setError("");
    setConfirmCancel(false);
    setReceipt(null);
    // A new open, a new event or a refreshed revision starts a new mutation.
    setIdempotencyKey(newIdempotencyKey());
    lastAttempt.current = null;
  }, [open, event?.id, event?.revision, mode]);

  const eventTimezone = event?.timezone || timezone;

  const buildPayload = () => {
    const base = {
      title: title.trim(),
      description: description.trim(),
      location: location.trim(),
      timezone: eventTimezone,
    };
    if (allDay) {
      return {
        ...base,
        start_date: startDate === initialDates.current.startDate && event?.start_date
          ? event.start_date : startDate,
        end_date: endDate === initialDates.current.endDate && event?.end_date
          ? event.end_date : endDate,
        starts_at: null,
        ends_at: null,
      };
    }
    return {
      ...base,
      starts_at: startsAt === initialTimed.current.startsAt && event?.starts_at
        ? event.starts_at : (startsAt ? fromLocalInput(startsAt) : null),
      ends_at: endsAt === initialTimed.current.endsAt && event?.ends_at
        ? event.ends_at : (endsAt ? fromLocalInput(endsAt) : null),
      start_date: null,
      end_date: null,
    };
  };

  const handleFailure = (failure: unknown) => {
    if (failure instanceof ApiError && failure.status === 409) {
      setConflict(true);
      setError("This event changed elsewhere. Authoritative state was refreshed; your input is preserved. Review and save again.");
      onConflict();
      return;
    }
    setError(failure instanceof Error ? failure.message : "Calendar request failed");
  };

  const save = async () => {
    if (!writable || saving) return;
    if (!title.trim()) {
      setError("A title is required.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload = buildPayload();
      const fingerprint = JSON.stringify(payload);
      let key = idempotencyKey;
      if (lastAttempt.current && lastAttempt.current.payload !== fingerprint) {
        // The draft changed since the last attempt: this is a new mutation.
        key = newIdempotencyKey();
        setIdempotencyKey(key);
      }
      lastAttempt.current = { payload: fingerprint, key };
      const result = mode === "edit" && event
        ? await updateCalendarEvent(event.id, event.revision, payload, key)
        : await createCalendarEvent(payload, key);
      setReceipt(result.receipt);
      onCommitted(result.receipt);
    } catch (failure) {
      handleFailure(failure);
    } finally {
      setSaving(false);
    }
  };

  const cancelEvent = async () => {
    if (!event || saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await cancelCalendarEvent(event.id, event.revision, idempotencyKey);
      setReceipt(result.receipt);
      onCommitted(result.receipt);
    } catch (failure) {
      handleFailure(failure);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => {
      if (!next && saving) return; // a pending mutation owns the session
      if (!next) onClose();
    }}>
      <DialogContent
        className="max-h-[90vh] overflow-y-auto sm:max-w-lg"
        onEscapeKeyDown={(event_) => { if (saving) event_.preventDefault(); }}
        onPointerDownOutside={(event_) => { if (saving) event_.preventDefault(); }}
      >
        <DialogHeader>
          <DialogTitle>{mode === "edit" ? "Edit calendar event" : "New calendar event"}</DialogTitle>
          <DialogDescription>
            Times are entered in {timezone}. Stored event timezone: {eventTimezone}.
            All-day events use calendar dates with an exclusive end date and are not shifted.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div>
            <Label htmlFor="calendar-title">Title</Label>
            <Input id="calendar-title" value={title} maxLength={240}
              onChange={(event_) => setTitle(event_.target.value)} />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label htmlFor="calendar-description">Description</Label>
              <Textarea id="calendar-description" rows={2} value={description}
                onChange={(event_) => setDescription(event_.target.value)} />
            </div>
            <div>
              <Label htmlFor="calendar-location">Location</Label>
              <Input id="calendar-location" value={location} maxLength={512}
                onChange={(event_) => setLocation(event_.target.value)} />
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Switch id="calendar-all-day" checked={allDay}
              onCheckedChange={(checked) => setAllDay(checked)} />
            <Label htmlFor="calendar-all-day">All-day event</Label>
          </div>

          {allDay ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="calendar-start-date">Start date</Label>
                <Input id="calendar-start-date" type="date" value={startDate}
                  onChange={(event_) => setStartDate(event_.target.value)} />
              </div>
              <div>
                <Label htmlFor="calendar-end-date">End date (exclusive)</Label>
                <Input id="calendar-end-date" type="date" value={endDate}
                  onChange={(event_) => setEndDate(event_.target.value)} />
              </div>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="calendar-starts-at">Starts</Label>
                <Input id="calendar-starts-at" type="datetime-local" value={startsAt}
                  onChange={(event_) => setStartsAt(event_.target.value)} />
              </div>
              <div>
                <Label htmlFor="calendar-ends-at">Ends</Label>
                <Input id="calendar-ends-at" type="datetime-local" value={endsAt}
                  onChange={(event_) => setEndsAt(event_.target.value)} />
              </div>
            </div>
          )}

          <p className="text-xs text-muted-foreground">
            Keyboard alternative to dragging: change the start and end fields and save.
          </p>

          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          {conflict && <p className="text-xs text-muted-foreground">Reloaded the authoritative event list after the conflict.</p>}
          {receipt && (
            <p role="status" className="text-xs text-muted-foreground">
              Committed revision {receipt.revision} · event {receipt.event_id}
            </p>
          )}

          {confirmCancel ? (
            <div className="rounded-lg border border-destructive/40 p-3 text-sm">
              <p role="alert">Cancel this event? The change is durable and keeps a receipt.</p>
              <div className="mt-2 flex gap-2">
                <Button type="button" variant="destructive" disabled={saving}
                  onClick={() => void cancelEvent()}>Confirm cancel</Button>
                <Button type="button" variant="outline" onClick={() => setConfirmCancel(false)}>Keep event</Button>
              </div>
            </div>
          ) : null}
        </div>

        <DialogFooter className="gap-2">
          {mode === "edit" && writable ? (
            <Button type="button" variant="outline" disabled={saving}
              onClick={() => setConfirmCancel(true)}>Cancel event</Button>
          ) : null}
          <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>Close</Button>
          <Button type="button" disabled={!writable || saving} onClick={() => void save()}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
