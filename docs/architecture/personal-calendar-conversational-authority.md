# Conversational calendar operations: CAL-05 authority contract (DRAFT)

Status: draft for implementation. Base: `5023797fd8` (merged CAL-04).
PRODUCTION_HOLD. No model-facing capability is enabled by this document.

## Scope

Natural-language access to the native calendar through the existing governed
chat runtime — not a new assistant, parser stack or calendar service. The
release surface for CAL-05 is:

- "What am I doing today?" / "What's on my calendar tomorrow?" (read)
- "Schedule a meeting tomorrow at 10." (create)
- "Move my Friday meeting to Monday." (update)
- "Find a free hour next week." (availability read)
- "Cancel only this occurrence." (occurrence cancel, two-step)

Recurrence creation/editing by chat, planner/automation overlays (CAL-06),
external calendars (CAL-08/09) and browser acceptance (CAL-07) are out of scope.

## Audit: the canonical path already exists

| Layer | Authority | Evidence |
|---|---|---|
| Intent routing | `core/cortex/routing_intents.py` `CAPABILITY_ROUTES` | planner/time/automation routes already set `required_capability`, `requires_live_data`, `allow_llm_only=False` |
| Authorization | `core/runtime/direct_capability_executor.py` + `AuthorizedExecutionPlan`/`ActionExecutionGate` | planner capabilities verify `plan.allowed_capabilities` and settings flags before any call |
| Execution | `DirectCapabilityExecutor.execute()` | `planner.read` resolves the authenticated principal and calls `PersonalPlannerService` |
| Calendar authority | `services/calendar_events.CalendarEventService` | RBAC, tenant scope, receipts, recurrence (CAL-02–04) |
| Chat ingress | `core/runtime/chat_runtime.py` `_compose_direct_capability_answer` | direct capability results carry `source_id`/`answer_composition_status` |

There is no calendar intent and no calendar branch in the executor. The
`ToolService` registry is a separate tool surface and is **not** the chat
runtime's governed path; adding a calendar plugin there would create a parallel
execution authority. CAL-05 therefore extends `CAPABILITY_ROUTES` and
`DirectCapabilityExecutor` only.

## Decisions

| # | Decision | Direction |
|---|---|---|
| D1 | Execution path | CORTEX intent → RuntimePolicy → DirectCapabilityExecutor → `CalendarEventService`. No new service, parser package or tool runtime. |
| D2 | Capabilities | `calendar.read`, `calendar.create`, `calendar.update`, `calendar.cancel`, `calendar.availability`; all `requires_live_data=True`, `allow_llm_only=False`. |
| D3 | Flags | Reuse `enable_personal_calendar_read_api` / `enable_personal_calendar_write_api`; no separate chat flags, so chat cannot expose more than the API. Capability availability also requires the RBAC grant via the service. |
| D4 | Identity | `request.context.require_authenticated_user()` only. Never derive tenant/owner from text. |
| D5 | Parsing | Bounded, reviewable regular grammar in `routing_intents.py` (same pattern as planner); unresolved arguments return explicit `missing_fields`, never a guessed mutation. |
| D6 | Cancellation | Two-step: a pending action record bound to principal, event, revision and action; the second utterance must reference the returned token. No unconfirmed destructive call. |
| D7 | Timezone | Resolve the viewer zone from request context (`resolve_location(kind="time")`); missing/invalid zone asks a question and performs no read or write. All-day events remain civil dates in that zone. |
| D8 | Occurrence operations | Use the CAL-04 occurrence keys; "only this occurrence" maps to `cancel_occurrence`/`override_occurrence`, never a series rule edit. |
| D9 | Results | `DirectCapabilityResult` with `source_id`, receipt payload and truthful failure codes; failures are `capability_unavailable`/`degraded`, never model-invented success. |
| D10 | Bounded lookup | Event selection is restricted to a window (default ±31 days, max 366) and a small candidate set; ambiguity returns a numbered question instead of picking one. |

## Capability contracts

| Capability | Inputs (validated) | Behavior | Fail-closed errors |
|---|---|---|---|
| `calendar.read` | window (`today`/`tomorrow`/date/range), timezone | expands series via CAL-04 projection; returns bounded list + `has_more` | flag off, RBAC denied, timezone missing/invalid, expansion cap |
| `calendar.create` | title, start, end/duration, timezone, all-day flag | `CalendarEventService.create` with server-generated idempotency key; returns receipt | flag off, RBAC denied, invalid/ambiguous time, past date without explicit confirmation |
| `calendar.update` | identified event + new start/end (and optional title) | fetch candidate, send PATCH with only changed fields and current revision; 409 refreshes and asks | ambiguity, stale revision, not found, flag off |
| `calendar.cancel` | event + optional occurrence key | step 1 stores pending action (TTL 5 min) and returns token + summary; step 2 with matching token cancels event/occurrence | no pending action, token mismatch/expiry, revision changed |
| `calendar.availability` | window (default next 7 days), duration (default 60 min), timezone | read-only free-slot computation over the same projection, working hours 09:00–17:00 local; bounded scan | flag off, RBAC denied, timezone missing, empty/oversized window |

## Grammar (bounded examples)

- Read: `what (am i|are we) doing today`, `what('s| is) on my calendar (today|tomorrow|<weekday>)`, `show my agenda (for )?(today|tomorrow)`
- Create: `(schedule|create|add) (a |an )?(meeting|event|appointment) (tomorrow|today|<weekday>)? (at|from) <time>`
- Update: `move (my )?<event phrase> (to|from) <day/time>` — event phrase limited to 1–4 words; ambiguous matches ask.
- Cancel: `cancel (only )?(this|the) occurrence (of )?<event phrase> (on|for) <date>` then `confirm <token>`
- Availability: `find (me )?(a )?free (hour|slot) (next week|tomorrow|on <date>)`

Dates/times are resolved against the viewer zone, with DST handled by CAL-04
semantics. Relative words without a zone fail closed.

## Persistence

Additive migration `20261225010000_94_calendar_chat_confirmations.sql`:

- `personal_calendar_chat_pending_actions`: id, tenant/owner, token (uuid,
  unique per principal), capability, target_event_id, occurrence_key, payload
  jsonb, expected_revision, created_at, expires_at, consumed_at; tenant RLS
  enabled + forced; cascade with tenant/user; TTL enforced in the query, not
  only in code.
- No new event storage. No text is persisted; payload contains only validated
  fields after parsing.

## Runtime wiring

- `CAPABILITY_ROUTES` gains the five intents with negative-friendly patterns
  (bare "calendar" or general date talk must not mutate).
- `DirectCapabilityExecutor.execute()` delegates to one `PersonalCalendarCapability`
  helper module (single implementation) that:
  - checks the settings flag and `plan.allowed_capabilities` before parsing;
  - calls `CalendarEventService` with the authenticated principal;
  - maps `CalendarConflictError`/`CalendarNotFoundError`/`ValueError` to
    truthful `degraded` results;
  - consumes one tool-call budget unit per operation.
- `ChatRuntime`'s existing composition treats these like planner results; no
  second answer synthesis for a verified mutation.

## Tests

| Level | Cases |
|---|---|
| Routing | each capability's positive/negative patterns; prose mentioning calendar is not a mutation |
| Parsers | today/tomorrow/weekday/time, DST dates, missing timezone, ambiguity, invalid durations |
| Executor | flag off, plan not authorized, no user, timezone missing, service conflict, service not found, budget exhaustion, successful read/create/update/availability with receipts |
| Confirmation | pending action expiry, token mismatch, revision changed between steps, replay of consumed token |
| Isolation | owner A cannot confirm owner B's token; tenant scope from principal only |
| Live | pending-action TTL/RLS on PostgreSQL; end-to-end create→cancel through executor with real service |

No live model call is required to prove capability routing; CAL-07 owns
signed-in browser acceptance.

## Acceptance matrix (CAL-05)

| Case | PASS condition |
|---|---|
| Agenda question | verified events for the requested day/zone; series expanded; no writes |
| Timezone missing | explicit question; zero service calls |
| Schedule | event persisted; receipt returned; idempotent key bound to payload |
| Move | only changed fields patched; stale revision → conflict → refresh/prompt |
| Cancel occurrence | no mutation on step 1; matching token consumes it once; occurrence key recorded |
| Availability | free slots within bounded window; never invents availability |
| Flag/RBAC off | `capability_unavailable`, no service call |
| Ambiguity | numbered question; no mutation |
| Text injection | tenant/user never taken from text; tool arguments only |

## Rollout

Both flags stay false everywhere; capabilities become reachable only when the
owner enables the API flags and grants `calendar:read`/`calendar:write`.
PRODUCTION_HOLD unchanged; no model qualification is claimed by this slice.
