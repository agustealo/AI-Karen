# CAL-03 acceptance: interactive calendar workspace

Base: merged CAL-02 authority at `7d65f66eb`. Branch: `feat/calendar-workspace-cal03`.
Local-only; `PRODUCTION_HOLD` unchanged.

## What this slice adds

- FullCalendar Standard 6.1.15 (`core`, `react`, `daygrid`, `timegrid`, `list`,
  `interaction`) as the only calendar engine.
- `CalendarWorkspace`: dedicated primary workspace (navigation key `calendar`,
  dynamically imported with SSR disabled) with month, week, day and list views;
  date selection opens the accessible editor; write capability comes from
  `GET /api/calendar/capabilities` (read router mounted ⇒ read; write mirrors
  the server flag via `app.state.calendar_write_enabled`).
- `CalendarEventEditor`: labelled dialog for create (POST) and edit (PATCH with
  `expected_revision`), all-day vs timed input (exclusive end date), explicit
  "Cancel event" confirmation posting `/cancel`, and receipt display
  (`Committed revision N · event <id>`). Keyboard start/end fields are the
  documented alternative to dragging.
- Visible-window retrieval follows the CAL-02 cursor until `has_more` is false
  (`listCalendarWindow`), so a month view never silently truncates.
- Drag/drop and resize persist with revision protection; a `409` refreshes the
  authoritative window and surfaces a conflict notice; the editor preserves the
  user's input and allows a retry.
- All-day events keep civil dates unchanged (no viewer-timezone shifting).

## Verification

Backend route contract (capabilities + flags + error mapping):
`tests/api_routes/test_calendar_api_behavior.py` — 7 passed inside the API
image.

Frontend (Vitest, jsdom):
`tests/calendar-api.test.ts`, `tests/calendar-event-editor.test.tsx`,
`tests/calendar-workspace.test.tsx` — 20 passed; the updated
`tests/navigation/workspace-navigation.test.tsx` passes with the new
`calendar` destination.
`tsc --noEmit` and ESLint on the changed files — clean.

Not run: signed-in browser acceptance, visual regression, Playwright drag
gestures and screen-reader pass (CAL-07), recurrence (CAL-04), Planner/Jobs
overlays (CAL-06).
