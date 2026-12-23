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
- Capability availability is per principal: the capabilities route checks the
  authenticated user's `calendar:read`/`calendar:write` RBAC grants as well as
  the server flags.
- Every load and mutation carries the existing `ApiPrincipalScope`, and results
  are applied only while that principal is still current.
- Edit patches include only fields the user changed; untouched values are
  omitted (commit safety for concurrent edits).
- Idempotency keys are bound to operation + event + revision + payload, so a
  failed save and a cancellation never share a retry key.
- A failed drag/resize reverts the optimistic gesture and reports whether the
  authoritative refresh itself succeeded.
- An all-day drag without an end advances the civil date (not 24 elapsed hours),
  so a 25-hour autumn DST day cannot collapse the exclusive end; regression
  covers November 1, 2026 in America/New_York.

## Verification

Backend route contract (capabilities + flags + error mapping):
`tests/api_routes/test_calendar_api_behavior.py` — 7 passed inside the API
image.

Frontend (Vitest, jsdom):
`tests/calendar-api.test.ts`, `tests/calendar-event-editor.test.tsx`,
`tests/calendar-workspace.test.tsx` — 26 passed; the updated
`tests/navigation/workspace-navigation.test.tsx` plus principal-isolation
regressions (`job-canvas-integration`, `settings-ux-ownership`,
`personal-model-credentials`) — 31 further passed.
`tsc --noEmit` and ESLint on the changed files — clean.

Not run: signed-in browser acceptance, visual regression, Playwright drag
gestures and screen-reader pass (CAL-07), recurrence (CAL-04), Planner/Jobs
overlays (CAL-06).
