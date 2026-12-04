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

## E. KPLUG-CONV-01D — hosted native envelope-cost diagnostic

Observed against PR #1482 head `8793bbe0d7ea63f753bead9dc0a73e84444197f8`, base `ed02bc348f967cabfe9e8955572150696a61b9dd`. The executed pull-request merge checkout was `eaf4304e1d8826b69a2f2faf577b53471c1c19da`, not the head itself.

- [Combined-head live failure and native diagnostic](https://github.com/agustealo/AI-Karen/actions/runs/47266735982/job/144819079518): authenticated ordinary chat passed in 27.878 s; first semantic case `direct_support` reached its 30.0135 s deadline after one model call. Native representative resident inference took 23.705 s (20.397 s prompt evaluation, 3.298 s generation); short resident inference took 2.204 s. Native structured inference hit 30.002 s after 153 content events / 231 UTF-8 bytes, with no observed thinking events and no proven schema conformance.
- [Earlier completed semantic calibration](https://github.com/agustealo/AI-Karen/actions/runs/47262868289/job/144806360460): raw provider 6/12, effective 9/12, strict accuracy failure. A latency improvement alone cannot qualify this model.
- The native manifest was consistent before and after the failed smoke; inventory consistency is not exact per-call weight attestation. Native measurements are isolated synthetic workloads, not proof of per-request queue delay, production hardware latency, or semantic accuracy.
- Main Quality, First-Boot, Plugin Ecosystem, DEV_FAST, Chat Burn, Context Authority, Automation Authority, Reasoning Smoke, live PostgreSQL Profile Memory and Medusa Core passed on the prior head's latest qualifying runs. These do not transfer automatically to a new head.

Use the existing same-repository PR synchronization opt-in `ci:native-scheduling-comparison` in `.github/workflows/ollama-settings-live-e2e.yml` to request the `envelope-cost` experiment when manual workflow dispatch is unavailable. It runs separately from mandatory acceptance and preserves the original failed exit. The existing `scripts/ci/ollama_native_scheduling_comparison.sh` uses fresh daemons, identical image/manifest, two configured parallel slots and schema/compact/compact/schema order. Preserve all four observations, including timeouts and not-run arms. The compact projection is synthetic, omits binding digests, and is not an admissible assessment or a production contract.

Compare prompt/first-content and terminal latency, generated bytes/tokens and schema completion when observable, without imputing missing terminal metrics. This comparison changes both prompt and schema; it cannot independently attribute grammar overhead, digest generation or prompt processing. If a difference is observed, isolate those factors before selecting a production design. Do not promote the compact projection, change model selection or increase deadlines from this diagnostic alone. Raw and effective calibration must both satisfy all twelve existing cases with the existing single-call budget, followed by the full strategy and durable proof.

**Status at recording:** native envelope-cost comparison NOT_RUN; mandatory Ollama acceptance FAIL; local acceptance NOT_RUN; production HOLD. This documentation-only synchronization requests evidence, not an inference fix or merge approval.

## F. KIQ-HYBRID-01A — false-support recovery candidate

Prior head `d211388e17ded6d4c654034df8048ea4e40e26ac`: [mandatory Ollama execution](https://github.com/agustealo/AI-Karen/actions/runs/47268820661/job/144826082527) passed authenticated chat (27.247 s), then failed the first calibration case at 30.022 s. Ten of eleven workflow families passed. [Independent envelope-cost comparison](https://github.com/agustealo/AI-Karen/actions/runs/47268820661/job/144826082811) completed: canonical arms timed out at 30.002 s each; compact arms completed in 15.225 and 15.183 s, both with a wrong semantic label. Compact is not admissible. Earlier complete calibration had six false-support provider verdicts and three remaining effective errors after categorical reconciliation.

Narrow candidate: reorder the canonical premise-assessment prompt to reject inconsistent premises, test contradiction before positive entailment, explicitly distinguish compatibility from proof, and retain all existing quantity, implication, untrusted-data and digest-copy obligations. No schema, payload, model, authorization, budget, calibration inventory, parser, transport receipt or fallback changes. Static system instruction size for one premise decreases from 1816 to 1734 characters; multi-premise instructions from 1673 to 1591. These are character counts, not a speed or accuracy result. Existing footprint ceilings and tests remain unchanged; regression assertions enforce the decision order. Reuse current native comparison and opt-in governed formalization diagnostic; formalization may run only after its existing safe baseline predicates. Do not run it after a deadline or unknown completion. No new production formalization route or symbolic authority is granted.

Status: source candidate, local repository tests NOT_RUN (checkout DNS unavailable), live qualification required. Do not promote based on prompt shape or compact diagnostic alone. Mandatory raw and effective calibration 12/12, strategy and durable proof remain required. Production HOLD.

## G. KIQ-HYBRID-01D — staged compact observation contract

The [revised envelope comparison](https://github.com/agustealo/AI-Karen/actions/runs/47270853945/job/144832804777) observed both canonical arms complete (20.509/20.671 s, 179 generated tokens) and both compact arms complete (8.344/8.695 s, 13 tokens), with all four matching the expected synthetic label. Runner throughput differed across revisions; these are single-fixture native measurements, not full semantic qualification.

Stage a distinct single-premise compact v2 input, prompt and schema, and an observation validator that requires the exact original consumed structured completion, context, plan, meter, task purpose, messages/schema and remaining duration. No v1 proposal reconstruction, no synthetic provider receipt, no new caller or automatic delivery selection. Runtime-derived source identities are explicitly marked. This candidate additionally removes hashes from the input payload; its performance is NOT established by the prior native projection. Extend the canonical controlled-HTTP suite for shape, cross-contract, substitution, scope, mutation, replay, unconsumed/fabricated and expired cases. The existing v1 prompt wire must remain byte-identical and v1 acceptance unchanged. Do not interpret a valid observation as semantic correctness or authorization.

Status: staged separately while prior head is qualifying; source candidate only, repository tests NOT_RUN locally due GitHub DNS resolution failure. Before promotion, require executable regression qualification, independent runtime admission integration audit and real comparative semantic/latency results. Production HOLD.

## H. KIQ-HYBRID-01E — governed compact execution candidate

Previous head `96629c2c052dfd382fbbe710d6e43b3fc710a862` completed 10/11 workflows; mandatory Ollama [job 144832804348](https://github.com/agustealo/AI-Karen/actions/runs/47270853945/job/144832804348) returned HTTP 503 on authenticated ordinary chat before calibration. Native representative inference took 29.815 s, structured inference timed out. This is not a semantic assessment result. Native throughput varied substantially between runners; do not attribute the prior speedup to prompt alone.

Reuse the existing capture and assessment executor for explicit compact observations only. Both experimental purposes share the original single-use capture; no second meter, no automatic caller, no new HTTP route, no delivery projection. Exact candidate/source identity, original issuer, policy plan, consumed transport, one charged assessment call and post-await revalidation are required. Extend the existing governed formalization test matrix with compact execution cases while retaining both original arms. Local tests NOT_RUN; fresh PR qualification required. Canonical v1 production path, mandatory baseline and thresholds unchanged. Compact live evaluation is not yet wired. Ordinary prompt processing remains an independent blocker; production HOLD.

## I. KIQ-HYBRID-01F — fixed prompt footprint and ledger repair

Head `7b01ccb97ff30b4ecc09b7aa97d8d2bb6957d9d7`: 13/15 workflow families passed. Main Quality failed before backend tests at required CopilotKit convergence ledger check; update canonical ledger KCON-211/KCON-213 without modifying gate. Mandatory Ollama [job 145050985651](https://github.com/agustealo/AI-Karen/actions/runs/47335878770/job/145050985651) authenticated ordinary chat HTTP 503; no semantic calibration or formalization comparison. Native representative 30.031 s deadline, no content. Independent [ABBA job 145050986042](https://github.com/agustealo/AI-Karen/actions/runs/47335878770/job/145050986042) canonical arms timed out, compact arms 26.873/26.857 s and both correct for synthetic fixture. Short workload generation throughput varied across runners; do not infer production latency or semantic quality.

Reduce existing universal fixed conversation instruction from 3998 to 3533 characters without conditional omission; all existing phrase assertions statically retained, footprint ceiling tightened to 3550. Keep actual policy, persona, memory, workflow/tool envelopes, source tag, hashing and token accounting untouched. Do not introduce keyword-driven relevance gating before a trusted selection contract is established. Local tests NOT_RUN; fresh exact-head CI and actual live acceptance required. No new delivery authority or weakened acceptance.

## J. KIQ-HYBRID-01G — reject unqualified prompt optimization

At `4a6943f989278e62588440fe436c4392856dba7d`, [Cognitive Proof](https://github.com/agustealo/AI-Karen/actions/runs/47341761996/job/145071139888) passed two overlapping groups containing all 55 new compact tests (312/312 and 529/529). Main Quality now passed. Chat Burn failed volunteered acknowledgment; additional existing language-contract phrases absent on static audit. Restore exact prior prompt and original static footprint test from `7b01ccb97ff30b4ecc09b7aa97d8d2bb6957d9d7` together, not adjust a test to bless changed wording. The failed 3533/3550 optimization is withdrawn; 3998/4000 pre-optimization baseline restored; 3550 remains an unachieved development target. No live latency improvement claimed. Preserve compact implementation, ledger repair and original mandatory acceptance. Stage while active acceptance runs finish. Local NOT_RUN. Production HOLD.

## K. Governed compact comparison

**KIQ-HYBRID-01I, SOURCE_CANDIDATE:** extend existing isolated paired comparison owner with explicit dual+compact opt-in and compact entry point, nine existing reviewed cases, independent counterbalanced generation/assessment plans, original candidate capture and consumed transport; revalidate compact wire after native inventory checks; compare raw canonical versus compact labels for identical reviewed candidates, keep effective ordinary score separate, preserve full denominators and stop on unverified execution/deadline. Existing formalization and mandatory run_pair remain distinct and unchanged in selection. Ten regression cases authored, NOT_RUN locally; no workflow activation or new production caller. Prior native comparison 145155964586 compact 26.548/26.665s correct synthetic labels, canonical both deadlines; not governed compact live proof. Stage without moving active PR head. Production HOLD.

## L. Explicit compact workflow selection

**KIQ-HYBRID-01J, SOURCE_CANDIDATE:** recovery e93405b83e66 terminal 14/15; Ollama job 145155965050 ordinary chat 17.60s, 776 input tokens, calibration 6/12 raw and 9/12 effective, exact 12-case coverage with all valid contracts; remaining quantity_conflict, conditional_conflict, conditional_unknown false support. Formalization attempted 7/18 arms, six verified assessments, zero gold matches and zero comparable pairs, stopped on original deadline. Add explicit compact opt-in to existing isolated workflow (manual or same-repository synchronize label), mutually exclusive with formalization; reuse source digests, principal validation, one diagnostic selection and unchanged exact semantic-failure continuation predicate. Test both diagnostic modes against all existing shell failure cases, add exclusive flag subprocess cases. No mandatory baseline/budget/threshold changes. New tests NOT_RUN; real compact evaluation and qualification outstanding. Production HOLD.

## M. Native acquisition failure isolation

KIQ-HYBRID-01M: job 145212814158 terminated with exit 124 during model pull at 58% (1.4/2.5 GB, reported 3.3 MB/s), before any native latency probe. This is fixture acquisition failure, not an inference deadline. Separate job 145212814970 did reach ordinary inference and exceeded its original deadline. Reuse the native orchestration owner; emit bounded acquisition-stage failure records and preserve exit status, cleanup and no dispatch after failed image/model acquisition. Both 300-second acquisition limits and the 30-second inference deadline are unchanged. Two new command-double failure cases; local tests NOT_RUN, no new live result. Stage without moving active PR head. Production HOLD.

## N. Bounded native fixture provisioning

KIQ-HYBRID-01N: native job 145233160139 also exhausted 300s during model acquisition (78%, 2.0/2.5 GB, reported 4.0 MB/s), with no inference or semantic result. Combined with 145212814158, this supports a CI-only phase-specific provisioning allowance: image pull 300s, model pull 900s, existing 25-minute workflow cap unchanged. Record the phase limit on acquisition failure; no retry, no partial-model inference, unchanged pin/manifest and retirement checks. The existing 30-second inference deadline, runtime authorization/budgets, required semantic thresholds, model, and mandatory acceptance path remain untouched. Extend existing command-double matrix to verify exact acquisition limits and unchanged inference deadline. This is a provisioning experiment, not demonstrated faster downloads or live execution proof. Local tests NOT_RUN. Production HOLD.

## O. Comparative measurement authority

**KIQ-HYBRID-01P, SOURCE_CANDIDATE:** compact diagnostic per-arm deduction counts mix effective canonical and raw compact authority; paired raw-vs-raw report is already correct. Add explicitly separate raw-provider counts for independently reviewed verified arms, full inventory denominator, excluding unknown/duplicate case IDs, unverified execution, unmatched gold, invalid labels, wrong call counts and exhausted meters. Distinguish effective-canonical/raw-provider deduction authority; do not count independently scored arms as exact candidate pairs or semantic equivalence. Existing formalization report and mandatory baseline unchanged. Thirteen new focused regression cases authored, NOT_RUN locally. Active PR preserved, no live result or gate relaxation. Production HOLD.

## P. Separate request-shape and output-envelope costs

KIQ-HYBRID-01R: exact prior mandatory job 145233160206 failed at semantic_calibration/direct_support after 30021.99 ms. Native representative input consumed 19.791s prompt evaluation and canonical structured output timed out. Source trace: native envelope-control retains canonical user payload, while governed compact v2 uses its own smaller input and transport-bound evidence. Add static source-built fixture measurements of system/user content, minified message and schema UTF-8 sizes for canonical, native output control and governed compact shapes. Reuse existing builders; retain native request, schema, sampling, deadlines, inference count and admission unchanged. Explicitly not actual transport byte counts, token counts or governed execution. No input/output contents or digest values emitted. Regression authored, NOT_RUN locally; staged without moving active head. Current mandatory comparison remains fail-closed on deadline; do not continue after uncertain retirement. Production HOLD.

## Q. Recovered native results and ordinary-chat prompt consolidation

KIQ-HYBRID-01S: exact prior PR head 69215e9e5e68, native job 145253960997 completed all four arms after acquisition correction; canonical 0/2, compact 1/2 (27.723s, 557 input tokens, 25.143s prompt evaluation), other arms deadline-exceeded. Mandatory job 145253961380 failed earlier at authenticated POST /api/chat (HTTP 503, ExecutionDeadlineExceeded, awaiting headers, 4065 content chars, 29983ms); no governed compact comparison or calibration reached. Existing unconditional evidence-first conversation contract consolidates repeated wording (3998 to 3592 characters, static source measurement); preserve all 35 existing behavioral substring assertions, tighten existing character cap to 3650 and add scope assertions. No policy, authorization, prompt ordering, deadline, model, fallback, structured assessment, or semantic gate changes. Behavior and latency NOT_RUN for new revision; reduced source length is not proven token or latency improvement. Production HOLD.

## R. Preserve existing conversation regression contracts

KIQ-HYBRID-01T: Chat System Burn 145283457471 passed 52 name/output/ordering tests, then failed volunteered-fact acknowledgment (1/2). Audit found further literal language/translation/complaint obligations in test_language_adaptation_recovery.py; recover their protected wording and all five volunteered-fact assertions before promotion. Static inspection of three exact test modules retained 74 unique pre-existing or newly added positive literal requirements; two older test modules unchanged. Align the redundant newly added origin assertion with the existing more explicit wording (no behavioral relaxation); retain the 3650 character cap. Source length 3649 vs prior accepted 3998 and failed candidate 3592. Existing runtime, authority, deadline and inference gates unchanged. New candidate NOT_RUN; active head retained while native and mandatory Ollama execute. Production HOLD.

## S. Governed compact execution evidence and remaining semantic failure

KIQ-HYBRID-01V: prior head 1383f7f9d0da2a2ed720f16605031076747cf959, mandatory job 145283459427 reached authenticated Settings/chat and all 12 calibration cases, all provider contracts valid, raw 6/12, effective 9/12; quantity_conflict, conditional_conflict and conditional_unknown remain false supports. This is a valid semantic-calibration failure, not a deadline, and existing continuation admitted the isolated governed comparison. Compact: 8/8 attempted generation/assessment verified; ordinary 8/8 generation, 7/8 assessment, distinct_entities ordinary hit original parent deadline after 23999.99ms generation and 6001.8ms assessment; final pair not attempted; 32 charged calls. Compact assessment range 2197.28–6770.29ms; ordinary seven verified assessments 16741.28–18191.73ms. These are unpaired descriptive times; different generated candidates and provider state prevent causal claims. Only one exact candidate pair (uncertain_premise) had differing labels, no reviewed match; 0/9 comparable deduction pairs, no reviewed gold-matched arms. Do not infer correctness, equivalence or production suitability from completion. Preserve reviewed inventory, canonical admission and unchanged deadlines; prioritize reviewed candidate coverage and structured formal interpretation qualification, not promotion based on speed. Native control 2/2 valid compact at 11871/11900ms, canonical 0/2 deadline. Active head ended 13/15 (Chat Burn literal regression and mandatory Ollama failed). Reconciled staged prompt regression repair with externally merged Knowledge #1487 (main b7301d8cb720ec0e7a4bd8da4a68b35e39ad1d4b), 12 nonoverlapping paths. New head qualification required; no production deployment. Production HOLD.

## T. Bind comparison credit to exact reviewed candidate identity

KIQ-HYBRID-01W: latest governed comparison had 0 gold-matched arms and 0/9 comparable pairs because independently generated text did not exactly match curated candidates. Do not infer semantic equivalence from label agreement or normalize arbitrary generated text. Existing scorer trusted same-label membership and paired boolean; strengthen sanitized diagnostic coverage with exact reviewed-fixture SHA-256, label and abstention identity checks. Emit digest only for known exact reviewed fixture match; no new raw output disclosure, generated unknown hashes, runtime authority, model dispatch, acceptance thresholds, deadline changes or inventory substitutions. Pair reducer requires matching reviewed identities even when two different gold candidates have same label; raw independent coverage requires unique exact reviewed entry. Version paired report v2 and compact diagnostic v2; formal inventory itself unchanged. Added seven adversarial report regression cases; new tests NOT_RUN pending staged promotion. Current active ae9f9bc1fa45 Chat System Burn and cognitive proof passed. Existing live qualification retained. Production HOLD.

## U. Reviewed identity promotion after deadline recovery audit

KIQ-HYBRID-01X: active ae9f9bc1fa4508c7b54831afd867fb0f6f49a449 terminated 14/15, with Chat Burn passed. Mandatory 145296735730 advanced to semantic calibration direct_support then parent deadline (30021.6ms; one call; meter_exhausted=false; transport awaiting headers 29970.60ms). No full calibration or governed optional comparison; retain prior 6/12 raw, 9/12 effective as historical observations only. Native 145296736203 completed schema/compact/compact/schema: canonical 0/2 (30001.933/30001.564ms), compact 2/2 valid and correct synthetic projection (15189.192/14926.425ms). Do not conflate native success with governed delivery. Mandatory representative prompt diagnostic 20322.648ms, structured canonical deadline 30002.23ms. Keep the existing fail-closed continuation on deadline/unknown retirement. Knowledge #1487 postmerge 3/3 passed; #1488 externally merged 7d01958e6003124066fead770ae23a6ff9028f4c. Reconcile staged reviewed-identity repair 39e835c6243d4dcbbb9f4e4d9255196bac0e74fe with seven nonoverlapping Office paths. Fresh exact-head qualification required. The next candidate-elicitation experiment must be distinct from unrestricted original generation, preserve the exact latest premise and actual captured generation, disclose any conditioning and separately score its coverage. No synthetic substitution, automatic paraphrase credit, runtime change, deadline increase or acceptance bypass. Production HOLD.

## V. Separate reviewed copying from unrestricted generation

KIQ-HYBRID-01Y: exact head c0235a8c1ccbdbb260f53d0eb269f49f4791ffa3 Cognitive Proof 145364345728 passed 559-test group (+7), Chat Burn passed, Codex no major findings. Native 145364346163 canonical 0/2 (30002.139/30001.575ms); compact 2/2 valid correct 15744.096/15110.224ms, revision consistent. Mandatory run retained while active. Introduce explicit diagnostic-only reviewed candidate elicitation with existing workflow dispatch or same-repository synchronize opt-in; requires exactly one existing comparison mode and mandatory acceptance. Select nine preexisting targets (4 contradicted, 2 supported, 3 insufficient evidence), including the three known failed calibration targets; prior synthetic user turn asks for verbatim copying, latest premise unchanged. Score only the selected exact reviewed text from genuine gateway capture, never substitute fixture candidate; each arm remains independently authorized and charged for generation plus assessment. Separate conditioned report version/scope, target identity and selection digest. This is controlled copying/assessment, not independent reasoning or proof of instruction delivery. Unrestricted mode remains default; no runtime/API, authorization, budget, deadline, acceptance or continuation changes. Nine new test cases authored; NOT_RUN. No opt-in label applied and no branch mutation until current mandatory evidence terminal. Production HOLD.

Conditioned report hardening: both existing comparison reducers resolve against the selected one-gold-per-case inventory and require its target digest before comparative/raw credit. Invalid target rows retain transport counts but lose semantic credit. Four additional regression cases cover valid, missing, wrong, and another reviewed target. Total 13 new cases authored, NOT_RUN. Unrestricted scoring behavior retained. No production runtime edits.
