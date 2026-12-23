# CAL-02 acceptance receipts: personal calendar event authority

Base tree: `cc0cb8af3` (origin/main). Branch: `feat/personal-calendar-cal02`.
Scope: CAL-02 only (durable event authority + governed CRUD, timed and all-day).
No UI, chat, recurrence, Jobs/Planner projections, reminders or external sync.
`PRODUCTION_HOLD` unchanged; local stack only.

## Contract

`docs/architecture/personal-calendar-events-authority.md` (v3) records the
approved decisions and the corrections: all-day representation from the first
migration, civil-date retrieval for all-day events in the viewer's zone, cursor
pagination, PATCH null semantics, fingerprint scope, receipt authorization
recheck, lifecycle statement, and the reconciliation note that `1843ac196` /
`5ca391ea2` are absent from this repository and origin.

## Implementation

- Migration `supabase/migrations/20261223010000_92_personal_calendar_events.sql`
  (additive; mutual-exclusion CHECK for timed vs all-day; tenant RLS enabled and
  forced on events and receipts; scope-anchored receipts table).
- `core/calendar/contracts.py`: frozen models, temporal validators,
  `apply_event_patch` for omitted-vs-null semantics and full-candidate
  validation.
- `persistence/repositories/calendar_event_repository.py`: advisory-locked
  idempotency, SHA-256 fingerprints over operation/event/revision/payload,
  revision-guarded writes, snapshot replay, cursor pagination.
- `services/calendar_events.py`: principal validation, RBAC (`calendar:read` /
  `calendar:write`) with audit logging, window/limit bounds, authorization
  before any storage or receipt replay.
- `api_routes/calendar/events.py`: gated read/write routers, dependency-free
  errors mapped to 401/403/404/409/422.
- Wiring: `config_assets/permissions.json` grants `calendar:read` /
  `calendar:write` to the admin and user entries; `server/config.py` flags
  (default false); `server/routers.py` conditional includes; RBAC permission
  grants for `Role.USER`.

## Verification receipts

Local PostgreSQL: `supabase_db_karen_local` (DATABASE_URL from the running API
container), migration applied directly with `psql -v ON_ERROR_STOP=1`:

```
BEGIN ... CREATE TABLE ... CREATE INDEX ... CREATE POLICY ... COMMIT
personal_calendar_events|t|t
personal_calendar_mutation_receipts|t|t
```

Focused suites inside `ai-karen-api:latest` with the worktree mounted and real
`DATABASE_URL`:

```
python -m pytest tests/core/calendar tests/api_routes/test_calendar_api_behavior.py \
  tests/integration/test_personal_calendar_live.py tests/core/planner \
  tests/core/runtime/test_planner_policy_authorization.py -q
106 passed
```

The live module covers, on real PostgreSQL: create/replay/receipt, changed
payload conflict, PATCH merge and stale revision, terminal cancellation,
all-day and cross-midnight window membership, civil-date all-day retrieval
across the dateline (a Honolulu January 1 birthday found from Kiritimati and
absent from the same instants interpreted as a Honolulu civil day), cursor
continuation without
silent truncation (including an ambiguous-midnight Havana all-day case whose
cursor comes from the SQL effective-start column), concurrent updates with
exactly one winner, restart read-back, cross-owner/cross-tenant not-found, and
RLS isolation under the non-superuser `karen_rls_tester` role. RBAC grants are
also proven against the shipped `config_assets/permissions.json` through the
real manager, without mocks.

Separate-process restart proof (two container invocations, new process reads):

```
PHASE1 tenant=195c1786-... owner=5316f704-... event=e49d6b43-... revision=1
PHASE2 event=e49d6b43-... title='Restart proof' revision=1 status=scheduled timezone=UTC
CLEANUP ok
```

Compilation: `python -m compileall` over every changed source file — clean.
Flags: both default `false`; route behavior tests prove routers are absent when
disabled and that the read router exposes no mutation path.

## Status

PASS (CAL-02, local) — repository-level, HTTP-contract-level and real-database
proofs above. NOT_RUN: any browser/signed-in acceptance (CAL-03/CAL-07);
recurrence, exceptions and DST disambiguation (CAL-04); conversational
operations (CAL-05); Planner/Jobs projections and reminders (CAL-06); ICS/CalDAV
(CAL-08/09).

The local migration was applied with `psql`, not the Supabase CLI, so
`supabase_migrations.schema_migrations` was not updated for this version; that
is a local-only bookkeeping fact and does not change the migration file.
