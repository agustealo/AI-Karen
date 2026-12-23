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
import { ApiError, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import {
  cancelCalendarEvent, createCalendarEvent, newIdempotencyKey, updateCalendarEvent,
  type CalendarEvent, type CalendarEventInput, type CalendarEventPatch, type CalendarReceipt,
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
  captureScope?: () => ApiPrincipalScope | null;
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
  open, mode, timezone, event, defaults, writable, captureScope,
  onClose, onCommitted, onConflict,
}: Props) {
  const initialAllDay = event ? event.start_date !== null : Boolean(defaults?.allDay);
  // Immutable baseline captured at open: a conflict refresh replaces `event`
  // with authoritative values, but untouched draft fields must stay omitted.
  const baseline = React.useRef({
    title: event?.title ?? "",
    description: event?.description ?? "",
    location: event?.location ?? "",
    allDay: initialAllDay,
  });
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
  // Retry keys are bound to operation + event + revision + payload.
  const attemptKeys = React.useRef(new Map<string, string>());

  React.useEffect(() => {
    if (!open) return;
    setConflict(false);
    setError("");
    setConfirmCancel(false);
    setReceipt(null);
    attemptKeys.current.clear();
  }, [open, event?.id, event?.revision, mode]);

  const eventTimezone = event?.timezone || timezone;

  const keyFor = (operation: string, payload: unknown): string => {
    const signature = [
      operation, event?.id ?? "new", event?.revision ?? 0, JSON.stringify(payload),
    ].join("|");
    const existing = attemptKeys.current.get(signature);
    if (existing) return existing;
    const key = newIdempotencyKey();
    attemptKeys.current.set(signature, key);
    return key;
  };

  const buildCreatePayload = (): CalendarEventInput => {
    const base = {
      title: title.trim(),
      description: description.trim(),
      location: location.trim(),
      timezone: eventTimezone,
    };
    if (allDay) {
      return {
        ...base, start_date: startDate, end_date: endDate,
        starts_at: null, ends_at: null,
      };
    }
    return {
      ...base,
      starts_at: startsAt ? fromLocalInput(startsAt) : null,
      ends_at: endsAt ? fromLocalInput(endsAt) : null,
      start_date: null, end_date: null,
    };
  };

  /** Only fields the user intentionally changed; untouched values are omitted. */
  const buildEditPatch = (): CalendarEventPatch => {
    if (!event) return {};
    const patch: CalendarEventPatch = {};
    if (title.trim() !== baseline.current.title) patch.title = title.trim();
    if (description.trim() !== baseline.current.description) patch.description = description.trim();
    if (location.trim() !== baseline.current.location) patch.location = location.trim();
    const wasAllDay = baseline.current.allDay;
    const timedChanged = startsAt !== initialTimed.current.startsAt
      || endsAt !== initialTimed.current.endsAt;
    const datesChanged = startDate !== initialDates.current.startDate
      || endDate !== initialDates.current.endDate;
    if (allDay !== wasAllDay) {
      if (allDay) {
        Object.assign(patch, {
          start_date: startDate, end_date: endDate,
          starts_at: null, ends_at: null,
        });
      } else {
        Object.assign(patch, {
          starts_at: startsAt ? fromLocalInput(startsAt) : null,
          ends_at: endsAt ? fromLocalInput(endsAt) : null,
          start_date: null, end_date: null,
        });
      }
    } else if (allDay) {
      if (datesChanged) {
        patch.start_date = startDate === initialDates.current.startDate && event.start_date
          ? event.start_date : startDate;
        patch.end_date = endDate === initialDates.current.endDate && event.end_date
          ? event.end_date : endDate;
      }
    } else if (timedChanged) {
      patch.starts_at = startsAt === initialTimed.current.startsAt && event.starts_at
        ? event.starts_at : (startsAt ? fromLocalInput(startsAt) : null);
      patch.ends_at = endsAt === initialTimed.current.endsAt && event.ends_at
        ? event.ends_at : (endsAt ? fromLocalInput(endsAt) : null);
    }
    return patch;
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
    const scope = captureScope?.() ?? null;
    setSaving(true);
    setError("");
    try {
      if (mode === "edit" && event) {
        const patch = buildEditPatch();
        if (Object.keys(patch).length === 0) {
          setError("No changes to save.");
          return;
        }
        const key = keyFor("update", patch);
        const result = await updateCalendarEvent(
          event.id, event.revision, patch, key, scope ?? undefined,
        );
        if (scope && !isCurrentApiPrincipalScope(scope)) return;
        setReceipt(result.receipt);
        onCommitted(result.receipt);
        return;
      }
      const payload = buildCreatePayload();
      const key = keyFor("create", payload);
      const result = await createCalendarEvent(payload, key, scope ?? undefined);
      if (scope && !isCurrentApiPrincipalScope(scope)) return;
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
    const scope = captureScope?.() ?? null;
    setSaving(true);
    setError("");
    try {
      const key = keyFor("cancel", {});
      const result = await cancelCalendarEvent(
        event.id, event.revision, key, scope ?? undefined,
      );
      if (scope && !isCurrentApiPrincipalScope(scope)) return;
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
