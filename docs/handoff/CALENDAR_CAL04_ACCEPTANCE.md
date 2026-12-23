# CAL-04 acceptance receipt — durable recurrence

Date: 2026-12-23. Base: `d77c28945a` (CAL-03). Branch
`feat/calendar-recurrence-cal04`. PRODUCTION_HOLD unchanged.

## What landed

- Migration `20261224010000_93_calendar_recurrence.sql`: `recurrence_rule` on
  the event row, `personal_calendar_event_exceptions`,
  `personal_calendar_exception_receipts`; additive, tenant RLS enabled and
  forced, FK scope to `(id, tenant_id, owner_id)`.
- `core/calendar/recurrence.py`: dateutil-backed validation and bounded
  expansion, deterministic occurrence keys, occurrence index, split rules.
- Repository: recurrence-aware `list_owned`, `list_occurrences`,
  `cancel_occurrence`, `override_occurrence`, `split_series`; per-series
  advisory lock + `FOR UPDATE`, revision check, exception receipts and replay.
- Service and routes: `GET /api/calendar/events/{id}/occurrences`,
  `POST .../occurrences/{key}/cancel`, `POST .../occurrences/{key}/override`,
  `POST .../split`; all behind the existing flags and RBAC.
- Contracts accept and validate RRULE; occurrence cancel/override/split
  payloads and responses.

## Corrective pass (independent review P1 findings)

| Finding | Correction | Regression |
|---|---|---|
| Unbounded all-day occurrence index | `series_occurrence_index` breaks at `cap` for both representations; invalid keys fail within the bound | `test_all_day_occurrence_index_terminates_at_the_cap` (asserts < 2s with cap=5) |
| Limits enforced after materialization | All-day expansion now iterates `xafter` from a duration-adjusted lower bound with `count=cap+2`; the cap is checked during iteration; unsupported frequencies (`HOURLY`/`MINUTELY`/`SECONDLY`) and non-positive COUNT/INTERVAL are rejected | `test_all_day_expansion_enforces_the_cap_during_iteration`, `test_unsupported_frequency_and_nonpositive_values_are_rejected` |
| Only one preceding timed occurrence | Timed expansion starts at `window_start - duration`, so every occurrence overlapping the window is returned (daily 3-day event yields three) | `test_long_timed_occurrences_overlapping_the_window_are_all_returned` |
| Case-sensitive COUNT/UNTIL checks | One canonical form (`normalize_rule`) uppercases, strips `RRULE:`, rejects DTSTART and malformed parts; contracts persist the canonical rule; split/count helpers normalize | `test_lowercase_rules_cannot_bypass_count_validation` |

Additional qualification added:
- DST nonexistent (spring-forward 02:30) and ambiguous (fall-back 01:30) local times
  expand to deterministic instants with unique keys.
- Split moves future cancellations/overrides to the new series and they remain
  effective (`test_split_moves_future_exceptions_to_the_new_series`).
- Series rule edits leave orphaned overrides stored but inert.
- Cross-owner and cross-tenant mutation attempts are rejected.
- Pagination over a merged series/single-event window has no missing or
  duplicated ids.
- Reusing an idempotency key with a different payload raises a conflict.

## Verification (local)

| Check | Command | Result |
|---|---|---|
| Calendar unit + route suites | `pytest tests/core/calendar tests/api_routes/test_calendar_api_behavior.py -q` in `ai-karen-api` image | **51 passed** |
| Recurrence helpers | included above | 44 passed |
| Live PostgreSQL recurrence | `pytest tests/integration/test_calendar_recurrence_live.py -q` with the stack `DATABASE_URL` | **10 passed** |
| Migration | applied to local `karen_hermes` DB | `COMMIT`, both tables present |
| Contract smoke | direct repository script | create → expand → cancel → override → split, cleanup OK |

Live cases prove: DST-stable weekly expansion (13:00Z then 14:00Z around
2026-11-01 America/New_York), occurrence keys stable across reads, cancel hidden
by default and shown with `include_cancelled`, cancel receipt replay, stale
series revision 409, single-occurrence override leaving siblings untouched,
split truncating the original to `COUNT=3` and continuing with `COUNT=2` plus
receipt replay, two concurrent cancels yielding exactly one winner, exception
migration across a split, inert orphaned overrides after a rule change, owner
isolation, pagination completeness, and conflicting-key replay rejection.

## Not covered here

- UI recurrence controls (CAL-03 renders the projection; controls are later).
- Browser acceptance (CAL-07).
- No external infrastructure, no production activation.
