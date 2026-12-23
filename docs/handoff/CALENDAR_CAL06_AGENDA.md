# CAL-06A/B — authority audit and unified temporal agenda

Date: 2026-12-23. Live main pinned at `47c524048`. Branch
`feat/calendar-unified-agenda-cal06`, tip `b507bf9dc`. PRODUCTION_HOLD unchanged.

## CAL-06A — authority audit (reuse before create)

| Concern | Canonical owner on main | Decision |
|---|---|---|
| Personal events, recurrence, occurrence exceptions | `services/calendar_events.py` → `persistence/repositories/calendar_event_repository.py`; rules in `core/calendar/recurrence.py` | Reused; no new event store |
| Human commitments and deadlines | `services/personal_planner.py` → `personal_planner_repository.py`; contracts in `core/planner/contracts.py` | Reused; added one bounded due-range read |
| Automation schedules / next run | `automation_cron_jobs` via `SqlAutomationRepository`, `next_cron_run` in `services/automation/definitions.py`, cron worker in `api_routes/automation/cron.py` | Reused; the projection only reports `next_run_at` and derived occurrences |
| Task/Job definitions and execution records | `services/job_service.py`, `services/automation/execution.py`, `automation_tasks`/`automation_jobs` | Reused; execution-history projection is not part of this slice |
| Approval / side-effect gate | `RuntimePolicy` + `ActionExecutionGate` (`core/runtime/contracts.py`) | Unchanged; agenda exposes allowed actions only |
| Notifications / reminders | `services/scheduling/scheduler_manager.py` NotificationManager, `services/automation/timers.py` | Audited for CAL-06E; not extended here |

No new persistence table, scheduler or registry was introduced.

### CAL-05 concern findings

- Natural-language interpretation lives in
  `core/runtime/personal_calendar_capability.py` as bounded parse adapters that
  build typed operations; execution stays with `CalendarEventService` and the
  repository. The projection does not add phrase parsers.
- Cancellation confirmation (`issue_confirmation`/`verify_confirmation`) is an
  HMAC token bound to principal, tenant, event, revision, occurrence, action and
  expiry (300 s). It is a destructive-action confirmation, not an execution
  grant; RBAC still authorizes the mutation and the repository enforces
  `expected_revision` and terminal state, so a replayed token cannot overwrite a
  newer revision. There is no server-side nonce store; replay resistance relies
  on revision/terminal-state conflicts. Recorded as a review target, not a
  confirmed defect.
- Recurrence: the projection calls the CAL-04 occurrence projection for series
  rows, so occurrence keys and exceptions stay owned by the recurrence authority.
- Availability: only timed/all-day personal calendar items set
  `blocks_availability=true`; planner deadlines and scheduler occurrences are
  explicitly false. Background automations therefore never read as human busy
  time.

## CAL-06B — unified temporal projection

`GET /api/calendar/agenda?from&to&timezone&sources&limit` returns `AgendaPage`:
each item carries `source_type` (calendar/planner/scheduler/execution), `source_id`,
`occurrence_id`, `title`, temporal kind (timed/all-day/deadline/schedule/execution),
`status`, `blocks_availability`, principal-level `allowed_actions`, `revision`
and `source_reference`. `sources` reports per-authority `ok|denied|unavailable`
and `partial` is true when any source failed, so a failure is never an empty
success. Mutations are not exposed: actions name the owning authority
(`edit_occurrence`, `complete`, `pause`, `reschedule`, `view_execution`). The
projection has no execution method; a scheduled occurrence is display only and
never runs a job because it appears on a date.

Reads conform to each owner's bounds: calendar 200 rows (series projected
through `list_occurrences`) and planner via the new bounded
`list_due_between` (1–20). Scheduler occurrences are derived from the canonical
`next_run_at` using `next_cron_run`, bounded per schedule.

## Verification

| Check | Result |
|---|---|
| `pytest tests/core/calendar/test_calendar_agenda.py -q` | 7 passed |
| Live agenda (authenticated local principal) | 200; sources calendar/planner/scheduler/execution all `ok`, `partial=false` |
| Live items | `scheduler 07:00 NY` (blocks=false), `calendar 10:00 NY` (blocks=true), `planner due 17:00 NY` (blocks=false), next-day scheduler; ordered by instant |
| Allowed actions | calendar `edit/reschedule/cancel`; planner `complete/change_deadline`; scheduler `pause/reschedule` |

Live setup used local-only `.env` flags for the calendar and planner APIs
(untracked); no production or tracked configuration was changed. Test
principal, event, commitment, task and cron were removed after the run.

## Not in this slice

- CAL-06E reminder delivery (selection foundation only; see below).
- Scheduler mutations from chat (move/pause a briefing).
- CAL-07 signed-in browser consumer journey.

## CAL-06E — reminder selection (delivery NOT_RUN)

Audit: delivery today lives in `services/scheduling/scheduler_manager.py`
(NotificationManager: log/email/webhook/memory for autonomous cycles) and
durable countdowns in `services/automation/timers.py` (owned timers). No
calendar-reminder channel, durable reminder table or per-reminder delivery
receipt exists yet, so no existing mechanism was extended and no second
scheduler was created.

Implemented only the truthful foundation in `core/calendar/reminders.py`:
stable `reminder_id`/`cancellation_key` per source occurrence, deduplication,
cancelled/completed exclusion, bounded ordering, and history exclusion. It
performs **no delivery** and records no receipt. Reminder delivery remains
**NOT_RUN** pending an owner decision on which existing channel owns it; do not
present selection as a working reminder feature.

`pytest tests/core/calendar/test_calendar_reminders.py -q` → 6 passed.
