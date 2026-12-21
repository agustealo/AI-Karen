# Task and Job Wiring Handoff

**Audit revision:** `main@357c9d7dd29108c4769c5f26a78141aadbab9dd7`
**Audit date:** 2026-12-21
**Release status:** `PRODUCTION_HOLD=true`

## Current live-main baseline — 2026-12-21

This document retains the historical audit below, but the authoritative current
baseline is `main@357c9d7dd29108c4769c5f26a78141aadbab9dd7`.

- **#1618** (`ea86458a...`) wires Jobs UI selections to owner/tenant-scoped
  saved Task Definition references; placeholder agent/name values are not an
  execution authority.
- **#1622** (`8cba48c...`) gates sequence advancement on saved-task verification
  and rejects unattended human-review tasks.
- **#1623** (`dd20e543...`) adds explicit, owner-scoped PostgreSQL recovery for
  legacy inline sequence rows. Recovery is a quiesced, reviewed maintenance
  operation; it does not infer identity, mutate rows automatically, or start
  execution. Unresolved rows fail admission with a typed 409 before claim,
  idempotency consumption, history reset or execution.
- **#1624** (`357c9d7...`) repairs the orchestration runtime wiring: LangGraph
  wrappers await extracted async nodes, and the safety gate uses the canonical
  `ContentSafetyChecker` instead of the unavailable DistilBERT compatibility
  path. Exact-head CI and independent review passed for this slice.

### Verified on the current slices

| Surface | Evidence | Status |
|---|---|---|
| Task Definition -> Job reference persistence | #1618 source/contract gates | Proven at source/CI level |
| Owner/tenant authorization and unresolved-reference fencing | #1623 exact-head gates, including live PostgreSQL proof | Proven at source/CI level |
| Orchestrated async graph and canonical safety wiring | #1624 exact-head gates; local focused suite `81 passed` | Proven at source/CI level |
| Post-merge main quality and first-boot | #1623 post-merge Main Quality passed; #1624 exact-head Main Quality and First-Boot passed | CI-proven; post-merge smoke still tracked separately |
| Jobs UI -> authenticated consumer journey | No provisioned signed-in browser run in this audit | Open |
| Chat -> multi-step Job composition | No governed capability currently creates multi-step Jobs | Open/product decision required |
| Medusa admission and workflow-generation execution | #1624 explicitly stops before this blocker | Open/next engineering slice |

### Required next handoff

1. Reproduce the first real saved-task/job execution with a provisioned,
   authenticated local stack and capture the canonical runtime receipt. The
   next expected failure is at Agent Medusa admission / workflow generation;
   trace the exact `RuntimePolicy` plan, tenant/user/session identity,
   correlation ID and specialist eligibility rather than weakening the gate.
2. Once that path is green, run the signed-in Jobs UI matrix: create a job with
   two saved tasks, read it back, execute it manually, verify ordered receipts,
   fail at task 1, interrupt/cancel, resume/recover, and confirm no duplicate
   claim or advancement. Repeat signed-out and cross-account denial cases.
3. Test the governed chat surface separately. Standalone task creation and
   recurring daily-task scheduling are supported paths; multi-step chat
   sequence authoring is not. Either implement it through `JobService` with
   confirmation/receipt contracts or explicitly exclude it from V1. Do not
   synthesize a Job from chat text outside the canonical authority.
4. Keep legacy recovery administrator-only: backup, quiescence, reviewed
   zero-based mapping, dry-run revision, apply revision, archival verification
   and post-restart readback are required. Recovery is not execution proof.

Do not mark task/job wiring consumer-ready until the browser matrix, Medusa
admission, cross-account isolation, replay/idempotency, failure/cancellation,
interruption recovery and chat product decision have evidence. Keep
`PRODUCTION_HOLD=true`.

## Live-main progress — 2026-12-20

The audit below is retained as the original gap analysis, not a current claim
that the UI still discards selected IDs.

- **#1618 merged:** `ea86458aeee6d326b2b38b86e57fa05fe5471b0c`.
  New Jobs persist ordered `task_id` references and resolve owned saved
  definitions, with explicit file-import cutover. No inline fallback.
- **#1622 merged:** `8cba48cd77ec108305b52325111384013f29e715`.
  Machine verification gates serial advancement; human-review tasks remain
  standalone. All seven applicable exact-head workflows passed, including
  four real PostgreSQL automation tests. All four postmerge workflows passed.
- **#1623 source candidate:** explicit recoverable mapping for already
  persisted PostgreSQL inline jobs. See
  [the offline recovery runbook](../automation-legacy-sequence-recovery.md).
  No user database conversion executed; independent review and CI required.
  The old selection must never be inferred from display labels.
- **Still open:** real signed-in Task/Job browser journeys and chat-to-sequence
  composition. Standalone task and daily schedule chat contracts remain
  separate. No source merge certifies a consumer release.

**PRODUCTION_HOLD=true.** Hermes source integration and Ollama semantic model
qualification are tracked independently.

## Original audit (main@22bbff51)

## Executive finding

Task definitions are substantially wired through the canonical automation authority:

```text
Task UI / governed chat
  -> /api/tasks or direct capability executor
  -> AutomationDefinitionService
  -> SqlAutomationRepository
  -> automation_tasks (PostgreSQL)
  -> execute_saved_task / execute_task_definition
  -> ChatRuntime
```

Sequence jobs have durable storage, ownership fencing, idempotency, interruption evidence and a canonical ChatRuntime adapter, but the sequence composition contract is not wired correctly:

```text
Jobs UI selects saved Task IDs
  -> UI drops the IDs
  -> sends { name, agent: "Configured Agent", instructions }
  -> JobService stores copied JSON steps
  -> JobService reconstructs inline tasks
  -> ChatRuntime executes the inline task
```

Therefore the current Jobs surface claims to “chain existing tasks” but does not execute the selected Task Definitions. The literal `"Configured Agent"` is also not a verified registered-agent selection. This is the primary blocker to declaring Task/Job automation complete.

## Current ownership and verified source paths

| Responsibility | Current owner | Observation |
|---|---|---|
| Saved task definitions | `AutomationDefinitionService` + `SqlAutomationRepository` | Tenant/creator-scoped PostgreSQL authority |
| Task HTTP ingress | `api_routes/automation/tasks.py` | Thin routes for CRUD, execute, review and receipts |
| Saved task execution | `services/automation/execution.py` | Claims and executes saved tasks through the canonical runtime |
| Task runtime adapter | `core/runtime/task_execution.py` | Delegates to ChatRuntime |
| Job definitions | `JobService` + `SqlAutomationRepository` | Durable PostgreSQL job rows, but steps are copied JSON |
| Job execution | `services/job_service.py` | Serial steps, claim lease, heartbeat, dispatch/observation evidence |
| Job HTTP ingress | `api_routes/automation/jobs.py` | CRUD, execute and interruption reconciliation |
| Task UI | `components/automation/TasksPage.tsx` | Live `/api/tasks/`, agent catalog, execution, review and receipts |
| Job UI | `components/automation/JobsPage.tsx` | Live jobs endpoint and task selector, but incorrect payload mapping |
| Governed chat task authoring | `core/runtime/direct_capability_executor.py` | Standalone save-only task and recurring daily schedule paths |
| Chat presentation | `components/chat/KarenAutomationCards.tsx` | Validated proposal and persistence receipts |

## Supported chat paths today

### Standalone task definition

The governed chat path can:

1. Parse an explicit save-only task request.
2. Validate the requested registered agent.
3. Stage a typed proposal.
4. Require confirmation bound to the original user, tenant, conversation and proposal.
5. Persist the task definition after confirmation.
6. Return a validated save receipt.

It does **not** schedule or execute the task. This distinction is correctly disclosed in the receipt card.

### Recurring daily task

The governed chat path can:

1. Collect purpose, daily local time, IANA timezone and registered agent.
2. Refuse to persist while required fields are missing.
3. Require governed `automation.create` authorization.
4. Persist the task and cron commitment through the automation definition authority.
5. Return an owner-bound PostgreSQL schedule receipt.
6. Disclose that storage is confirmed, not execution or delivery.

### Multi-step sequence/job

No governed chat capability currently creates a durable multi-step Job/Sequence. Existing chat automation tests cover standalone task authoring and recurring daily scheduling, not chat-to-job composition.

The product must make one explicit decision:

- **Required V1:** add a typed, confirmation-bound chat sequence proposal and job creation path; or
- **Supported-surface restriction:** clearly state that multi-step sequences are created only in the Jobs UI and ensure chat never implies otherwise.

If chat sequence creation is required, it must reuse the same JobDefinitionService/JobService authority as the UI. It must not create a second chat-specific job store or direct SQL path.

## Required implementation

### 1. Replace copied job steps with Task Definition references

Change the job contract from:

```json
{
  "name": "Research news",
  "agent": "Configured Agent",
  "instructions": "..."
}
```

to a server-validated reference contract, for example:

```json
{
  "task_definition_id": "task_...",
  "step_label": "Research news"
}
```

The exact shape may use `task_id`, but the invariant is mandatory:

- The client submits the selected task ID.
- The server resolves the task through the owner- and tenant-scoped repository.
- The server rejects missing, foreign, deleted or unavailable task definitions.
- The server resolves the primary agent from the saved task; the client cannot supply or override it.
- The persisted job contains references, not a second copy of the task definition.
- Job execution loads the referenced definition under the current owner scope.
- Runtime execution receives the resolved saved definition and the job-scoped execution context.
- Step evidence records both the job step identity and referenced task-definition ID.
- A task definition change must have an explicit policy: pin a definition revision/digest, or make the job use the current definition and disclose that behavior. Do not silently snapshot an unversioned copy.

Do not call `execute_saved_task` from the job for the same task unless the claim/review semantics are deliberately designed for nested execution. The job needs one job claim and one job-owned step evidence stream, while reusing the canonical task-definition/runtime adapter.

### 2. Remove the placeholder agent path

In `JobsPage.tsx`, the current create mapping sends:

```ts
agent: "Configured Agent"
```

Remove this. The selected task ID must be sent. No UI or request field should allow the browser to choose an unverified agent for a saved-task step.

Add a regression assertion that the outgoing job request:

- includes every selected task ID in order;
- contains no placeholder agent;
- cannot be changed by editing display text;
- preserves duplicate task selections only if repeated steps are intentionally supported.

### 3. Add backend job-definition validation and authorization

Job creation currently validates name and description but does not enforce the same task-definition creation entitlement used by saved task creation.

Add a canonical job/workflow-definition authorization check, preferably a dedicated permission such as `WORKFLOW_DEFINITION_CREATE_OWN` if product policy distinguishes it. Reuse the existing identity, tenant and RBAC authority; do not create a job-only permission implementation.

Validate at creation time:

- authenticated user and explicit tenant;
- nonempty name and description;
- at least one step;
- valid step schema;
- every referenced task exists and belongs to the authenticated creator and tenant;
- referenced agents remain registry-valid;
- no unbounded step count or payload size;
- trigger is from an allowed typed set;
- schedule creation, if added later, goes through the cron authority rather than a job-local scheduler.

### 4. Make job results truthful

A Job must not report overall success merely because each ChatRuntime call returned text.

Define step outcome semantics for:

- runtime success;
- runtime degraded;
- machine verification failure;
- human review required;
- authorization denial;
- provider failure;
- cancellation;
- lost claim;
- missing terminal evidence.

If a referenced task has acceptance criteria requiring human review, the job must pause at a governed review state or report a clearly nonterminal outcome. It must not silently convert that state to `Success`.

The job response and UI must expose:

- job status;
- current step;
- referenced task name and ID;
- per-step status;
- runtime correlation ID;
- error/degraded state;
- whether completion is independently verified;
- interruption/reconciliation evidence when applicable.

### 5. Add the missing read/update surface or remove inert expectations

The current surfaces provide create, list, get, delete and execute, but no edit operation and limited run-history visibility.

Choose and implement the supported V1 contract:

- either add owner-scoped update/versioning and a job detail/run-history view; or
- explicitly keep definitions immutable after creation and make that clear in the UI.

Do not expose an edit, history, progress or availability control unless the backend can provide real data.

## Test plan

### Backend unit and contract tests

Add or extend tests for:

1. Job creation with valid task references stores IDs, not copied agent/name execution metadata.
2. Empty steps are rejected.
3. Unknown task ID is rejected.
4. Same-tenant foreign creator task is rejected without disclosure.
5. Cross-tenant task ID is rejected without disclosure.
6. Deleted task reference is rejected or the job is clearly marked unavailable according to the chosen lifecycle policy.
7. Job creation requires the intended RBAC entitlement.
8. Job execution resolves the saved task definition and its registered primary agent.
9. The browser-supplied agent cannot override the saved task agent.
10. A two-step job executes in order using two resolved task definitions.
11. Runtime failure stops the chain and records a truthful failed step.
12. Degraded result never becomes successful job completion.
13. Missing observation evidence remains unreconciled.
14. Claim loss cannot publish success or failure for a stale owner.
15. Replayed idempotency key never starts a second job attempt.
16. Job and task request keys remain owner- and tenant-scoped.
17. Job step evidence includes the referenced task ID and job-scoped correlation identity.
18. Job completion reflects human-review or machine-verification requirements.

Existing relevant coverage includes:

- `tests/api/test_task_definition_routes.py`
- `tests/api/test_job_execution_routes.py`
- `tests/services/automation/test_job_execution.py`
- `tests/services/automation/test_task_claim_ownership.py`
- `tests/integration/test_live_automation_task_claims.py`
- `tests/core/runtime/test_chat_personal_planner_create.py`
- `tests/core/runtime/test_planner_direct_capability_route.py`

The existing job execution tests primarily prove lease, authorization, idempotency and evidence behavior using mocked step JSON. They do not prove reuse of persisted Task Definitions. Add that missing vertical contract instead of weakening the existing tests.

### Frontend unit/component tests

Add coverage for:

1. Selecting a Task Definition puts its real ID in the job creation payload.
2. The selected task's registered agent is displayed from backend data and is not replaced with a placeholder.
3. Job creation success refreshes the canonical job list.
4. Job creation failure displays a truthful error and does not show a saved job.
5. Task creation success refreshes the canonical task list.
6. Task UI execution uses a fresh UUIDv4 and does not duplicate a request after an uncertain response.
7. Explicit retry reuses the original request key.
8. Task review and rejection update the canonical task state.
9. Job execution shows running, failed, abandoned and completed states from backend data.
10. Interruption evidence blocks unsafe restart and abandonment requires explicit confirmation.
11. Delayed responses from a previous principal are never rendered.
12. Signed-out and cross-account data are never shown as verified empty.
13. Malformed chat proposals/receipts render no success card.
14. Chat receipts link to the real Task Management/Schedules surfaces.

Existing UI tests cover principal fencing and transport recovery but do not cover successful task/job form submission as a real backend contract.

### Governed chat tests

Retain and extend the existing chat tests for:

- standalone task proposal;
- confirmation binding;
- standalone task persistence receipt;
- daily recurring task clarification;
- recurring task persistence receipt;
- missing/ambiguous fields;
- denial before persistence;
- replay with stable mutation identity;
- forged receipt rejection;
- cross-owner receipt rejection.

If sequence creation is a V1 requirement, add:

1. “Create a sequence with these existing tasks” produces a typed proposal only.
2. No job is persisted before confirmation.
3. Confirmation is bound to the exact task IDs, order, owner, tenant and conversation.
4. A changed task list or stale proposal is rejected.
5. Successful confirmation calls the canonical JobService/definition authority.
6. Chat returns a validated job-definition receipt, not a claim that the job ran.
7. Chat cannot execute or schedule the job without the separate governed action path.
8. Replay returns the original receipt without duplicating the job.

### Real browser acceptance

Run against a real signed-in build with PostgreSQL, Redis and the actual API. Do not use mocked backend responses for acceptance.

Required journeys:

| Journey | Expected proof |
|---|---|
| Task UI: create task | Task appears after refresh from `/api/tasks/` |
| Task UI: execute task | Real execution request, runtime correlation, truthful status |
| Task UI: review | Approve/reject changes the durable task state and history |
| Task UI: receipts | Governed receipts are owner-scoped and independently labeled |
| Jobs UI: select two tasks | Payload contains the two real task IDs in order |
| Jobs UI: execute sequence | Each step resolves and executes its selected saved definition |
| Jobs UI: failure | Chain stops at failed step; no false success |
| Jobs UI: interruption | Evidence is shown; restart is blocked until explicit reconciliation |
| Chat: standalone save | Proposal, confirmation, PostgreSQL save receipt; no schedule/run claim |
| Chat: recurring task | Clarification, confirmation, cron/task receipt; no delivery claim |
| Chat: sequence, if supported | Typed proposal, confirmation, durable job receipt |
| Reload/reconnect | Durable definitions and terminal state recover from PostgreSQL |
| Account A/B | No task, job, receipt or evidence crosses owner/tenant scope |
| Signed out | Reads and mutations are denied; UI does not render verified empty |
| Responsive/keyboard | Task and Job surfaces work at 320/390/768/1024/1440 widths |

Existing opt-in browser suites:

- `automation-visual-acceptance.spec.ts`
- `automation-transport-recovery.spec.ts`
- `automation-two-account-acceptance.spec.ts`

These are useful foundations but do not close the missing task-reference execution journey by themselves.

## Verification commands

Per `AGENTS.md`, the cloud agent cannot certify the local Docker/PostgreSQL/Redis/browser path. The local team should run the focused tests first:

```bash
pytest -q \
  tests/api/test_task_definition_routes.py \
  tests/api/test_job_execution_routes.py \
  tests/services/automation/test_job_execution.py \
  tests/services/automation/test_task_claim_ownership.py \
  tests/core/runtime/test_chat_personal_planner_create.py \
  tests/core/runtime/test_planner_direct_capability_route.py

cd src/ui_launchers/Karen-AI-Theme
npm ci
npx tsc --noEmit
npx vitest run \
  src/components/automation/TasksJobs.principalFence.test.tsx \
  src/components/automation/CronJobsPage.principalFence.test.tsx \
  src/components/chat/KarenAutomationCards.test.tsx
```

Then run the real browser acceptance with the required explicit environment flags and sanitized account fixtures. A green source/CI run is not a consumer-acceptance certificate.

## Exit criteria

Do not mark this slice complete until all are true:

- Jobs persist and execute real Task Definition references.
- No placeholder agent reaches a job execution request.
- Job creation is permission-gated and owner/tenant scoped.
- Job execution remains under one durable claim and one truthful evidence path.
- Task and Job UI forms are tested for real request payloads and canonical readback.
- Chat task paths remain confirmation-bound and receipt-truthful.
- Chat sequence authoring is either implemented and tested or explicitly excluded from the supported surface.
- Focused backend and frontend tests pass on the exact PR head.
- Real browser journeys pass on a provisioned local build.
- Cross-account isolation, signed-out denial, replay, failure, cancellation and interruption recovery are proven.
- `PRODUCTION_HOLD=true` remains until the broader release gates are independently satisfied.

## First-pass implementation and proof

PR [#1618](https://github.com/agustealo/AI-Karen/pull/1618) implements the first wiring slice on branch `fix/task-job-reference-wiring-20261219`, exact head `c8edc9c4bb099612454caf8b74f1562ef89aed0f`.

Implemented:

- Jobs UI submits selected `task_id` values in order; it no longer sends the placeholder `"Configured Agent"`.
- Job creation requires owner/tenant-scoped saved Task Definitions and rejects missing, unknown, unavailable or unauthorized references.
- Display names and registered primary agents are server-resolved; forged browser name/agent fields are ignored.
- Job execution resolves each saved Task Definition at the step boundary, uses a job-scoped runtime identity, and preserves the existing claim, heartbeat, idempotency and evidence path.
- Step results carry the referenced Task Definition ID.
- Backend regression tests cover normalized reference persistence, forged-field rejection, missing/unknown references and runtime resolution.

Exact-head proof:

| Gate | Result |
|---|---|
| Automation Authority Gate | Passed |
| Live PostgreSQL Profile Memory Proof | Passed |
| DEV_FAST focused validation | Passed |
| Frontend fast validation | Passed |
| Main Quality Gate | Passed |
| Production First-Boot Smoke | Passed |
| First-Boot Acceptance | Passed |

The first pass is therefore source- and CI-proven for the repaired Task Definition -> Sequence Job wiring. It has not been merged or deployed, and `PRODUCTION_HOLD=true` remains in force.

## Remaining completion gates

The following are still intentionally open:

- Real signed-in browser proof for creating, executing, failing, interrupting and recovering a two-task sequence through the Jobs UI.
- Cross-account and signed-out browser proof for task/job/receipt isolation.
- A frontend interaction assertion for the actual create request payload and canonical readback; current source and full frontend CI are green, but the live browser journey remains the stronger proof.
- A product decision and implementation for chat-created multi-step sequences. Current governed chat supports standalone saved tasks and recurring daily tasks, but does not create multi-step Jobs.
- Job definition versioning/pinning policy and explicit handling of edits/deleted referenced tasks.
- A final independent review and merge decision.

## Current status

**Source wiring:** first pass complete for Task Definition -> Sequence Job references.  
**Task definitions:** wired through UI, governed chat, PostgreSQL authority and canonical runtime paths.  
**Jobs/sequences:** selected saved Task Definitions are now persisted as references and resolved at execution time; fencing, idempotency and evidence remain in the existing job authority.  
**Chat sequence authoring:** absent from the current governed capability set; either implement it through the same JobService authority or explicitly exclude it from V1.  
**Unit/contract evidence:** focused and full exact-head CI passed.  
**Live consumer evidence:** not yet available; browser/database journey remains required.  
**Next owner priority:** provision the real signed-in browser journey, then close the chat sequence product decision without adding a competing runtime or store.

## 2026-12-20 integration reconciliation and acceptance-gating candidate

The preceding status is historical. #1618 was merged into `main` at
`ea86458aeee6d326b2b38b86e57fa05fe5471b0c`; live main at this audit is
`84fb132f6012fdd6834c6ac0c0760853079b23f2`. The merged #1618 also added
an owner-bound, atomic legacy **file** import. This is not a conversion of
previously persisted PostgreSQL inline job steps. Do not infer a task ID from
the old display name/placeholder agent, delete old definitions, or re-run
interrupted attempts. The existing database-row conversion remains separate.

The sequence acceptance candidate reuses `JobService`, the canonical task
adapter and `assess_structured_output`, and extends the existing fenced job
step journal. It distinguishes observed runtime completion from advancement:

- Preflight all saved tasks under the existing job claim, then re-resolve each
  step immediately before its dispatch. A step executes the resolved saved
  definition snapshot; later changes apply at the next resolution, not to an
  already-dispatched step. Missing definitions and invalid contracts stop the
  chain. No second runtime or standalone task claim is introduced.
- A valid configured structured-output contract is committed by its canonical
  digest at dispatch, and the actual runtime observation is evaluated against
  that snapshot. The journal binds the task reference, contract digest and
  redacted verification evidence to the existing step/attempt identity. An
  OK runtime answer with missing or invalid structured output is a completed
  runtime observation but a failed acceptance gate: it cannot dispatch the
  next step or publish successful job completion. A schema pass does not verify
  external work. Historical observations without verification remain readable
  but do not confer new step acceptance.
- Unattended sequences do not yet support a durable, resumable human-review
  state. Explicit human acceptance criteria therefore reject creation and stop
  previously saved sequences before such a task runs. Preflight prevents known
  review-required later steps from causing an unnecessary partial run; the
  step-boundary recheck handles subsequent edits. Run these tasks in the
  existing Task Management review path instead. The Jobs UI communicates this
  restriction and reports known verification failures separately from unknown
  transport outcomes. Do not claim that resumable review is implemented.

Source tests cover valid/missing/mismatched output, invalid contracts, mutation
of the runtime payload, review-required steps and edits after preflight. The
existing disposable PostgreSQL claim/evidence proof additionally requires
exact task and contract identity, rejects a failed verification before onward
dispatch, and refuses inconsistent terminal projections. That real DB proof
and frontend interaction tests require fresh CI; local source/fixture results
alone do not establish a live installation or signed-in browser acceptance.
The broader local source suite ran 242 passing tests and two failing legacy
TasksPage source-string assertions (`test_automation_workflow_ui_contract.py`).
The exact same two failures reproduce on the unmodified current main tree
(7 passed, 2 failed in that file); neither TasksPage nor those assertions was
changed. The API inventory/OpenAPI baseline remains separately checked. Do not
treat the inherited failures as passes or change their assertions to unblock
this sequence candidate.

Still open: owner-scoped conversion of existing PostgreSQL inline rows,
durable resumable human-review steps, governed chat-to-job composition and
authenticated end-to-end consumer acceptance. Preserve release gates and
`PRODUCTION_HOLD=true`.
