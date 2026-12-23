# Personal calendar events: CAL-02 authority and CRUD contract

Status: v3, approved with corrections. Base tree: `cc0cb8af3` (origin/main).
Extends `docs/architecture/personal-planner-adversarial-audit-20261019.md`.
Scope: CAL-02 only — durable PostgreSQL event authority and governed CRUD for
single events (timed and all-day). No UI, chat, recurrence, Jobs/Planner
projections, reminders or external sync. v3 corrects all-day retrieval: civil
dates in the viewer's IANA zone, never instant conversion of stored dates.

## Approved decisions

| # | Decision | Verdict |
|---|---|---|
| D1 | Sibling `CalendarEventService` of `PersonalPlannerService` | Approved |
| D2 | Soft cancellation; event history and receipts retained | Approved |
| D3 | Separate read/write flags, both default false | Approved |
| D4 | `calendar:read` / `calendar:write` via existing RBAC authority | Approved |
| D5 | Bounded range queries with explicit overflow handling | Approved, amended: cursor pagination, never silent truncation |

## Reconciliation of the previous candidates

`1843ac196` (native authority) and `5ca391ea2` (FullCalendar workspace) do not
exist in this repository or on origin; `git cat-file -t` fails and
`git fetch origin <sha>` reports no such ref. They cannot be merged or diffed
here, and no duplicate implementation exists in this tree. This contract is the
single lineage: one migration lineage, one repository, one service, one HTTP
contract. The FullCalendar client is not in this tree; CAL-03 reconciles it to
the API below (all-day support retained, PATCH, from/to window, separate flags).
Naming follows this contract: `personal_calendar_events`, not `calendar_events`.

## Ownership boundaries

Calendar owns appointments, meetings, time blocks and personal events. Planner
owns commitments and deadlines. Tasks own executable agent definitions. Jobs own
multi-step executions. The scheduler owns automation triggers; reminders own
notification delivery. A scheduled automation projected onto the calendar stays
owned by the scheduler: moving or cancelling it must invoke the scheduler's
governed operations (CAL-06). Calendar never executes anything.

## Temporal model (mandatory correction: all-day from the first migration)

Exactly one representation per row, enforced by a table CHECK constraint:

| Field | Timed | All-day |
|---|---|---|
| starts_at / ends_at (timestamptz) | required | NULL |
| start_date / end_date (date) | NULL | required |
| timezone (IANA) | required | required |

- All-day `end_date` is exclusive, matching the calendar UI contract.
- All-day dates are timezone-independent values. Membership and display use the
  stored dates; changing the viewer's timezone does not shift a birthday or
  holiday. The stored IANA timezone is provenance for display ordering and
  future recurrence, never taken from the viewer's current zone.
- For window retrieval, all-day events use **civil-date overlap in the viewer's
  IANA zone** (`timezone` query parameter): `start_date < to_date AND end_date > from_date`.
  They are never converted to absolute instants for membership, so a birthday
  saved on January 1 in `Pacific/Honolulu` still appears on January 1 viewed
  from `Pacific/Kiritimati`. An intraday window end still touches its final
  civil day; only an end exactly at local midnight makes that date exclusive.
  Ordering and cursors use the event's effective start expressed in that same
  viewer zone. The event's stored IANA timezone remains provenance and is never
  overwritten by the viewer's zone.
- Timed events keep instant overlap (`starts_at < to AND ends_at > from`).
- `ends_at > starts_at`; `end_date > start_date`; all timestamps tz-aware.

## Persistence

Migration `supabase/migrations/20261223010000_92_personal_calendar_events.sql`,
additive only, mirroring `20261020010000_38_personal_planner.sql`:

- `personal_calendar_events`: id, tenant_id, owner_id, title, description,
  location, status (`scheduled`|`cancelled`), starts_at, ends_at, start_date,
  end_date, timezone, revision, created_at, updated_at;
  `ck_calendar_event_temporal` enforces the mutually exclusive representation;
  `uq_calendar_event_scope (id, tenant_id, owner_id)` anchors receipts;
  partial indexes on `(tenant_id, owner_id, starts_at)` and
  `(tenant_id, owner_id, start_date)`.
- `personal_calendar_mutation_receipts`: PK
  `(tenant_id, owner_id, idempotency_key)`, operation
  (`create`|`update`|`cancel`), SHA-256 `request_fingerprint`, `event_id`,
  `result_snapshot` jsonb, revision, correlation_id, persisted_at; FK to the
  scope constraint with ON DELETE CASCADE.
- Tenant RLS enabled and forced on both tables with `app.current_tenant_id`
  policies, exactly like the planner tables.

## Contracts (`core/calendar/contracts.py`)

Frozen pydantic models, `extra="forbid"`, no client-supplied tenant/owner.

- `CalendarEvent` — full record; validators: IANA zone via `ZoneInfo`, tz-aware
  datetimes, exactly one temporal representation, ordering checks,
  `revision >= 1`, `updated_at >= created_at`.
- `CalendarEventCreate` — `idempotency_key`, title, description?, location?,
  timezone, and either `starts_at`+`ends_at` or `start_date`+`end_date`;
  validated against the same temporal rules.
- `CalendarEventUpdate` — PATCH: `idempotency_key`, required
  `expected_revision`, all mutable fields optional. Omitted fields are
  unchanged; explicit `null` clears a nullable field. `title` and `timezone`
  cannot become null. The service merges the patch onto the stored event and
  validates the **complete candidate**; switching representations requires
  setting the new pair and explicitly nulling the old pair in one patch. A
  patch with no effective change is `422`.
- `CalendarEventCancel` — `idempotency_key`, required `expected_revision`.
- `PersistedCalendarEventReceipt` — event_id, tenant_id, revision,
  idempotency_key, persisted_at, correlation_id.
- `CalendarEventPage` — `items`, `next_cursor` (opaque base64url), `has_more`.

## Mutation semantics

- Idempotency fingerprint covers: operation, event identity (update/cancel;
  create identifies the new event via the receipt), expected revision, and the
  normalized payload (canonical JSON of the effective fields, datetimes in UTC,
  dates ISO). Sorted-key SHA-256.
- Advisory xact lock on `calendar:{tenant}:{owner}:{idempotency_key}` serializes
  duplicate submissions. A stored receipt is only returned after the same
  payload fingerprints match; otherwise `409` and nothing mutates.
- Concurrency: updates and cancels are revision-guarded
  (`WHERE revision = :expected AND status = 'scheduled'`, rowcount checked).
  Two clients racing the same revision produce exactly one success; the loser
  gets `409` and does not change the row.
- Cancellation is terminal in CAL-02: cancelled events reject updates and
  further cancels unless the cancel is an exact receipt replay; they stay
  readable for the owner and appear only with `include_cancelled=true`.
- Authorization is re-checked before any stored receipt is returned: the
  service authorizes first, so a revoked `calendar:write` principal gets `403`
  even when replaying an old key.
- Correlation id is captured from the request and persisted on the receipt.

## HTTP contract (`api_routes/calendar/events.py`, prefix `/api/calendar`)

Read router (flag `KAREN_ENABLE_PERSONAL_CALENDAR_READ_API`):

- `GET /api/calendar/events?from=<iso>&to=<iso>&timezone=<IANA>&include_cancelled=false&limit=50&cursor=<opaque>`
  → `CalendarEventPage`. `from`/`to` required tz-aware instants, `from < to`,
  span ≤ 366 days; `timezone` required and validated (viewer zone for civil-date
  all-day retrieval); `limit` 1..200 (default 50). Overlap: timed
  `starts_at < to AND ends_at > from`; all-day **civil date** overlap
  `start_date < (to AT TIME ZONE timezone)::date AND end_date > (from AT TIME ZONE timezone)::date`.
  Ordering: effective start in the viewer zone, then id. A `limit+1` fetch
  decides `has_more`; when more remain, `next_cursor` is returned — a full page
  never silently hides events. Invalid/unknown cursor or timezone → `422`.
- `GET /api/calendar/events/{event_id}` → `CalendarEvent` including cancelled;
  `404` outside scope.

Write router (flag `KAREN_ENABLE_PERSONAL_CALENDAR_WRITE_API`):

- `POST /api/calendar/events` → `200 {event, receipt}`
- `PATCH /api/calendar/events/{event_id}` → `200 {event, receipt}`
- `POST /api/calendar/events/{event_id}/cancel` → `200 {event, receipt}`

Errors: `401` unauthenticated, `403` authorization, `404` not found/out of
scope, `409` revision/idempotency/terminal-state conflict, `422` validation.
Conflict bodies never echo stored rows. No hard delete is exposed.

## Authorization matrix

| Actor | Read | Write | Notes |
|---|---|---|---|
| Unauthenticated | 401 | 401 | session dependency |
| Disabled / tenantless principal | 403 | 403 | CalendarPrincipal |
| `calendar:read` only | own rows | 403 | RBAC |
| `calendar:write` | own rows | own rows | RBAC + ownership |
| Same tenant, different owner | 404 / empty | 404 | SQL predicate + RLS |
| Different tenant | 404 / empty | 404 | RLS |

Isolation proofs run against a non-superuser `NOBYPASSRLS` role
(`karen_rls_tester` via `SET ROLE`), not only as the database superuser.

## Data lifecycle

- Tenant deletion cascades events and receipts (FK CASCADE).
- Owner FK is RESTRICT, mirroring the planner precedent; account deletion in
  this codebase is deactivation (`admin_user_service.delete_user` →
  `set_user_status(False)`), which retains durable user data. No calendar purge
  or export path is introduced; receipts are audit evidence and are retained
  with their events. A retention/export policy for personal data is an open
  owner decision, recorded here rather than invented in code.

## Feature flags and wiring

- `server/config.py`: `enable_personal_calendar_read_api`,
  `enable_personal_calendar_write_api` (env aliases
  `KAREN_ENABLE_PERSONAL_CALENDAR_READ_API` / `..._WRITE_API`), default `false`.
- `server/routers.py`: conditional includes next to the planner block.
- `auth/rbac_middleware.py`: `CALENDAR_READ = "calendar:read"`,
  `CALENDAR_WRITE = "calendar:write"`, granted to `Role.USER` like planner.

## CAL-02 acceptance matrix (this slice only)

| Area | Proof |
|---|---|
| Persistence | Real PostgreSQL create, read, update, cancel, duplicate replay, and read-back from a fresh process |
| Temporal | Timed, all-day, multi-day all-day, cross-midnight timed; representation transitions via PATCH; date stability across viewer zones |
| Concurrency | Two racing updates on one revision → exactly one success; duplicate submissions → one row/receipt |
| Security | Unauthenticated, cross-owner, cross-tenant (restricted role), read-only write denial, revoked-permission replay → 403 |
| Feature flags | Both off → 404; read-only → GET works, POST on the read path is 405 and calendar-only routes are 404; full → 401/403 enforced |
| Retrieval | Overlapping window membership (instant for timed, civil-date for all-day, including a Honolulu↔Kiritimati dateline case), cancelled filtering, limit/cursor continuation, no silent truncation, invalid cursor/timezone 422 |
| Contracts | Status codes 401/403/404/409/422 and committed receipts with correlation ids |

Live browser/signed-in acceptance is deferred to CAL-03/CAL-07. `PRODUCTION_HOLD`
remains in force; no production activation.
