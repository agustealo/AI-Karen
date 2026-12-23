# Local developer handoff — Jobs visual workflow canvas

## Scope and release state

Local-first only. Keep PRODUCTION_HOLD enabled. Use the existing KAREN Compose stack, local Supabase PostgreSQL, Redis and locally configured runtime providers. No Vercel, hosted databases, remote CI, external orchestration service or cloud deployment is required for this handoff.

The candidate is branch `ux/jobs-workflow-canvas`, commits `933101b` and `c390a58`, based on `54f861f`. It is not merged. The base is an older local revision. Inspect the destination checkout and reconcile these commits with the team's current local main before integrating. Preserve unrelated changes and local configuration.

## What the candidate does

| Surface | Behavior |
|---|---|
| Jobs | Search saved tasks, add/select steps, edit step instructions, reorder, duplicate, remove, zoom and fit. Inspect saved jobs read-only. |
| Conditional step | Select an earlier unconditional step's required boolean output, expected value and alternate saved task. True selects the primary task; false selects the alternate. Both are checked for ownership and unattended eligibility. |
| Scheduling | On a saved job, select the calendar action, confirm daily local time and IANA timezone, then create a durable cron entry. Saving a job alone does not schedule it. |
| Runtime | JobService retains the existing claim, heartbeat, task adapter and journal. The selected task executes via ChatRuntime; missing or unverified condition output stops execution. |
| Limits | Arbitrary tool/plugin nodes, parameter binding, general graph edges, loops, parallel branches and resumable approvals remain unimplemented. No direct tool execution path was added. |

The condition source must have a saved `structured-output.v1` verification contract with a top-level required boolean property. A textual claim of a boolean is insufficient. Step instruction overrides apply to either branch; leave blank to use each task's own defaults. The selected task's real runtime outcome is journaled. A schema pass does not independently verify external effects.

## Ownership and files

| Owner | Location |
|---|---|
| Canvas | `src/ui_launchers/Karen-AI-Theme/src/components/automation/JobWorkflowCanvas.tsx` |
| Jobs integration | `src/ui_launchers/Karen-AI-Theme/src/components/automation/JobsPage.tsx` |
| Schedule dialog | `src/ui_launchers/Karen-AI-Theme/src/components/automation/JobScheduleDialog.tsx` |
| HTTP contract | `src/ai_karen_engine/api_routes/automation/jobs.py` |
| Job orchestration | `src/ai_karen_engine/services/job_service.py` |
| Condition validation | `src/ai_karen_engine/services/automation/job_conditions.py` |
| Durable claim and evidence | `src/ai_karen_engine/persistence/repositories/automation_repository.py` |
| Cron ownership | `src/ai_karen_engine/services/automation/definitions.py` and `src/ai_karen_engine/api_routes/automation/cron.py` |
| Runtime boundary | `src/ai_karen_engine/core/runtime/task_execution.py` |

## Prepare the local checkout

Run from the candidate repository root. Check the branch and working tree first.

```bash
git status --short
git log -3 --oneline
git show --stat c390a58
docker compose version
supabase --version
```

Use the team's existing local checkout, `.env`, `.env.local`, local model configuration and local Supabase project. Keep credentials and overrides out of commits and logs. If integrating into a separate local checkout, use the local Git object database/worktree or a local bundle. Apply the two commits in order only after checking for overlapping implementations. Resolve overlaps in the canonical owners and rerun the focused checks.

For a fresh environment, follow the repository README's local setup with preloaded images and dependencies. Start the canonical local Supabase project with `supabase start` when it is not already running. Do not reset an existing database. If migrations are pending, review and apply them using the local project's established migration procedure and backup policy. The canvas changes use existing JSONB task storage and introduce no migration.

## Start or refresh only the relevant services

```bash
docker compose -f docker-compose.yml config --quiet
docker compose -f docker-compose.yml config --format json \
  | python3 scripts/dev/verify_local_db_config.py
docker compose -f docker-compose.yml up -d --wait redis
docker compose -f docker-compose.yml up -d --wait api web
bash scripts/dev/status.sh
```

Use locally available images and dependency caches. Where the machine must remain offline, use `--pull never --no-build` with Compose up after confirming the required images are present. The web entrypoint can run npm ci if its dependency fingerprint differs; prepare its local dependency volume/cache before offline startup. If the API image needs rebuilding for dependency changes, use the team's locally cached build inputs. This slice adds no package dependencies.

The Compose services bind-mount the repository and web source. Restart the API after Python changes so the running process loads the candidate; Next.js watches the mounted frontend. Recreate the web service if its mounted checkout is wrong. Do not use `down -v` or reset PostgreSQL.

```bash
docker compose -f docker-compose.yml restart api
docker compose -f docker-compose.yml ps api web redis
curl --fail --silent http://127.0.0.1:8000/health/live
curl --fail --silent http://127.0.0.1:8010/api/health
```

Open http://127.0.0.1:8010 and sign in with a provisioned local owner. Health checks establish ingress/database readiness only. Use the locally configured qualified provider for actual execution. Avoid printing tokens, full environment output or private task content.

## Focused source checks

Run only the checks below for this slice. The backend commands require the application's local Python dependencies. Use the existing API container when host dependencies are absent.

```bash
python3 tests/services/automation/test_job_conditions.py
docker compose -f docker-compose.yml exec -T api \
  python -m pytest -q tests/services/automation/test_job_execution.py tests/api/test_job_execution_routes.py

docker compose -f docker-compose.yml exec -T web \
  npx --no-install vitest run tests/job-workflow-canvas.test.tsx \
    tests/job-canvas-integration.test.tsx tests/job-schedule-dialog.test.tsx --maxWorkers=1
docker compose -f docker-compose.yml exec -T web npx --no-install tsc --noEmit
docker compose -f docker-compose.yml exec -T web \
  env ESLINT_USE_FLAT_CONFIG=false npx --no-install eslint \
    src/components/automation/JobWorkflowCanvas.tsx \
    src/components/automation/JobScheduleDialog.tsx \
    src/components/automation/JobsPage.tsx
git diff --check
```

If the API image lacks pytest, run the same two backend tests in the existing local development environment with its installed requirements. Do not install a second orchestration stack or run the full repository suite. Add focused PostgreSQL integration cases for the changed journal contract before accepting the branch.

## Signed-in acceptance

1. Create or select two unattended saved tasks with different names. Create a third task with a verification schema such as `{"version":"structured-output.v1","schema":{"type":"object","properties":{"ready":{"type":"boolean"}},"required":["ready"],"additionalProperties":false}}`. Configure the source task to produce actual structured output.
2. In Jobs, add the source first and a second task next. Select the second step, choose the source's `ready` field, choose the expected value and select the alternate task. Save and reopen the read-only canvas. Verify the persisted references and condition.
3. Run with a source producing true, then false. Inspect the actual selected task ID and journal/terminal evidence for each run. Verify the nonselected task never dispatches. A missing, string-valued or schema-invalid output must stop the job before the branch.
4. Verify a task with human-review criteria cannot be added or used as an alternate. Verify a deleted or changed source/alternate fails preflight. Check that another local account cannot read or execute the job. Repeated execution requests must retain the existing idempotency behavior.
5. Schedule the saved job for a suitable upcoming daily time and confirm the IANA timezone. Inspect the Cron Jobs page and persisted next-run time. Verify a real scheduled occurrence uses the existing scheduler, fresh account authorization and the same job journal. A saved schedule alone is not execution proof.
6. Verify duplicate warnings and uncertain creation behavior. The cron API currently has no creation idempotency key, so concurrent clients can create duplicates. Check existing schedules after a timeout before retrying.
7. Verify responsive layout, keyboard selection, reorder constraints, disabled controls, error states and account switching. Inspect interruption evidence after a controlled interruption; do not automatically rerun when external effects are unknown.

Use disposable local test jobs and accounts. Delete only the test data the team intentionally created. Record revision, commands, outcomes, correlation IDs and redacted receipts. Do not record credentials or private prompts.

## Remaining tool-node implementation

Start with an audited capability from the existing registry. Trace its real admission path from CORTEX through RuntimePolicy and the governed tool bridge. The current LangGraph tool port only admits audited local compute; arbitrary external tools cannot be invoked through that port. Define explicit typed parameters and output receipts, permission and approval requirements, resource limits and idempotency before exposing a selectable node. Recheck authority at execution, bind approvals to the exact payload, and preserve the job claim/journal. Do not call the raw tool-service execute endpoint from JobService or treat a catalog entry as proof of availability.

Add focused tests for unavailable tools, forbidden scope, changed permissions, invalid parameters, duplicate dispatch, cancellation and uncertain side effects. Extend the canvas only for capabilities with proven execution contracts. General graph execution requires separate topology, persistence and recovery design.

## Evidence from this workspace

- Focused frontend Vitest: 9 passed.
- TypeScript and focused ESLint passed.
- Pure Python condition tests: 3 passed. Python compilation passed.
- Application-level Python tests, real PostgreSQL journal checks and signed-in browser acceptance were not run here. The workspace lacks the application dependencies and running local services.
- No merge, deployment or production activation occurred.

## Local acceptance record (2026-12-22)

Stack revision `0ca613c6d` served by the local Compose stack (`AI-Karen-hermes-test` detached, API/web healthy; `/app` hashes of `job_conditions.py` and `job_service.py` matched the checkout). Signed-in local owner at `http://127.0.0.1:8010` (loopback forward to the published 8080); provider `deepseek/deepseek-v4.1-flash-1214:tee`.

| # | Case | Result | Evidence |
|---|---|---|---|
| 1 | Contract-free two-step job runs end-to-end | PASS | `job_44a07146f738`; manual execution `711ad7ff` terminal Success; journal dispatch+observed for `task_1bccb942d89f` then `task_785933b65a71`, `machine_verification=not_configured` |
| 2 | Conditional job composed and saved from the canvas | PASS | the canvas emitted `{"when":{"source_step":0,"field":"ready","equals":true},"else_task_id":"task_785933b65a71"}` and the save POST returned 200 through the same-origin proxy after the fix below; `job_1d4c9aacbb72` persisted, reopened read-only, and ran fail-closed |
| 3 | Saved condition persists and reopens read-only | PASS | `job_6683d09743c0`; preview shows "If step 1 · ready = true · alternate configured" |
| 4 | Missing/unverified source output stops before the branch | PASS | `job_6683d09743c0` Failed `JobVerificationFailed`; journal has step 0 dispatch/observed with `machine_verification=failed` (`structured_output_missing`); zero step 1 dispatch rows; terminal token `36020787`. The UI-created `job_1d4c9aacbb72` reproduced it exactly |
| 5 | True/false branch selection with real structured output | BLOCKED | the live model returned `provider_runtime` text but no `structured_content` for a JSON-only instruction, so verification failed `structured_output_missing`. Branch selection is proven source-side (true → primary only, false → alternate only) and the journal fence on real PostgreSQL |
| 6 | Human-review task cannot be an alternate | PASS | create returns 409 `job_review_required`; review-gated library cards render no Add control |
| 7 | Non-boolean source / alternate without condition / unknown alternate | PASS | 400 with `requires a declared, required boolean output field` / `has an alternate without a condition` / `requires an owned alternate task` |
| 8 | Repeated execution keeps idempotency | PASS | same key: first 200, second 409 `execution_request_consumed` with the original execution id |
| 9 | Schedule from the dialog and duplicate warning | PASS | `cron_863be76f0f00`, `6 14 * * *`, America/Los_Angeles, Job type, next run `2026-12-22T22:06:00Z`; reopening shows the existing schedule and the duplicate notice |
| 10 | Real occurrence uses the scheduler and the same journal | PASS | cron `last_run_at` 22:06:17Z, `next_run_at` advanced to 2026-12-23T22:06Z; job journal token `3c1713fc` terminal Success at 22:06:17Z |
| 11 | Cross-account read/execute denial in the browser | NOT_RUN | no second provisioned local account |
| 12 | Responsive layout, keyboard selection, account switching | NOT_RUN | not exercised in this run |

Focused suites on the current head: conditions 3 passed; `test_job_execution.py` + `test_job_execution_routes.py` 38 passed (includes the gate cases); redirect/proxy suites 66 passed; job-canvas Vitest 25 passed (4 files); `tsc`/ESLint clean; new PostgreSQL journal proof 1 passed (the same test fails on pre-change main); compileall and `git diff --check` clean.

**Same-origin proxy fix (in this branch):** `src/app/api/_lib/backend-proxy.ts` now follows same-origin 307/308 redirects for every method — those statuses preserve method and body. Method-rewriting 301/302/303 on non-GET remain rejected with `BACKEND_REDIRECT_REJECTED`, the bounded inbox wait still never follows, and callers can still opt out with `followRedirects: false`. `tests/backend-proxy-execution-redirect.test.ts` gains a collection-POST follow case and a non-GET 302 rejection case; the pinned execution-POST opt-out test is unchanged. Live re-probe on the fixed stack: same-origin `POST /api/tasks/` → 200 and canvas Save → 200.

Disposable artifacts left for inspection: tasks `JOBSACC-*`, jobs `JOBSACC-COND-TRUE`, `JOBSACC-SIMPLE`, `JOBSACC-UI2`, schedule `cron_863be76f0f00`.

**Qualification gate (added after review).** The canonical task runtime does not yet request or publish the creator schema (`TASK_STRUCTURED_OUTPUT_QUALIFIED = False` in `core/runtime/task_execution.py`), so conditional creation is refused with 409 `job_conditions_not_qualified` and the canvas hides the condition editor with a plain notice. Cases 2–4 above were exercised before this gate on the owner's local revision; with the gate in place, the conditional surface stays out of the release until the saved-task runtime requests the schema through the canonical structured transport, surfaces the validated object as `structured_content`, and live case 5 passes. The fail-closed verifier, the journal fence and the PostgreSQL proof remain unchanged.
