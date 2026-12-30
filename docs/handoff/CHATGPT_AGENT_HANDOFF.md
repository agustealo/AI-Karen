# ChatGPT Agent Handoff — AI-Karen (2026-12-14)

Repo: https://github.com/agustealo/AI-Karen · base: `main@456e869de7d3` · **PRODUCTION_HOLD = true**

Rules for the agent are in `/AGENTS.md`. This file preserves historical queues and evidence. Start live reconciliation with [the resume index](../../context/06-progress-tracker.md) after reading this handoff.

## Historical PR queue (2026-12-14)

The instructions below describe the original queue. [#1549](https://github.com/agustealo/AI-Karen/pull/1549) merged on December 14. Do not replay the merge sequence.

| PR | Branch | Purpose | State at handoff |
|----|--------|---------|------------------|
| #1549 | `fix/klocal-02-main-quality-recovery` | Fixes inherited TS2454 in `useKarenPersistedDraft.ts` + first-run privacy test | 9/9 CI green, **0 reviews**. Merge FIRST once independently reviewed; unblocks every frontend PR. |
| #1555 | `ux/kux-03-composer-mobile-and-accessibility` | Mobile composer overlap, `Automatic` truncation, Activity overflow, nested `<main>`, Card Studio double 404 | Test fixes pushed (`ae8e3e103fba`); fresh CI pending. `frontend-fast` will keep failing on the inherited TS2454 until #1549 merges — rebase/merge main after #1549. |
| #1551 | `fix/klocal-03-tenant-settings-pg` | Tenant settings in PostgreSQL, fail-closed | CI mostly green; Codex review comments to triage |
| #1552 | `fix/klocal-03-d9-cold-recall` | Cold-pool warm-up + degraded recall disclosure | Codex review comments to triage |
| #1553 | `perf/klocal-03-adaptive-prompt-cache` | KV-cache-stable prompt ordering (TTFT 49.7s→3.2s locally) | Codex review comments to triage |
| #1554 | `feat/klocal-03-capability-qualification` | Fail-closed per-capability model qualification | `first-boot-acceptance`/`main-quality-gate` failed (inherited main failures — verify) |
| #1524 | `kknow/calibration-extraction-prompt-contract` | Document intelligence calibration | Mergeable; fails only inherited #1549 issues + `profile-memory-postgres` backup-restore (`relation "profile_fact" does not exist`) |
| #1550 | `ux/kux-composer-02a-compact-accessories` | **Draft, superseded by #1555** — close after #1555 merges | — |

## Suggested first tasks for the agent
1. For #1551–#1554: read each Codex review comment, apply valid fixes as new commits (no force-push), reply on the thread.
2. Diagnose #1554 `first-boot-acceptance` + `main-quality-gate` failures: confirm whether inherited from main or new.
3. #1524: root-cause `profile_fact` missing relation in the backup-restore job (migration ordering?).
4. After #1549 merges: merge `main` into #1555/#1550-successors and confirm `frontend-fast` is green.
5. Known pre-existing main test failures (do not mask): `test_proactive_continuity_authority.py:66` (phrase split across lines in `prompt_assembler.py`), `test_persona_prompt_authority.py` (3 string checks).

## Known facts / limits
- `main` is **not branch-protected** (API 404). Treat "CI green + independent review before merge" as policy; consider enabling protection.
- Vercel preview builds hit quota; ignore Vercel status, do not treat it as a code failure.
- Local-only, never to be committed: `docker-compose.yml`, `models/llm_registry.json`, `src/ai_karen_engine/config/settings.json`.
- `qwen2.5-coder:1.5b` is UNQUALIFIED for `semantic_assessment` (5/12 = 41.7%); Card Studio CRUD stays default-off.
- Live proof (Docker, PostgreSQL, Redis, Ollama, authenticated browser at the 5 viewports 320/390/768/1024/1440) remains with the local team; the cloud agent cannot do it.

## Local team will return
Browser certification of #1555 on an integrated build (`verify/klocal-03-integrated` = #1549 + #1551–#1555), screenshots and a receipt posted as PR comments.

## P0 recovery continuation — 2026-12-14 (audit at main `53205cc4`, PR #1579)

Implemented in working tree (uncommitted, local-only config untouched):
1. **Targeted NeuroRecall** (`core/memory/retrieval/neuro_recall.py`): exact
   personal predicates (one `requested_profile_query` attribute, no unsupported
   context) run only the profile-predicate source; others receipted `skipped`.
   No deadline change (still 300 ms default). Full composition unchanged otherwise.
2. **Profile SQL predicate filter** (`platform/memory/postgres/profile_retriever.py`):
   resolved attribute now filters in SQL before LIMIT (was ordering-only unless
   qualifiers). Broad summary queries stay unfiltered.
3. **Automation continuity** (`core/runtime/direct_capability_executor.py`):
   continuing an offered `action_proposal.automation.create` now stages the bound
   confirmation proposal (auto-recommended agent/timezone) instead of re-asking
   for purpose/agent ID. Persistence still requires the confirm turn.

Verified: 13 new tests pass; 178 recall/sufficiency + 217 planner/automation
regressions pass; `tests/core/memory` 754 passed / 18 failed, and the same 18
fail on unmodified baseline (pre-existing). Two collection-error files pre-existing.
Live in `ai-karen-api` (restarted, `postgres_pool_warmup_ready`): isolated-tenant
governed formation persisted+projected `favorite_color: black`; targeted recall
21.7 ms cold-in-process / 15.5 ms warm, `degraded=False`; unknown favorite food
truthfully empty at 12.7 ms; full summary 88.7 ms. Probe rows cleaned (verified
zero residue). Frontend: `tsc --noEmit` clean, 31 Personal Facts/context-rail
tests pass in `ai-karen-web`.

Root-cause note: pool warm-up already used the canonical engine and succeeded;
the 300 ms failures are consistent with full-composition contention (5 retrievers,
Hybrid = sequential STM/graph/entity work) plus sufficiency requiring Hybrid
success in degraded mode. Targeted mode removes both for exact predicates
without weakening completeness/consent/conflict checks.

Still outstanding (do not close incident): browser automation journey to
execution/delivery (live persistence probe blocked on provisioned-tenant FK —
needs a real account fixture); model-assisted extraction dispatch
(`review_model_memory_candidate_output` + prompt exist, no production caller;
blocked on a qualified `memory_extraction` model — `qwen2.5-coder:1.5b` remains
unqualified); Personal Facts durable contradiction workflow. PRODUCTION_HOLD=true.

## KPERSONAL-01H recovery selection correction (PR #1584)

Reconciled main `532d746cb8c4e91cce0fa2257da71c13b97fab0a` without discarding external branch changes.
Pending and historical scans share one scoped candidate query, applying
canonical current event consent/validity, valid scoped assertion existence,
profile payload filtering and terminal/retry exclusion before LIMIT. Replay
carries the selected event owner and rechecks scoped eligibility before
projector dispatch. Deterministic event/assertion ordering; no new store.
Live PostgreSQL selection test covers owner preservation, non-profile
starvation, revoked scope, expired event/assertion, missing/revoked assertion
and wrong-owner refusal; projector is a spy, not a live mutation proof.
**Still blocked:** concurrent revocation/expiry between dispatch and mutation,
actual governed projection/contradiction lifecycle proof, existing fixture
memory_id migrations, schema provisioning and live inference. The P1
mutation-time authorization finding is NOT closed. No actual user data or
production deployment touched. Fresh exact-head CI/review required.

## KPERSONAL-01H BEL-01..BEL-06 remediation (PR #1584, b75c14d11)

PR #1584 was found CLOSED unmerged (2026-12-15T01:44Z, no merge commit);
branch commits existed only on `fix/kpersonal-01g-targeted-recall-automation-
continuity`. Reconciled with main `3686a13c42` (PR #1586) as `a7bed7fce`,
then completed the caller migration + BEL remediation and reopened the PR.

BEL fixes (canonical owners reused; no parallel authorities):
- BEL-01: belief-mutating resolutions claim the conflict row durably under
  its lock (identity, ownership, slot-bound expected revision, claim token)
  before replay; concurrent/replayed resolutions fail closed; failed
  mutations release the claim with no receipt.
- BEL-02: promotion postcondition verified against the projected fact bound
  to the resolution event (unique current row, expected slot/value,
  superseding the claim-bound revision); null-deref eliminated.
- BEL-03: correct_to persists via NeuroVault bound to the conflict's
  category/cardinality/qualifiers; semantic scope in signal_semantics.
- BEL-04: slot lookups bind canonical slot identity (cardinality +
  qualifiers, event provenance); sibling-slot/ambiguous fail closed;
  active fact revision exposed on payloads and receipts.
- BEL-05: keep_selected_members unavailable fail-closed (no verified
  exclusion proof) — accepted-but-unavailable per owner decision.
- BEL-06: all conflict readers re-filter competing-assertion snapshots by
  current assertion eligibility + event consent via the canonical
  consent-filter predicate (`eligible_assertion_event_join`); expired,
  revoked or deleted evidence never leaks through recall, conflict-service
  or control-repository payloads.

Verification on live local PostgreSQL (migration 88 applied to dev DB):
migration 88 double-apply idempotent on scratch DB (constraints, RLS,
legacy NULL status normalized); 15/15 belief-lifecycle integration tests
including new exactly-one-winner concurrency, failed-mutation claim
release, and expired-incoming suppression; 8 new unit governance proofs;
projection/consent 19/19; governed-scope + automation 141/141; core/memory
756 passed / 16 failed / 2 collection errors — failures strictly below the
documented pre-existing baseline (18/2), all in untouched files.
`tests/platform/memory/test_redis_episode_state.py` 3 failures are
pre-existing on main (stale `_Redis` fake vs main eb0f51089f), not this
branch. CI workflow now provisions ContradictionEvent + migration 88 and
runs the lifecycle proof file-per-process. Local-only files
(docker-compose.yml, models/llm_registry.json, settings.json) uncommitted.

Still outstanding (incident stays OPEN): browser automation journey to
execution/delivery (live persistence probe blocked on provisioned-tenant
FK), model-assisted extraction dispatch (no qualified memory_extraction
model), CI green + independent review on exact head b75c14d11 before any
merge. PRODUCTION_HOLD=true.

## KPERSONAL-01H — BEL residual integration reconciliation

Verified integration checkpoint at main `f41b0935bfa772ef4303c7d14d95850470eef81c`.
This checkpoint supersedes earlier open-PR and pending-integrity-test statuses above;
those entries remain historical records rather than current acceptance claims.

- PR #1584 merged at `0b351be8685d15a9438f51a660a36a5bd05b0f52`
  (final PR head `b3ee980111e4b85b23ed7d0299cf5ed5ef8b923a`). The governed
  belief-conflict lifecycle, mutation-bound revision checks, claim recovery and
  consent serialization implementation are integrated. The earlier C1–C4 and
  BEL source-push packages are superseded; do not replay them.
- PR #1595 merged at `9bd0daee29721e42f405621e2cebb26cfc540a37`
  (final PR head `892bba941117afedd9cbfe54f03f33a5efab63db`). Its dedicated
  PostgreSQL integrity step executes `test_live_belief_resolution_integrity.py`,
  checks the minimum 14-case JUnit inventory without skipped/failing cases, and
  preserves the evidence artifact. Exact-head run [49632447321](https://github.com/agustealo/AI-Karen/actions/runs/49632447321)
  recorded 14 passed in 1.80 seconds. Post-merge Main Quality Gate
  [49652427269](https://github.com/agustealo/AI-Karen/actions/runs/49652427269)
  completed successfully. These are revision-specific results, not a current
  deployment or consumer-acceptance certificate.
- The older BEL workflow patch in [handoff comment 7762027913](https://github.com/agustealo/AI-Karen/pull/1584#issuecomment-7762027913)
  is superseded by the stronger merged workflow. Its proposed ledger appendix
  also contains historical pre-merge status. Preserve the historical evidence;
  use this reconciled checkpoint for current integration status instead.
- KPERSONAL-02 broad recall and conversational continuity remain open. Verify
  the actual running revision, authenticated history and retrieval-source health.
  Local signed-in consumer acceptance, automation execution/delivery and
  qualified model-assisted extraction remain outstanding. Do not infer readiness
  from a merged PR or passing database test alone.

PRODUCTION_HOLD=true.

## KEXPR post-merge settings ownership recovery — 2026-12-18

Verified main `06fbebad384e5b5f5a3964a59ec2602bc30151c9` is the squash merge of
#1602 (head `aaf185594a54cb2697916492a188f43fdd55f6f9`). The prior failed
head was merged by another actor; do not represent that as green acceptance.
Post-merge Main Quality [50253702706](https://github.com/agustealo/AI-Karen/actions/runs/50253702706)
failed frontend-quality (1,990 passed, one failed); backend-quality,
classifier-burn and deployment-contract succeeded. Plugin Ecosystem
50253702960 failed frontend tests; Plugin Backend succeeded. First-Boot
50253702625 succeeded. Ollama 50253702656 passed authenticated Settings
discovery/save and ordinary unforced chat on ollama-local/qwen3:4b-instruct
(14,594.2 ms HTTP), then failed required semantic_calibration/direct_support
(29,990.19 ms, ExecutionDeadlineExceeded, one model call). That is a failed
workflow, not qualifying evidence.

Repair commit `9a91b69629547a66d7ddb241e41a389276c026c9` reconciles the stale source-contract
regex in settings-ux-ownership.test.ts with the actual revision-bound
workspace save and scoped API call. It explicitly requires the observed
revision and authenticated scope, forbids mixing model/workspace preference
fields into the connection-only payload, and checks next-revision readback.
No application, provider, deadline, CI gate or production config changed.
Existing behavioral workspace-payload test retained unchanged.

Executed against pinned main's eight actual settings source files using
Node v24.24.0 and a node:assert/strict adapter for the existing Vitest source
assertions: original 16 passed/1 failed; corrected 17 passed/0 failed.
Six negative source mutations (omitted revision, omitted scope, connection
model/revision/response-mode injection and revision readback regression)
were each rejected. This is bounded source-contract execution, NOT Vitest,
React, full repo CI, signed-in browser, or live qualification. Direct Git
checkout was unavailable (certificate trust failure); use exact-head CI for
full executable acceptance. No production activation. New PR must receive
fresh gates and independent review; investigate semantic qualification
under the canonical owner without lowering the 30-second deadline or any
acceptance criteria. PRODUCTION_HOLD=true.

## KEXPR-QUAL-01 — independent model qualification expectations (source candidate)

Baseline `406a62a729408dffb8e0867a03734d20808659c5`. #1603 was independently reviewed without findings on `49f3d26c21f4a360fd99ca202d0fa16ae14c0e9a`; focused CI and Main Quality Gate 50256738026 passed, squash merge verified. #1604 reconciled without altering its original five-file change set at `6743679f1545adb0916bd9712c1afe68245ad574`; previous head's frontend CI 50259811633 had 1,995 passing tests and one inherited settings ownership assertion failure (now repaired), including eight passing Expression preference component cases. Fresh exact-head acceptance and review required.

Reuse Model Runtime's existing `model_capabilities.py` from #1554, not a new qualification registry or publisher. Previous shape validation accepted same-digest records with a different model name, obsolete suite version, diagnostic suite version or reduced 1/1 inventory. Require independent expected model ID, capability, full digest, evidence suite version and full required case count; default missing expectations deny. Direct and mapping checks share the existing method; strict expected values must come from trusted admission/evaluation authority, never from the record being validated. The count and suite comparison are necessary, not evidence of exact case inventory, endpoint/credential scope, actual loaded/executed revision, provenance, freshness or publisher authority. No dispatch authorization, fallback, policy, UI, migration, activation or durable issuance introduced. Existing general chat support unchanged.

Bounded reference census: 46 top-level Model Runtime source files and 50 selected Expression, CORTEX, model routing/management, chat runtime and model API source files read; no additional references found beyond the canonical helper in this subset. One API initializer fetch was unavailable; repository code search returned zero even for known definitions and is not sufficient to establish a complete caller inventory. Existing contract regressions updated to test hostile records against independent expectations, not against self-reported fields. Four baseline shape acceptance reproductions; 36 local Python contract cases passed using an assertion/parameter adapter (pytest unavailable); changed Python sources compiled. Real pytest, exact-head CI/review and live qualification required. The existing live semantic proof explicitly reports `executed_model_revision_proven=false`; native installed/loaded manifest observations and synthetic counts cannot establish qualification. Mandatory semantic calibration timeout at direct_support remains unresolved, no gate/deadline/model change. PRODUCTION_HOLD=true.

### KEXPR-QUAL-01 exact evaluation inventory binding

#1604 independently reviewed without findings at `6743679f1545adb0916bd9712c1afe68245ad574`; focused CI 50261323222 (159/159 frontend files) and Main Quality 50262082275 passed; squash merge verified at main `862688194a77b573d097a84aee23fa41879aaee8`. #1605 reconciled without force-push on `01627892aaf224e4d6f5bb0b2cbf97dc62424aa3` (unchanged original three-file delta). Prior #1605 focused, Cognitive, Chat System Burn, Training and Model Download workflows passed; Main Quality and First-Boot denied acceptance while draft; live Ollama still not established.

The existing CI-only `scripts/ci/premise_calibration_inventory.py` already commits suite version, ordered cases, premise and candidate text and expected labels via SHA-256. Require a record's canonical bare lowercase full inventory hash to match an independent trusted expected inventory hash in the same Model Runtime matcher. Missing, malformed or different commitment fails closed even when digest, model, suite version and count agree. No production dependency on CI, no new registry/publisher or runtime activation. This binding is necessary but cannot prove that the committed cases were executed or that the issuer, endpoint, credential scope, executed model revision or freshness are valid. Local source tests: 52 cases through existing stdlib assertion/parameter adapter (not pytest), py_compile passed; actual CI inventory hash rejects same-count premise-text, expected-label and ordering substitutions. Fresh exact-head CI and independent review required. Production hold and existing 30-second semantic gate unchanged.

## KEXPR-QUAL queue reconciliation (2026-12-18)

#1607 independently reviewed at `6f8dc42c0c57ac260466ecafde2cd5073bd41389`, focused 50268533244 (159 files, 2000 tests) and full Main Quality 50269267555 green; squash merged to `5f0caf10665b8d21ff5a02271d055a56ef5c211a` and postmerge Main Quality 50270204403 underway. No Ollama/First-Boot path trigger for this frontend-only change. Preserve the existing receipt invariants.

Retain one open qualification candidate #1605. Integrate original #1605 head `c07b5f81280c526baac2f0ec2d894f6743aa0391` and #1606 head `113238d7a4e0d2cba2843005c400dcb398bdb1bc` with both histories retained, then reconcile with live main. Preserve both source/test sets; retain #1607's architecture ledger and append #1606's diagnostic section. No inference, runtime authority, workflow trigger, timeout or qualification gate changes. Prior separate head acceptance does not certify the integration. #1605's exact-head live run 50264231234 failed raw 6/12 and effective 9/12 despite full coverage. #1606 live run 50265665205 demonstrated the new bounded deadline summary (0/12 completed, direct_support interrupted, 30001.02ms); terminal failure preserved. No repeated experimental reference trials or alternate model use authorized. Request fresh exact-head applicable CI/review on the consolidated branch. Do not merge until genuinely green. PRODUCTION_HOLD=true.
