# KIS-UX-11 — Scheduled-occurrence reconciliation (first slice)

Date: 2026-12-24. Baseline: `0a8efb107`. Scope (P0/P1 from the handoff): audit
the cron/scheduler/task authorities, reconcile the stalled occurrences, prevent
duplicate schedules, separate schedule acceptance from deliverable acceptance,
and surface actual schedule state and failure reasons. Chat draft recovery
(draft identity across reloads/models) already exists and is untouched
(KIS-UX-08 receipt).

## Audit

Authorities traced: `automation_tasks` (status + single claim + result receipt +
review fields), `automation_cron_jobs` (schedule/claim/next_run/last_error),
`automation_repository` (`mark_task_running`, `complete_task`,
`claim_due_cron_jobs`, `complete_cron_claim`), the cron executor loop, and the
Jobs/Cron UI. Chat-side draft recovery remains the canonical submission/CAS
machinery.

Confirmed defects (live, owned data):

1. **Permanent stall after the first completed occurrence.** `complete_task`
   clears the claim and leaves the task `ReviewRequired`; `mark_task_running`
   refuses `ReviewRequired` unless a *non-null* claim exists and is expired —
   impossible after completion. Every later occurrence therefore raised a
   generic busy error. The cron executor swallowed dispatch errors: it neither
   completed nor recorded the occurrence, so the schedule retried the same
   occurrence forever with `last_error` NULL. Live evidence: five enabled user
   schedules frozen at 2026-12-23 (e.g. "Update about the latest news in
   Jamaica", next 07:00 the day before), target tasks `ReviewRequired`, no
   claim, no error.
2. **Duplicate active schedules were not prevented** at creation.
3. **`last_error` / `last_run_at` were persisted but not exposed** by the cron
   API or the UI, so failures had no actionable surface.

## Decisions applied (handoff semantics)

- Schedule registration, occurrence execution and deliverable acceptance are
  separate: a terminal deliverable awaiting review is recorded as a
  **blocked occurrence** (`blocked: awaiting review — …`) with the schedule
  advanced to its next occurrence; the deliverable and its review state are
  untouched. No auto-accept was introduced.
- Transient admission failures are recorded on the job (visible reason) while
  the fenced lease is preserved for the existing lease-expiry recovery.
- An occurrence that actually delivers into `ReviewRequired` is not a failure:
  the schedule advances with no error.

## Changes

- `execution.py`: `AutomationTaskAwaitingReview(AutomationTaskBusy)` and a
  `claim_busy_error(task)` classifier used when a claim is refused.
- `cron.py`: extracted `_handle_claimed_cron_job`; classifies awaiting-review
  (complete the occurrence with a blocked reason and advance), transient
  failures (record the reason, keep the lease), and success (advance as
  before). `CronJobResponse` now exposes `last_run_at` and `last_error`.
- `automation_repository.py`: `record_cron_claim_error` (informational update,
  fenced by the claim token) and `find_equivalent_cron`.
- `definitions.py`: refuses creation of an equivalent ACTIVE schedule
  (disabled copies and distinct expressions remain allowed), also translating
  the database constraint race.
- Migration 95: partial unique index on
  `(tenant_id, created_by, job_type, target_id, action, schedule, timezone_id)
  WHERE enabled` as the concurrency backstop.
- `CronJobsPage.tsx`: shows last run time and `Last outcome: …` when present.

## Verification

- Unit: `tests/services/automation/test_cron_reconciliation.py` (blocked
  advances + reason, transient recorded without advancing, ReviewRequired
  delivery not reported as failure), `test_cron_duplicate_guard.py` (refusal +
  distinct allowed), `claim_busy_error` classification, plus the existing
  automation execution/cron-lease suites → see final run below.
- Live (disposable same-tenant fixture, cleaned afterwards):
  - A due occurrence against a `ReviewRequired` claim-less task produced
    `blocked: awaiting review — The previous deliverable is awaiting review; no
    new occurrence was started`, set `last_run_at`, advanced `next_run_at` to
    the next 07:00 and cleared the claim; worker log
    `automation.cron.occurrence.blocked`.
  - The five previously frozen user schedules each now carry the blocked
    reason and a 2026-12-25 next occurrence instead of a silent stall.
  - `GET /api/automation/cron` returned `last_run_at` and `last_error`.
  - Duplicate guard through the real API: first equivalent schedule 200,
    identical second 400 ("An equivalent active schedule already exists"),
    a distinct expression 200.
- Environment note: the API container runs the candidate worktree mount; the
  first live attempt exercised the pre-change code and was discarded, then the
  probe was re-run against the updated mount.

## Second slice — consumed-occurrence reconciliation and deliverable classification

Additional confirmed defect: an attempt that claimed an occurrence, consumed its
idempotency key and then died before finalizing left the request row pointing at
a task that was neither live (expired claim) nor terminal. Every retry raised
`TaskExecutionRequestConflict` and the outer recovery could not read a terminal
receipt (claim not null), so the occurrence could never run again — exactly the
`TaskExecutionRequestConflict: Execution request already consumed or conflicts`
reason recorded on JOBSACC-SIMPLE.

Fix (`automation_repository`): `_reconcile_consumed_scheduled_request`
classifies a consumed occurrence request against the referenced task attempt:

- previous attempt live -> `busy` (no duplicate execution);
- previous attempt terminal and claim-free -> `recoverable` (outer recovery
  returns the durable terminal receipt; unchanged behaviour);
- previous attempt neither live nor terminal (crashed/expired) -> the request
  row is **recycled** to the new execution under the claim-fencing guard;
- foreign target -> `conflict` (unchanged).

`_consume_execution_request` now tolerates the row it just recycled instead of
re-raising a spurious conflict, and manual/manual-UUID paths keep their previous
strict reject behaviour.

Deliverable classification audit: refusals, empty reports and gated runtime
results are already recorded as `Failed` with explicit reasons
(`runtime_execution_failed`, `runtime_gate`) and a `machine_verification`
receipt; `Success` remains reviewer-only. A regression test was added for the
empty-answer and gated cases (no reviewable success).

### Verification (second slice)

- `tests/services/automation` + automation authority: 274 passed, including the
  new empty/gated delivery classification tests.
- Live (disposable fixture reproducing the exact stuck signature — task
  `Running` with an expired claim, consumed request pointing at it, schedule
  due): the worker recycled the request to a new execution
  (`ecbb2dcc… -> 78d969af…`), the task completed as `ReviewRequired` with no
  error, and the schedule advanced to 2026-12-25 13:00 with `last_error` NULL.
  No `TaskExecutionRequestConflict` occurred; fixture cleaned afterwards.

### Remaining KIS-UX-11 scope (NOT_RUN)

- Recurring-intent draft creation/resume surfaces: resolve missing essential
  scheduling information conversationally, resume an existing draft, and
  restore interrupted setup across sessions/models (chat draft recovery exists
  and is untouched; the scheduling-specific resume flow is not implemented).
- Duplicate-*occurrence* prevention beyond the deterministic occurrence key and
  the new recycling rule (e.g. operator-facing replay recovery).
- Browser acceptance for the schedule last-outcome surface.

