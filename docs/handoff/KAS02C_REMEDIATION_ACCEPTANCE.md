# KAS-02C remediation receipt — agent authority and search execution

Date: 2026-12-23. Baseline: `44b982e61` (KAS-02A/B). PRODUCTION_HOLD unchanged.
KAS-02C consumer acceptance remains **NOT_RUN**.

## Workstream A — canonical agent resolution

Change: `agents/authority.py` resolves an agent through Agent Medusa first and
uses `AgentIntegrationService` only as a compatibility fallback for agent ids
that exist only in the legacy inventory. Task definitions call this resolver;
no second registry, hardcoded agent or authorization bypass was added.

| Check | Before | After |
|---|---|---|
| `POST /api/tasks/` with `primaryAgent=researcher` | 404 `Primary agent researcher not found` | 200, task created |
| `GET /api/agent-runtime/catalog` | n/a | 200 with `analyst`, `researcher`, `eligibility=runtime_decided_per_request` |
| `POST /api/automation/jobs/` with two steps and bindings | n/a | 200, job created |
| Manual job execution, step 1 | n/a | `status=ok`, `success=true`, `accepted=true`; real search result |

The catalog endpoint was already Medusa-based; the defect was Task Definition
resolving only through the legacy inventory. The fix does not grant execution
eligibility: RuntimePolicy/CORTEX still decide that per request.

## Workstream B — search execution under provider degradation

Two defects were found and corrected:

1. CORTEX's `_apply_direct_capability_route` marked a live read as direct but
   left `workflow_required` from an ML topology hint in place, so execution
   routed to the graph/model instead of the direct capability executor. The
   direct-read override now applies to saved-task live search (the task runtime
   sets `saved_task_live_search`) and to clock observations, so an explicit
   user multi-step workflow contract still routes to the graph; a single chat
   live read that is not multi-step already routes direct. The first attempt to
   implement this treated `IntelligenceAnalysisResult` as a dict and caused
   `CORTEX analysis failed, using safe defaults`; that was fixed, and the
   explicit multi-step guard test is retained.
2. Search acquisition itself is independent of model tool-calling on the direct
   path: `web_search` is dispatched by the authorized direct capability executor
   for saved task live search.

Live result after the fix:

| Check | Observed |
|---|---|
| `POST /api/chat` latest-news question | 200; direct search, not graph |
| Search execution | 5 sources, 1 citation, `answer_composition_status=retrieved_evidence` |
| Response text | `Retrieved evidence (not a synthesized answer):` with headlines/snippets/URLs |
| Model synthesis | `search_answer_synthesis_failed`; no generic refusal returned |
| Job step 1 (saved task live search) | `status=ok`, accepted, real retrieved evidence |
| Job step 2 | binding receipts persisted (`research` 1050 bytes, `citations` 513 bytes, SHA-256), then `degraded`/failed |

Step 2 provider trace: requested `hermes_proxy` / `deepseek-v4.1-flash`; the
expression gateway selected `local` (`fallback_level=1`); the provider JSON
transport was interrupted after ~103 s while awaiting response headers. An
explicit `ollama` request with the same retrieved evidence completed and
returned a synthesized briefing in ~29 s, proving the evidence is usable by a
local provider but **not** proving automatic provider fallback.

## KAS-02C acceptance decision

**NOT_RUN.** The authenticated user can now create a Task and a two-step Job
with typed bindings, discovery works, real search evidence is acquired, and
step 1 completes. The second step cannot complete because the default model
path does not produce a synthesis before the execution budget is exhausted; no
automatic fallback to the eligible local provider was observed. Claiming a
research→synthesis briefing from this run would be false.

Follow-ups required for KAS-02C:
- make provider fallback occur on connect/headers timeout or choose an eligible
  fallback within the step budget, without making Hermes mandatory;
- prove the full authenticated create → save → execute → inspect journey with a
  real synthesized briefing and citation preservation;
- then run the authenticated consumer acceptance and record PASS/FAIL per case.

## Attempt 2 — fallback budget and job acceptance (PR #1654 + this slice)

After the provider budget fix (#1654) and the job eligible-fallback policy in
this slice:

| Check | Observed |
|---|---|
| Provider fallback | a hung primary attempt is cancelled at the reserved cap; later engines run; explicit and automatic fallback both produced model output |
| Job step 1 (research) | real retrieved search evidence (`Retrieved evidence`, headlines/URLs), `status=ok`, `accepted=true` |
| Job step 2 (synthesis) | binding receipts persisted (research 1050 B, citations 513 B, SHA-256); step completed mechanically |
| Job record | `status=Success` on the run whose synthesis produced `"I apologize, but I cannot assist with that request."` |
| Degraded fallback acceptance | a DEGRADED result with `model_engine_fallback`/`provider_fallback` provenance and usable text is accepted as degraded evidence; bare degraded results still fail closed |

**KAS-02C consumer acceptance remains NOT_RUN.** A green job record is not a
qualified briefing: the only locally available synthesis models are
`qwen2.5-coder:1.5b` (refuses this content), `qwen3.5:0.8b` (timed out after
349 s through the gateway) and other sub-2 GB models. The Hermes path is still
not qualified on this host. Local generation was raised from 512 to 1024 tokens
in the untracked stack `.env` to remove truncation; that is environment
provisioning, not a shipped default.

To close KAS-02C: qualify one capable synthesis provider (Hermes restored or a
larger local model), give the synthesis task a machine-checkable deliverable
contract, and rerun create → save → execute → inspect with citation
preservation. Fixture and binding tests must not be promoted to this result.

## Attempt 3 — Hermes restored, live workflow PASS (API level)

Hermes restoration: the provider was present but disabled after API recreation.
Enabled through the canonical admin route
(`PATCH /api/settings/model/providers/hermes_proxy/chat-access`,
`provider_enabled=true, chat_enabled=true`) with an ephemeral local
super-admin; live inventory discovered through the bridge. Direct probe:
`actual_provider=hermes_proxy`, `actual_model=deepseek/deepseek-v4.1-flash`,
`fallback_level=0`, `degraded=false`.

Authenticated job run (super-admin principal, Tasks/Jobs APIs):

| Acceptance case | Result |
|---|---|
| Task creation (`researcher`) | PASS (two tasks, 200) |
| Job creation with typed bindings | PASS (200) |
| Manual execution | PASS (200, `status=Success`, ~16 s) |
| Research step | PASS — real retrieved evidence, 3 source URLs, `ok`/`accepted` |
| Evidence transfer | PASS — synthesis used the bound evidence; receipts `research` 1045 B / `citations` 513 B with SHA-256 |
| Citation preservation | PASS — both steps retain the source URLs |
| Synthesis | PASS — grounded briefing; honestly flags the NewsData landing page as vendor copy, reports the BOJ inflation figures, discloses that only snippets were bound |
| Provider provenance | PASS — both steps `preferred=hermes_proxy`, `engine=cloud`, `fallback_level=0`; no degraded fallback |
| Persisted records | PASS — `automation_jobs.last_results` holds both steps |
| Failure handling | PASS (prior slices) — bare degraded fails closed; only fallback-provenance degraded results are accepted as degraded evidence |
| Tenant isolation | PASS — a different authenticated user gets `404 Job not found` |
| Export/import of a bound job | NOT_RUN — template v1 intentionally refuses bound steps; unbound import is covered by KAS-02 tests |
| Signed-in browser consumer journey | NOT_RUN (CAL-07 scope) |

KAS-02C live integration is therefore **PASS at the authenticated API level**;
consumer-interface acceptance remains CAL-07. Evidence quality was snippet-level
(search returned one vendor landing page plus BOJ and a government Facebook
post); the synthesis disclosed that instead of inventing headlines. No fixture
run was used for this result.

## Repository evidence

- Branches: `feat/job-fallback-acceptance-kas02c` (this slice); `fix/provider-fallback-budget` (#1654, merged `47c524048`); `feat/workflow-data-binding-kas02` (#1653, merged `15e02b5fc`).
- Targeted suites: `test_job_execution.py` + `test_job_bindings.py` 36 passed;
  expression fallback suite 58 passed (#1654).
