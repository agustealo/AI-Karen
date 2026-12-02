# ARM-17 Local Acceptance — Executed Evidence Record

Disposition: **SOURCE_CANDIDATE / TEST_PREPARED / LOCAL_PROOF_PENDING. Production release HOLD.**

This file records what was actually executed on this machine on 2026-12-02, per the ARM-17
handoff instruction: exact commit, commands, environment, real results, failures, and
missing files. Fixture-level test results below are **not** proof of the P0 application
gates; a check is not passed merely because code is present or a fixture is written.

---

## 1. Integrated commit and environment

| Item | Value |
|---|---|
| Integrated HEAD | `0f10293ba1922cf1a8133799ce8b4cd24fc3e38e` |
| HEAD tree | `c93a3a908748f13a315adbdad8d44885b43b1584` |
| Branch | `dev/local-kint-cap07-h3-persona` |
| Pinned baseline `957fc1f0ca…` | **is an ancestor of HEAD** (verified via `git merge-base --is-ancestor`) |
| Commits since baseline | 63 (includes reconciliation merges with origin/main) |
| Worktree state | Clean except untracked `Documentation/` (this record) and `test_searxng_search.py` |
| Python | 3.13.5 (`/usr/bin/python3`), user-level site-packages, no venv |
| pytest | 9.2.0 |
| Node | v24.21.0, `node_modules` present in Karen-AI-Theme |
| langgraph | **1.1.8 installed** (requirements.txt pins `langgraph==1.1.9` — mismatch) |
| langgraph-checkpoint | 4.0.2 |
| langchain-core | **1.3.0 installed, unpinned in requirements.txt** |

ARM bundle artifacts `prepare_source.py`, `SHA256SUMS`, and the 46-file staged overlay are
**not present** in this checkout; full-bundle staging was therefore not executed here and
remains NOT_RUN.

## 2. Executed commands and exact results

### 2.1 Backend compile — PASS
```
python3 -m compileall -q src        → exit 0
```

### 2.2 Backend lint — FAIL
```
ruff check src tests scripts        → exit 1, 2518 errors
```
Top violations: 1704 F401 unused-import, 328 E402, 189 F841, **98 F821 undefined-name**,
85 F541, 49 E701. The repo's own `scripts/ci/kui-local-acceptance.sh` runs this same
check and would fail.

### 2.3 Four targeted Medusa ownership tests — PASS
```
python3 -m pytest -q tests/agent_medusa/test_native_specialist_truth.py \
  tests/agent_medusa/test_catalog_verified_scope.py \
  tests/agent_medusa/test_deepagents_factory_ownership.py \
  tests/agent_medusa/test_deepagents_response_ownership.py
→ 41 passed in 0.77s
```

### 2.4 Full `tests/agent_medusa` — FAIL (collection error)
```
python3 -m pytest -q tests/agent_medusa
→ exit 2, interrupted: 1 collection error
```
`tests/agent_medusa/test_deepagents_checkpoint_saver.py` cannot import
`writes_sort_key` from `langgraph.checkpoint.base` (installed langgraph-checkpoint 4.0.2
removed it).

### 2.5 Full suite minus un-collectable file — 11 FAIL / 584 PASS / 1 SKIP
```
python3 -m pytest -q tests/agent_medusa \
  --ignore=tests/agent_medusa/test_deepagents_checkpoint_saver.py
→ 11 failed, 584 passed, 1 skipped in 23.70s
```
All 11 failures are in `tests/agent_medusa/test_deepagents_research_harness.py` and share
one root cause: `src/ai_karen_engine/agent_medusa/execution/deepagents_checkpoints.py:16`
imports `RunnableConfig` from `langchain_core.runnables`, which **no longer exists in
installed langchain-core 1.3.0** (1.x API removal). Affected tests include:
- `test_real_harness_creation_uses_canonical_scope_and_ephemeral_workspace`
- `test_deepagents_tool_invokes_only_canonical_audited_bridge`
- `test_model_sdk_callback_cannot_precharge_or_double_count_nested_calls`
- `test_no_unacknowledged_tool_result_is_recorded_as_success`
- `test_real_sdk_planning_and_task_callbacks_are_safe_and_observed`
- `test_deepagents_callbacks_do_not_claim_a_subagent_that_never_started`
- `test_handled_langchain_tool_error_is_not_a_successful_subagent`
- `test_opt_in_checkpoint_saver_uses_exact_governed_medusa_execution_scope`
- `test_checkpoint_enabled_but_no_durable_readback_fails_honestly`
- `test_deepagents_consumes_authorized_prompt_runtime_messages_not_raw_only`
- `test_deepagents_cold_start_still_executes_without_memory`

**Environment reconciliation required**: pin `langchain-core` to a 0.3.x-era version (or
port `deepagents_checkpoints.py` to the 1.x API) and install the pinned
`langgraph==1.1.9`. Do not weaken guards to make 1.3.0 pass.

### 2.6 Core runtime + ML targeted command — FAIL as documented (missing file)
```
python3 -m pytest -q tests/core/runtime/test_deepagents_learning_context.py \
  tests/core/runtime/test_medusa_authority_closure.py \
  tests/core/runtime/test_medusa_planner_correctness.py \
  tests/core/intelligence/ml/test_model_outcome_signals.py \
  tests/core/intelligence/ml/test_mission_learning_integrity.py
→ exit 4: file or directory not found: test_mission_learning_integrity.py
```
`tests/core/intelligence/ml/test_mission_learning_integrity.py` **does not exist** in this
checkout. The four existing files alone:
```
→ 57 passed in 2.71s
```
This is a handoff-acknowledged gap (mission learning integrity fixture required before the
associated P0 gate can be evaluated), not merely an unrun test.

### 2.7 Architecture approval authority — FAIL (4 / 43)
```
python3 -m pytest -q tests/architecture/test_runtime_approval_authority.py \
  tests/services/test_approval_service.py
→ 4 failed, 39 passed in 0.80s
```
Services suite alone: `35 passed` (PASS).
Failing architecture tests (exact-source-marker assertions against
`src/ai_karen_engine/core/runtime/chat_runtime.py`):
- `test_runtime_enforces_human_gate_before_execution_paths` — expects the literal
  `approval_gate = await self._resolve_human_approval_gate(request, decision)`; the
  integrated chat_runtime calls the same gate at line 912 in an inline `else` expression
  instead. The approval-gate call exists; the fixture's exact-marker contract diverged.
- `test_resume_ingress_rebuilds_server_side_and_reenters_chat_runtime`
- `test_actionable_approval_recovery_is_conversation_scoped_and_resumable`
- `test_terminal_approval_states_minimize_stored_request_payload`

Per the handoff: reconcile legitimate fixtures to the actual integrated contract; do not
reword production code solely to satisfy stale markers, and do not weaken the guard.

### 2.8 UI automation vitest — SILENT SKIP TRAP + 14 PASS
```
cd src/ui_launchers/Karen-AI-Theme
./node_modules/.bin/vitest run src/components/automation/missionRunEvidence.test.ts \
  src/components/automation/AgentsPage.controlPlane.test.ts
→ exit 0, but only 1 test file executed (14 passed)
```
`src/components/automation/missionRunEvidence.test.ts` **does not exist** and vitest
exited 0 while silently ignoring it. This matches the handoff's warning that success can
mask skipped tests. `AgentsPage.controlPlane.test.ts`: 14 passed.

### 2.9 UI typecheck — PASS
```
npm run typecheck (tsc --noEmit)    → exit 0
```

### 2.10 UI lint — FAIL
```
npm run lint                        → exit 1, 4 errors, 65 warnings
```
Errors: 1 `@typescript-eslint/triple-slash-reference` (./.next/types/routes.d.ts) and
3 `react/no-unescaped-entities`.

## 3. Corrected gate matrix (this machine, 2026-12-02)

| P0 Gate | Status after this run | Evidence |
|---|---|---|
| Source integration / local engineering | **PARTIAL / FAIL** | Baseline is integrated ancestor; compile PASS; backend lint FAIL (2518); UI lint FAIL (4 errors); UI typecheck PASS. Full ARM bundle staging NOT_RUN (bundle artifacts absent). |
| Registry/catalog / Medusa | NOT_RUN | No signed listing, prompt-ID, or ABA-rejection proof executed. Fixture pass in 2.3 is not this gate. |
| Planning / planner and validator | NOT_RUN | 2.3/2.6 fixtures pass; capability-closure/budget/wave evidence not executed. |
| Handoff / coordinator | NOT_RUN | Not executed. |
| RuntimePolicy/meter | NOT_RUN | Not executed. |
| Actual native and SDK inference | **BLOCKED** | 11 harness failures + collection error from langchain-core 1.3.0 API break; environment reconciliation required first. |
| Durable lifecycle / RunManager | NOT_RUN | No real PostgreSQL/Redis arbitration evidence executed. |
| Tools / ActionExecutionGate | NOT_RUN | Not executed. |
| Recall / ChatRuntime-NeuroRecall | NOT_RUN | Not executed. |
| Learning / OutcomeStore and ModelManager | **BLOCKED** | Required fixture `test_mission_learning_integrity.py` missing from checkout. |
| Mission Control / frontend | NOT_RUN | Required fixture `missionRunEvidence.test.ts` missing; vitest silently skipped it. Tenant-switch/stale-A-B-A signed journeys not executed. |
| First boot and release | NOT_RUN | Not executed; release remains HOLD. |

## 4. Required follow-ups (in order)

1. **Reconcile the Python environment to the repo's declared dependencies** (pin
   `langchain-core`, install `langgraph==1.1.9` per requirements.txt) or port
   `deepagents_checkpoints.py` to the 1.x API — decision owned by local engineering.
   Re-run 2.4/2.5 afterwards.
2. **Create the two missing required fixtures**: `tests/core/intelligence/ml/test_mission_learning_integrity.py` and `src/ui_launchers/Karen-AI-Theme/src/components/automation/missionRunEvidence.test.ts`, then re-run 2.6 and 2.8 (fix the vitest invocation so a missing file fails, e.g. `--passWithNoTests` must NOT be used and globs must match).
3. **Reconcile the four architecture approval fixtures** to the integrated chat_runtime contract (inline-else gate call at line 912; `_run_simple(request, decision, plan, meter)`), adding negative cases; do not weaken the human-gate guard.
4. Clear backend ruff (2518; prioritize the 98 F821 undefined-names as correctness-relevant) and the 4 UI lint errors.
5. Execute the ARM bundle staging (`prepare_source.py`, `SHA256SUMS`) when the bundle is available; all bundle-level evidence remains NOT_RUN.
6. Only then execute the P0 application gates requiring real stores, real providers, signed journeys, and first boot.

Production release remains **HOLD**. No KCON acceptance boxes are checked by this record.
