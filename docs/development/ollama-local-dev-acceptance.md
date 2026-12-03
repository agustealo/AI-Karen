# Ollama live inference — local development acceptance handoff

**Status:** development may proceed. Hosted Ollama Live E2E remains FAILED; local acceptance NOT_RUN. Independent review is not a development blocker. This handoff does not change a required CI gate or qualify production deployment.

## Evidence and objective

- PR #1475 exact head `7565c469aef5b93c19f19df2653a96bc82b8b176`: 24/25 workflows successful; [Ollama live run 47102449185](https://github.com/agustealo/AI-Karen/actions/runs/47102449185) failed.
- Earlier [run 47099397755](https://github.com/agustealo/AI-Karen/actions/runs/47099397755/job/144228856226) failed authenticated POST /api/chat HTTP 503, ExecutionDeadlineExceeded at gateway.py:139. Prior diagnosis recorded wire wait at response headers and a separate semantic calibration deadline. Do not conflate these failures or assume CPU speed is the root cause.
- Shared recovery PR #1476, last observed `17ae5ac5ae21d96b04dad0315cbc24bf6c40fd27`. Reconcile exact deployed checkout and accepted main before attributing a result to either PR.

## A. Isolated local DB dev-stack proof

1. Record git rev-parse HEAD, dirty status, API image revision, CPU/GPU/RAM, Ollama version and native model manifest digest. Use a dedicated disposable local database/tenant and Redis namespace; back up any retained local data. Do not run destructive fixture tests against existing developer or production data.
2. Start the existing local PostgreSQL/Supabase, Redis, API and Ollama services via the repository's established compose/development setup. Apply canonical migrations; authenticate using a dedicated local account. Verify /api/auth/me against the expected tenant. Do not disable authentication or use development bypass.
3. Match hosted fixture qwen3:4b-instruct and, when comparing identical conditions, daemon image `ollama/ollama@sha256:7e8c7ba387b11b09dcce1eff1118b1ab433564ed263434a7730c209f2ee346f4`. Capture `ollama list`, native `/api/tags` and `/api/ps` before/after; distinguish manifest inventory from inference attestation. Never expose cookies, keys, user IDs, prompt contents, or raw database records in shared evidence.
4. Use the authenticated Settings proof against the isolated running stack. Define API_URL as host-reachable API base, OLLAMA_URL as host-reachable Ollama URL (same /v1 convention as hosted workflow), BACKEND_OLLAMA_URL as the actual API-container-reachable Ollama /v1 endpoint, COOKIE_FILE as a private authenticated cookie jar. These are environment-specific values, not fixed defaults. Use chmod 600 for the jar; delete it afterwards. The proof changes Settings, so only use the disposable test account.

```bash
set -euo pipefail
git rev-parse HEAD
python -m py_compile scripts/ci/ollama_settings_live_proof.py
python scripts/ci/ollama_settings_live_proof.py \
  --api-url "$API_URL" --ollama-url "$OLLAMA_URL" \
  --backend-ollama-url "$BACKEND_OLLAMA_URL" \
  --cookie-file "$COOKIE_FILE" --model qwen3:4b-instruct --timeout 120
```

5. Run cold and warm cases without changing the application deadline, token budget, model or semantic thresholds. Record HTTP status, response source, selected and actual provider/model, request duration, provider wait phase, and sanitized deadline diagnostics. Check native model residency and available host resources. A curl timeout is not a measured server compute duration.

## B. Exact hosted-harness reproduction on the local machine

The existing `scripts/ci/production-first-boot-smoke.sh` creates and removes its own uniquely named PostgreSQL/Redis/API containers and network; it is not an adapter to a pre-existing database. Use this separately, only with disposable fixtures. Do not copy the hosted runner disk-prune step onto a developer machine. Build the exact checkout's production runtime API image and ensure Ollama is reachable from the smoke network.

```bash
set -euo pipefail
docker build --target app --build-arg PROFILE=runtime \
  --build-arg KAREN_DEPLOYED_COMMIT_SHA="$(git rev-parse HEAD)" \
  -t ai-karen-api:ollama-local-proof .
export KAREN_SMOKE_API_IMAGE=ai-karen-api:ollama-local-proof
export KAREN_SMOKE_LIVE_MODEL_BASE_URL="$OLLAMA_URL"
export KAREN_SMOKE_LIVE_MODEL_PROVIDER=ollama-local
export KAREN_SMOKE_LIVE_MODEL_NAME=qwen3:4b-instruct
export KAREN_SMOKE_LIVE_MODEL_TIMEOUT_SECONDS=120
export KAREN_SMOKE_ONLY_OLLAMA_SETTINGS=true
export KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF=true
export KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF=true
export KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF=true
bash scripts/ci/production-first-boot-smoke.sh
```

This executes the existing real-model Settings, independent strategy pair, durable lineage and verified durable strategy proofs; do not run the internal proof modules against retained databases. Separately run `scripts/ci/ollama_live_cancellation_probe.py` only against an isolated test daemon because it exercises cancellation and explicit model unload.

## C. Return contract

Report exact source/API/daemon/model revisions, local hardware, cold/warm results, native cancellation/recovery, unforced authenticated chat, raw and effective semantic verdicts (all required cases), durable lineage, exit status and sanitized failing phase. Preserve every failed observation. Local result labels: PASS, FAIL, NOT_RUN. Hosted CI and local proof remain separate evidence. Do not increase deadlines or relax thresholds to turn a failure green.

## D. Standalone save acceptance (separate from Ollama)

After the ordinary-chat proposal producer is wired, exercise signed-in HTTP and SSE against the isolated local DB: stage an explicit save-only proposal, verify canonical completed-run attestation, affirm, confirm the one owner-scoped task row and original receipt, zero cron rows added and zero agent executions. Retry same commitment, revoke session, lose lease, expire proposal, change digest, switch tenant or persona, disable target agent, and deny a read-only principal. Validate refusal without mutation or generated success. A fixture-injected proposal is component evidence only, not consumer acceptance. Use the existing live automation claim suite with KAREN_TEST_POSTGRES_MEMORY=1 only on a disposable database; follow its existing workflow configuration.

---

## E. Consolidated local sprint handoff — 2026-12-03

**Development checkpoint, not a release.** This section supersedes the older head/status references in A–D; their harness and security constraints remain applicable. Use branch `handoff/local-db-sprint-20261203`, not main, for integrated local testing. The final branch head includes this document and duplicate-test reconciliation; record the exact checkout with git rev-parse HEAD before every run. Main was `f5fe58e0aece19069cd551f5a36b233c6642d22d` at handoff. No protected/required gate was overridden and no production deployment was attempted.

### E1. Integration inventory

| Workstream | Exact incorporated parent | Earlier completed workflows |
|---|---|---|
| #1473 ARM native specialist contracts | be9cc047a81b527fc8208c7e354d3387f85d12e4 | 16/17 |
| #1474 Karen Search controls, extraction, evidence and authorization | 9e56ceb6e0655efd329e32aeca39abbacdabe7bf | 22/23 |
| #1475 Automation | 66123eaf1a38bc9a85490cda2653e13e6c5861c4 | predecessor 3c0a7ff713ee43af273c8d09c1edc05178820706: 26/27 |
| #1476 Canonical local model runtime/prompt recovery | 7ed76065b277b6e3e72f23fc4b1feb7bbe549bb0 | 19/20 |
| #1478 Typed formal reasoning | ba04ff03435b5e612edbf3dee1a51ed79b6a7365 | 14/17; Main Quality and First-Boot cancelled |

The five prior revisions all failed Ollama Settings Live E2E. No inherited test run qualifies the combined branch. Actual merge commits: ARM 6f50379b2c3983a6e882c6e5fef413aacb75a9ce; runtime recovery 92475d15fab6f2d918317319d9e88f09c31a66f7; search 8fa8835fafecc2fb37781a089eaddc8a688aeaa0; formal reasoning f7056ca5e090ccd43eeb11b792103e94249f477f. All five exact parents were independently checked as ancestors of the integration head. Merge resolution used matching blob identities and exact-context hunks. Explicit exceptions preserved both opt-in diagnostic flags, standalone proof, latest compact premise assessment and separate formalization builder. Do not replace shared runtime/policy files with another PR's entire copy. The integration branch is not a native git merge execution result from this container: the GitHub Git objects were constructed and verified via the connector. Local checkout, syntax and integrated execution are still required.

New #1475 candidate's Automation Authority run [47210806047](https://github.com/agustealo/AI-Karen/actions/runs/47210806047/job/144627369747) failed one of 43 task/job lifecycle tests: older unit fixture entered actual replay-recovery transaction and tried unavailable localhost PostgreSQL. Integration commit 734f08e15de96a51003bbfd8a1bef67b42c2cac3 repairs the unit fixture with scoped transaction/evidence assertions for both missing and matching terminal receipt; verifies no redispatch. No production weakening. This revision has NOT_RUN acceptance; preserve the original failed log. This handoff commit also removes two equivalent shadowed reasoning test definitions, retaining stricter 1820/1680 character ceilings and all assertions. Full integrated gates NOT_RUN. GitHub DNS is unavailable to the remote execution container.

### E2. Checkout and protect your database

Use a clean existing clone; commit or stash your own changes deliberately before switching. Do not reset or force-push.

```bash
git fetch origin
git switch --track origin/handoff/local-db-sprint-20261203
git rev-parse HEAD
git status --short
git diff --check origin/main...HEAD
```

If you already created a local tracking branch, switch to it and use git merge --ff-only origin/handoff/local-db-sprint-20261203. If you need to preserve another checkout, use git worktree add with a distinct local branch, but avoid starting duplicate Compose projects with the same container names or Supabase project/ports.

1. Preserve existing .env and .env.local (copy example files only when missing). Back up retained local PostgreSQL data, review migrations and verify the backup before applying changes. Keep all credentials private. Supabase CLI project and `supabase/migrations/` own schema; use the local migration list/up workflow after checking installed CLI help and database identity. Never run supabase db reset against retained data. Migration 80 (standalone commitment receipts), 81 (task execution requests), 82 (job claims), 83 (shared requests), 84 (job abandonment) are new relative to pinned main; review them in order. Do not run legacy root SQL scripts as an alternate schema owner.
2. Local Supabase database is port 54342. Host-side Python uses reachable loopback; Compose API uses host.docker.internal:54342. DATABASE_URL, POSTGRES_URL, AUTH_DATABASE_URL and DB_* must identify the same database. Redis is Compose-owned, SearXNG external web search only. Do not add a competing PostgreSQL service, auth owner, vector index or migration runner.
3. Ensure .env points Ollama at an API-reachable /v1 base (normally http://host.docker.internal:11434/v1 for host-installed Ollama). Confirm the actual host listening/binding and firewall; do not expose the unauthenticated daemon publicly. Use strict local-only policy for local-only acceptance, never add a cloud fallback to conceal failure.
4. Start Supabase, validate config and build the exact checkout's API/Web before using the established startup script.

```bash
supabase start
supabase migration list --local
# After verified backup and local migration review only:
# supabase migration up --local
docker compose config --quiet
docker compose config --format json | python3 scripts/dev/verify_local_db_config.py
docker compose build api web
bash scripts/dev/start_docker_services.sh
bash scripts/dev/status.sh
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/api/auth/health
curl --fail http://127.0.0.1:8000/api/auth/first-run
```

Web http://127.0.0.1:8010; API http://127.0.0.1:8000. Bootstrap first owner only when required. Use a dedicated non-admin sanitized account for mutation/consumer acceptance, and a second account for isolation. Keep existing data and personal account out of tests.

### E3. First executable gate: source and isolated database

Use Python 3.11 (CI version), a dedicated venv, and exact workflow requirements. Keep raw output private. Re-read actual workflows at HEAD; the commands below mirror inspected test owners, not a new test system.

```bash
python -m venv .venv-handoff
source .venv-handoff/bin/activate
python -m pip install -r requirements/ci/quality.txt
export PYTHONPATH=src
bash -n scripts/ci/production-first-boot-smoke.sh
bash -n scripts/ci/ollama_native_scheduling_comparison.sh
python -m compileall -q src/ai_karen_engine/api_routes/automation src/ai_karen_engine/services/automation src/ai_karen_engine/services/job_service.py src/ai_karen_engine/persistence/repositories
python -m unittest discover -s tests/ci -p test_ollama_revision_workflow.py
python -m pytest -q tests/architecture/test_automation_authority.py
python -m pytest -q tests/services/automation/test_execution.py tests/services/automation/test_job_execution.py tests/core/runtime/test_task_execution.py
python -m pytest -q tests/services/automation/test_task_claim_ownership.py tests/services/automation/test_task_verification.py tests/services/automation/test_task_output_verification.py tests/services/automation/test_task_review_history.py tests/services/automation/test_task_tool_receipts.py tests/agent_medusa/test_governed_tool_receipts.py tests/services/test_governed_tool_cache_contract.py tests/api/test_task_definition_routes.py tests/api/test_job_execution_routes.py
python -m pytest -q tests/services/automation/test_queue_lease.py tests/services/automation/test_cron_lease.py
python -m pytest -q tests/services/automation/test_automation_repository_mapping.py tests/core/runtime/test_planner_direct_capability_route.py tests/services/automation/test_legacy_job_migration.py
python -m pytest -q tests/core/reasoning/belief/test_belief.py tests/core/runtime/test_reasoning_provider_synthesis.py tests/core/runtime/test_persona_execution_snapshot.py tests/core/runtime/test_verification_strategy_pair_live_proof.py
python -m pytest -q tests/agent_medusa/test_native_specialist_truth.py tests/agent_medusa/test_governed_tool_receipts.py
```

Reproduce the disposable `profile-memory-postgres` job in `.github/workflows/live-postgres-memory-proof.yml` with its own empty isolated pgvector DB, Redis, ledger setup and profile RLS fixture, Python `requirements/ci/chat.txt`. The helper `scripts/ci/start-postgres-container.sh` removes a generated CI-named container and uses fixed loopback port 5432; do not run it blindly on a workstation, or point tests at your retained Supabase DB. Set DATABASE_URL and REDIS_URL in a separate private test shell to the disposable fixture, then:

```bash
KAREN_TEST_POSTGRES_MEMORY=1 PYTHONPATH=src python -m pytest -q -rs tests/integration/test_live_automation_task_claims.py
```

Require actual executed tests, no skips. The fixture creates/drops tables and roles. A fully migrated retained app DB is not a substitute. Run live migration/least-privilege verification separately on an isolated fully migrated database. Re-run Main Quality, Chat System Burn, Context Authority, Plugin CI, Medusa, production first-boot and live PostgreSQL gates from the actual workflows. For the web workspace run dependency installation from its checked-in lockfile and npm run typecheck, npm run lint, npm run build; verify real browser interactions using e2e/README.md.

### E4. Ollama blocker: reproduce before changing behavior

Latest recovery #1476 [job 144598530685](https://github.com/agustealo/AI-Karen/actions/runs/47202738569/job/144598530685) passed real Ollama cancellation/survivor/cold reload, image build and revision capture; authenticated Settings-to-ordinary-chat failed HTTP 503, ExecutionDeadlineExceeded at gateway.py:139. Native diagnostic (qwen3:4b-instruct, manifest 0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0):
- Cold short: 8108.724 ms wall, load 4307.773 ms, 34 output tokens, 12.959 tok/s.
- Resident short: 2490.193 ms wall, load 0.741 ms, 31 output tokens, 12.957 tok/s.
- Representative resident: 4065 characters, 2 messages, 512 output ceiling, 30031.365 ms wall; zero content/thinking/stream events; deadline_exceeded.
- Structured resident not run in that trial. Native manifest consistency is not executed-weight attestation. Daemon queue time is not measured. Earlier recovery reached raw 10/12, effective 11/12 semantic calibration and failed strict qualification; transport success does not resolve semantic failure.

Keep the original fixture, 30-second application deadline, 512 output ceiling and semantic gates. The 120-second outer probe timeout is not the application deadline. Record CPU/GPU/RAM, driver, actual model residency, Ollama version/digest, native manifest, runtime source/image SHA. Compare representative workload cold/resident, native and canonical governed transport separately. Measure first event, prompt/load/eval timing, output token count, queue evidence if available and end-to-end latency. Do not attribute unexplained wire wait to compute, or simply raise limits to pass. Do not warm the original cold acceptance trial with extra probes. Use sections A/B for authenticated Settings and disposable image smoke. Verify the local endpoint from API network, actual selected and actual executing provider, no forced override, fallback or canned response.

For disposable daemon diagnostics, use the workflow's pinned image and model; avoid collision with your installed daemon. Cancellation explicitly unloads models. The separate native scheduling comparison harness uses fixed loopback 11434, creates/removes its own containers/volume, and requires free port plus explicit opt-in. Inspect it before running; do not stop another user's daemon. On a disposable host with the port available:
```bash
KAREN_CI_OLLAMA_SCHEDULING_PROOF=enabled PYTHONPATH=src bash scripts/ci/ollama_native_scheduling_comparison.sh combined
```
Run the mandatory smoke in section B first with unchanged flags. Optional formalization diagnostic: set KAREN_SMOKE_FORMALIZATION_COMPARISON=true only in the disposable Ollama Settings + dual strategy harness. It cannot replace baseline acceptance or run on unknown execution failure. Preserve raw and effective outcomes and held-out evaluation separately.

### E5. Sprint backlog and stop conditions

P0: fix observed CI/unit failures and exact-head integrated imports, compile/typecheck and migrated first boot. Reproduce Ollama ordinary chat on your actual local hardware, trace canonical model/prompt execution, isolate latency vs semantic defects. Re-run full fixed suite, governed strategy pair, durable lineage and stream/nonstream parity; require original acceptance exit status. Do not change defaults or gate budgets without evidence and explicit decision.

P1: KCON-490D.3D4C/D.3D4D. Finish immutable task-attempt evidence, queue payload provenance, bounded failure/reconciliation and atomic evidence-aware ack. Current recovery recognizes only latest task attempt; job terminal journal persists. Consumed/active/abandoned/deleted/superseded attempts cannot be treated as success. Explicitly handle blocked schedules, queue dead letters, revocation, retry/backoff and stale workers; no automatic external side-effect replay. Revalidate auth/source within canonical transaction, no parallel store/scheduler. Test wrong identity/owner/tenant, source expiry, crash after enqueue/commit/ack, valid redelivery and unknown effect. Production least-privilege RLS and external idempotency remain open.
P2: D.4 natural-language confirmation: trace existing standalone save-only proposal/admission producer and transport; prove explicit intent, exact confirmation binding, single owner-scoped row and receipt, no cron or agent execution, replay/refusal/reload. Use existing `RUN_STANDALONE_TASK_LOCAL` branch of `scripts/ci/kui-local-acceptance.sh` and its exact environment guards. The fixture proof is not natural-language consumer acceptance. The runner requires clean exact SHA, local loopback, dedicated authorized non-admin principal, mutation approval and private credentials; inspect source and e2e/README.md before execution.
P3: D.5 verified progress/cancellation and D.6 live specialist acceptance. Use canonical ChatRuntime/Medusa execution ledger; distinguish queued/running/review-required/failed/cancelled/terminal/verified. Prove cancellation, reload, recovery, source citations, no fake progress. Exercise actual Analyst/Researcher with local model and governed tools; genuine empty evidence and tool denial remain distinguishable.
P4: KIS signed-in search/filter/extraction and proof, KIQ formalization plus original-generation comparison, Telegram/Channels, consumer history/memory continuity and policy isolation; use each existing owner and tests. Never confuse source coverage with live acceptance.

### E6. Operator return record

Return exact SHA and dirty status; image SHA; daemon version/digest and manifest; hardware and cold/warm observations; migration ledger and DB identity (no DSN/password); test command, count, skipped, exit status, sanitized failure and evidence location; separate PASS/FAIL/NOT_RUN for component, live DB, ordinary chat, semantic calibration, durable strategy, signed-in browser, and deployment. Preserve original negative evidence. No production release until exact integrated gates and appropriate review pass; reconcile accepted main once, not five overlapping squash merges. Branch ancestry alone does not prove behavioral correctness.

### E7. D.3D4D.1 — owner-toggle fencing and durable uncertainty (2026-12-03)

Source candidate after integrated head d167e9e99771728816e52a722ee1aa17c39b37ba. #1475 parent 66123eaf1a38bc9a85490cda2653e13e6c5861c4 finished 25/27; Automation Authority and Ollama Live E2E failed. The previously committed fixture correction and combined branch remain NOT_RUN. Audit found toggle_cron preserves claims while changing enabled/due state; renew and complete previously lacked enabled guard. Atomically clear existing lease on owner-scoped toggle, fence renewal/completion by enabled, persist fixed scheduled_dispatch_unconfirmed diagnostic under exact due instant and active lease without changing last_run_at, recurrence or lease expiration. Cancellation does not record or acknowledge. Worker warning no longer emits arbitrary exception text in this dispatch path. Extend existing unit and disposable PostgreSQL regressions for failure, missing receipt, stale failure write, owner mismatch, disable/re-enable and stale completion. No new schema or runtime. Retry remains lease-spaced (existing 900s lease); no bounded total retry count, explicit blocked state or durable immutable task-attempt evidence yet. Toggling only fences scheduler ownership, not cancellation of already-admitted target work. Existing re-enable semantics calculate the next occurrence; no claim of recovery of intentionally skipped work. API/UI projection of actionable failures, production least-privilege and full queue provenance remain open. Tests NOT_RUN until executed on local or exact-head CI. Production HOLD.
