# Recurring calendar events: CAL-04 authority and occurrence contract (DRAFT)

Status: draft for implementation. Base: `d77c28945a` (merged CAL-03).
Extends `docs/architecture/personal-calendar-events-authority.md`; the CAL-02
event authority remains the single persistence owner. No UI changes in this
slice; CAL-03 renders whatever the API returns.

## Library qualification

`python-dateutil` `rrulestr`/`rrule` is present in the API image and was probed
against the local environment: a `FREQ=WEEKLY;BYDAY=SU;COUNT=4` rule anchored at
2026-10-25 09:00 America/New_York expands to 13:00Z, then 14:00Z after the DST
change (weekly local time preserved). No custom recurrence engine is written;
RRULE parsing/expansion is delegated to dateutil.

## Decisions

| # | Decision | Recommendation |
|---|---|---|
| D1 | Storage | Recurrence rule text on the existing event row; per-occurrence deviations in a child exceptions table. No occurrence rows for unmodified occurrences. |
| D2 | Occurrence identity | Deterministic key from the original series: UTC basic ISO instant for timed (`20261101T130000Z`), `YYYY-MM-DD` for all-day. Survives overrides; changes only if the series rule is edited. |
| D3 | Expansion | Computed on read with dateutil, bounded by the window (≤366 days) and a hard cap (500 per series per request); exceeding the cap is a 422, never a silent truncation. |
| D4 | Single-occurrence changes | `cancel` and `override` endpoints write an exception row with its own revision and idempotency receipt; the series row is untouched. |
| D5 | This-and-following | One transaction: truncate the original rule before the occurrence and create a new series anchored at it, with one `split` receipt; original revision and new revision both advance. |
| D6 | Series edits | PATCH on the series event with `expected_revision`; existing occurrences whose keys no longer match the new rule disappear, overrides keyed to removed occurrences become inert and are reported in the response. |

## Persistence (migration `supabase/migrations/20261224010000_93_calendar_recurrence.sql`)

Additive only:

- `ALTER TABLE public.personal_calendar_events ADD COLUMN recurrence_rule text`
  (NULL = single event). Existing CHECKs unchanged.
- New `public.personal_calendar_event_exceptions`:
  `id uuid PK`, `tenant_id`, `owner_id`, `series_id uuid`,
  `occurrence_key varchar(64)`, `action varchar(16) CHECK ('cancelled','overridden')`,
  `override_snapshot jsonb NULL`, `revision integer >= 1`,
  `created_at`, `updated_at`,
  `UNIQUE (series_id, occurrence_key)`,
  FK `(series_id, tenant_id, owner_id)` → events scope `ON DELETE CASCADE`,
  tenant RLS enabled + forced with `app.current_tenant_id`.
- New `public.personal_calendar_exception_receipts`: same receipt shape as the
  event receipts (PK tenant/owner/idempotency_key, operation in
  `('cancel','override','split')`, fingerprint, series_id, occurrence_key,
  result_snapshot, revision, correlation_id); tenant RLS enabled + forced.

## Contracts (`core/calendar/contracts.py`, additions)

- `CalendarEvent` gains `recurrence_rule: str | None` and, for API projections,
  `series_id: UUID | None`, `occurrence_key: str | None`,
  `occurrence_override: bool = False`. The stored row keeps rule only.
- `CalendarEventCreate` gains optional `recurrence_rule`; validated by
  `rrulestr` with the event's dtstart and IANA zone. UNTIL for aware DTSTART
  must be UTC (reject otherwise). `COUNT <= 5000`.
- `CalendarOccurrence` = event fields + `occurrence_key`, `series_id`,
  `occurrence_override`, `recurrence_rule`.
- `OccurrenceCancel` / `OccurrenceOverride` (`idempotency_key`,
  `expected_series_revision`, optional replacement fields) and `SeriesSplit`
  (`occurrence_key`, `idempotency_key`, `expected_revision`, optional changes).

## Expansion semantics

- Timed series: `dtstart = starts_at` in the event's stored IANA zone; each
  occurrence keeps the same local wall time across DST (dateutil handles it);
  windows are compared as UTC instants.
- All-day series: `dtstart = start_date` as a civil date; UNTIL is a date;
  expansions use civil dates and are never converted to instants.
- Overrides replace the occurrence's title/description/location/interval; the
  occurrence keeps its original key and series id, and its times must stay
  within the requested window to be returned.
- Cancelled occurrences are omitted from the default projection; with
  `include_cancelled=true` they are returned with `status='cancelled'` and their
  key.
- Overrides apply after expansion; an override whose key is not produced by the
  current rule is ignored but remains stored (reported by series PATCH).
- A series that needs more than 500 occurrences inside the requested window
  returns 422 `calendar_series_expansion_exceeded` with the window echoed;
  clients must narrow the range.

## HTTP additions (write router unless noted)

- `GET /api/calendar/events` — existing projection now returns occurrences
  (series rows are expanded); `series_id`/`occurrence_key` present for series
  occurrences.
- `GET /api/calendar/events/{event_id}/occurrences?from&to&timezone&include_cancelled`
  (read router) — bounded occurrence listing for one series.
- `POST /api/calendar/events/{event_id}/occurrences/{occurrence_key}/cancel`
- `POST /api/calendar/events/{event_id}/occurrences/{occurrence_key}/override`
- `POST /api/calendar/events/{event_id}/split` — this-and-following; body
  includes `occurrence_key`, optional changes, `expected_revision`,
  `idempotency_key`; returns the truncated series, the new series and a
  `split` receipt.
- `PATCH /api/calendar/events/{event_id}` accepts `recurrence_rule` changes and
  returns the updated series plus a list of orphaned override keys.

Errors: 403 authorization, 404 out-of-scope, 409 revision/idempotency/terminal
state, 422 invalid RRULE, unknown key, expansion cap.

## Authorization and lifecycle

Same principal/RBAC/RLS fences as CAL-02. Exceptions cascade with the series;
tenant deletion cascades both. Receipts retained. Idempotency fingerprints bind
operation + series/occurrence identity + expected revision + normalized payload.

## Acceptance matrix (CAL-04)

| Area | Proof |
|---|---|
| Creation | Valid RRULE stored; invalid RRULE and non-UTC UNTIL rejected 422 |
| Expansion | Daily/weekly/monthly/yearly/custom; COUNT and UNTIL; bounded window; 25-hour DST week preserves local wall time (America/New_York) |
| Identity | Same occurrence key across repeated queries and override/cancel operations |
| Single occurrence | Cancel hides it by default, shows it with include_cancelled; override applies only to that occurrence; receipts replay |
| Series edit | PATCH with stale revision 409; new rule re-expands; orphan overrides reported |
| Split | Original truncated before the key; new series continues after it; both revisions and one split receipt committed; replay is idempotent |
| Bounds | >500 occurrences in-window → 422, never silent truncation |
| Isolation | Real PostgreSQL cross-owner/cross-tenant and restricted-role RLS |
| Concurrency | Two concurrent split/override attempts on the same revision → exactly one winner |

Browser acceptance remains CAL-07. `PRODUCTION_HOLD` unchanged.
