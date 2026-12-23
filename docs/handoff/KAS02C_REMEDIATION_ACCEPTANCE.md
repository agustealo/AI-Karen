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

## Repository evidence

- Branch `feat/workflow-data-binding-kas02`, commits `27d2910da` and `533608409`.
- Targeted suites: agent authority + direct live-read routing. Job/binding
  suites were run on the same branch before the final routing correction
  (68 passed); the routing correction is covered by
  `tests/core/cortex/test_direct_live_read_routing.py`.
