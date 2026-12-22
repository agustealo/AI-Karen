# 07 | Roadmap, architecture decisions, risks and maintenance log

**Snapshot date:** 2026-11-20, source `main@9b956d892a8f4773c0173a7773af74d23ad0eb33`. PR status must be refreshed before work. This document is a living index, not a scheduling or release promise.

## 1. Current development slices

| ID | Work | Status at snapshot | Authoritative evidence |
| --- | --- | --- | --- |
| **KIS consumer integration / #1474** | General Search label, mode controls, bounded query hints, request continuity, source provenance, deterministic extraction fence | Source candidate; local tests and live acceptance required | [PR #1474](https://github.com/agustealo/AI-Karen/pull/1474) |
| **KIS-1474A** | Integration recovery: JSX clarification lint correction in all three UI mirrors; shared runtime import defect tracked separately | Source correction only; fresh CI required. Prior head `428596c6aeb0`: frontend lint failed, backend collection failed on missing `local_only_mode_enabled`, merge acceptance not requested | [Frontend log](https://github.com/agustealo/AI-Karen/actions/runs/46965022077/job/143763767297), [Backend log](https://github.com/agustealo/AI-Karen/actions/runs/46965022077/job/143763767108) |
| **KIS-1474A combined acceptance** | Integrate pinned shared runtime recovery #1476 (`67e662caaeb5`) and its mainline ancestors into the existing KIS candidate; no overlapping changed paths | Combined candidate; #1476 passed 14/15 workflows, real Ollama semantic calibration failed at 30,012.68 ms. Do not merge KIS ahead of canonical dependency acceptance. No model, budget, gate or release relaxation. | [Shared runtime proof](https://github.com/agustealo/AI-Karen/pull/1476), [remaining live-model failure](https://github.com/agustealo/AI-Karen/actions/runs/46992398371/job/143862624360) |
| **KIS-1474B.1** | Reserve geocoding and forecast HTTP requests against the original governed execution meter; cap each request by remaining monotonic duration; preserve explicit permission denial | Source candidate; controlled transport regressions prepared (zero/one/two requests, prior use, expired deadline), not live provider proof. Legacy unmetered caller compatibility retained, broader admission audit pending. | Existing weather adapter and search option tests; fresh exact-head CI required |
| **KIS-1474B.2** | Reuse a single acquisition deadline across discovery and crawl, cap each stage by the original meter remaining time, remove positive floor at zero budget, retain observed snippets without late crawling or persistence | Prepared successor to B.1; six deterministic clock regressions, explicit weather adapter test in existing plugin CI. Source candidate only; no new timer owner or budget expansion. Acquisition scope only, extraction/persistence end-to-end deadline and legacy admission remain separate audits. | Existing crawl contract / plugin CI; fresh exact-head proof required |
| **KIS-1474B.3** | P0 source-confirmed: consumer `/api/plugins/execute` creates a RuntimePolicy plan but does not bind a meter; the dispatcher drops plan/budget for standalone modes. Existing chat authority is correctly preserved and General-only. | OPEN, repair NOT_RUN. Reuse original issuer-approved standalone plan and one meter; bind exact actor/tenant/session/request/correlation/plugin, deny grant replay/substitution, enforce quota/deadline on every hop, preserve chat fallback restrictions and no-network clarification. Trace direct tool callers and test all supported modes. Do not manufacture chat authority or add another policy/registry. | #1474 admission audit; GitHub Issues disabled (HTTP 410); repository and live-provider acceptance pending. |
| **KIS-1474B.3A** | Bind standalone Search at existing policy issuer, PluginService, extension context and executor; preserve original plan/meter and committed payload, one-use admission/handler transition; both dispatcher copies use the same binding, chat General restriction retained. | SOURCE_CANDIDATE; controlled service/executor tests prepared; exact-head CI and direct tool/hook caller audit required. Not live acquisition proof. | Existing RuntimePolicy issuance and ExtensionExecutor; no new registry or gate. |
| **KIS-1474B.3A.1** | Correct Core isolation failure observed at ff59729786ed (Beta Provider Wiring job 143886493576): outer ExtensionExecutionContext projects existing core ExecutionContext and opaque identity; issuer checks original grant and phases without importing extension code. Reconcile #1476 strict configuration and external model guard. | SOURCE_CANDIDATE; architecture gate unchanged; new exact-head proof required. | Existing policy issuer and outer composition edge. |
| **KIS-1474B.3A.2** | Correct fixture capability from echo to canonical execute; preserve all seven executor replay/authority cases and add seven real dispatcher mode handoff tests using issuer-bound grants and controlled acquisition. | Prior a74de1cb2698 Beta Provider Wiring passed; Plugin Backend failed 3 cases at invalid_capability (job 143892450931). SOURCE_CANDIDATE, fresh CI required. Controlled adapter tests are not real network or signed-in browser proof. | Existing executor and mode input suites; Ollama remains separate internal failure. |
| **KIS-1474B.3A.3** | Use actual dispatcher constructor in mode tests so replay denial has its normal logger and lifecycle state; prior 2b25586635ac Plugin Backend job 144121698559 passed all 7 executor cases and 1 PluginService binding case, all 7 mode tests reached replay rejection but failed on missing fixture logger. | SOURCE_CANDIDATE; assertions unchanged, fresh CI required. | Existing mode input regression suite. |
| **KIS-1474B.3B.1** | DirectCapabilityExecutor forwards original meter and runtime scope for every web_search tool invocation, not just General; mark these calls governed to bypass generic ToolService cache. Weather route regression asserts original identities. | SOURCE_CANDIDATE; authenticated generic `/api/tools/{tool_name}/execute` still lacks issuer-bound Search authority and legacy raw tool calls may omit meter. Search manifests declare no hook points; legacy execute_hook method unmetered if directly invoked, reachability not proven. Non-General plugin fallback is not certified and remains General-only at dispatcher. Do not widen its scope without explicit intent-bound proof. | Existing direct capability and tool service owners; fresh CI required; remaining standalone tool ingress and hook audit OPEN. |
| **KIS-1474B.3B.2** | Require original issuer-bound ChatRuntime context/plan/meter for registered web_search, verify actor/session/request/conversation/correlation/policy and capability, gate and already-reserved deadline; resolve tool aliases before cache and deny ungoverned generic calls. Standalone consumers use existing governed Search plugin ingress; no new grants or registry. | PREPARED SOURCE_CANDIDATE; convert existing valid option/scope tests to real issuer bindings, add raw-denial and alias/stale-cache cases. Public generic Search calls now intentionally deny pending canonical route adoption; unknown callers must be audited. No gate weakened. | Existing ToolService / WebSearchTool; exact-head CI and signed-in live paths pending. |
| **KIS-1474B.3B.2 acceptance recovery** | f78b51f98f2c: Plugin Backend job 144159939821 passed seven executor cases, seven dispatcher-mode cases, PluginService binding, six shared-deadline cases and weather meter denial. 22/23 workflows green; Ollama job 144157607067 failed semantic calibration deadline (direct_support 30021.77 ms). #1476 7acf4952b287: 19/20 workflows, ordinary chat HTTP 503 while awaiting headers (144157330860). | Integrate prepared B.3B.2 and seven disjoint shared diagnostic/prompt files; exact-head acceptance NOT_RUN. Prior controlled tests do not certify signed-in live acquisition. Generic raw Search tool now fails closed; remaining legacy callers, non-General fallback and per-invocation tool replay accounting require audit. | No changed thresholds, model budgets or gate waivers. |
| **KIS-01** | Consolidate automatic mode selection in CORTEX; explicit override validation, no-web/private/non-search refusal before acquisition, remove planner classifier and manifest default | Source candidate. Focused routing regressions added; exact-head CI, independent review and signed-in acceptance pending. Advanced synthesis and real deep research remain open. | [Runtime contract](02_SEARCH_RUNTIME_AND_CONTRACTS.md) |
| **SR-01** | Consumer routing, cited synthesis, live provider and authenticated deployment acceptance | **RED**, not consumer-certified | [Consumer Release SR-01](../../intelligent-search/CONSUMER_RELEASE_SR01.md) |
| **KIS-GRAPH-01A** | Graph-native UX, ownership, safety contract | **Merged** | [PR #1117](https://github.com/agustealo/AI-Karen/pull/1117), `f9ff898` |
| **KIS-GRAPH-01B** | Draft vs completed search, stale labeling, retained tabs, race/cancel tests | **Merged** into main at `be559566b` | [PR #1118](https://github.com/agustealo/AI-Karen/pull/1118) |
| **KIS-GRAPH-01C1** | Source-backed passage graph plus accessible Graph lens | **Merged**, CI green; target-host acceptance still pending | [PR #1119](https://github.com/agustealo/AI-Karen/pull/1119) |
| **KIS-GRAPH-01C2** | Authorized cognitive memory graph projection via NeuroRecall selected results | **Design/ownership audit only** | [03](03_GRAPH_MEMORY_AND_INVESTIGATION.md) |
| **KIS-GRAPH-01D** | Synchronized Answer/Graph/Timeline/Evidence panes, accessible selection | **Proposed** | [04](04_CONSUMER_UX_AND_ACCESSIBILITY.md) |
| **KIS-GRAPH-01E** | Durable investigation session, source-bound followups, governed workflow receipts | **Proposed** | [02](02_SEARCH_RUNTIME_AND_CONTRACTS.md), [03](03_GRAPH_MEMORY_AND_INVESTIGATION.md) |
| **KIS-GRAPH-01F** | Live target-host E2E, real graph/source authorization, responsive and release proof | **Proposed, blocking consumer claim** | [06](06_DEVELOPER_WORKFLOW_AND_RELEASE.md) |

## 2. Architectural decisions (ADRs within existing ownership)

### ADR-IS-001: Reuse canonical PostgreSQL cognitive memory graph
**Decision:** No new graph database or independent graph memory store. Existing `LeanGraphService`, `PostgresGraphRepository` and governed event models are the only durable graph projection authority pending a separately benchmarked/approved ADR. **Rationale:** preserve source truth, migrations, tenant isolation, temporal semantics and recovery. **Risk:** visualization-friendly projection and graph scaling need measured performance work.

### ADR-IS-002: Search plugin is a governed capability, not a new chat runtime
**Decision:** Plugin retrieves/extracts; CORTEX decides eligibility; runtime authorizes, builds prompts, routes provider/model and synthesizes; React displays output. **Rejected:** separate plugin LLM router, model selection in handler, keyword intent fallback in UI.

### ADR-IS-003: Distinguish retrieval evidence from synthesized answers
**Decision:** Source excerpts and retrieval overviews remain explicitly evidence. Only actual runtime generation with citations can be labeled an answer. **Risk:** consumers may perceive an evidence-only result as less polished; truthful degradation takes priority.

### ADR-IS-004: Graph edges must be attributable, scoped and typed
**Decision:** Each visible relationship needs source lineage, verification state, relationship allowlist and scope check. **Rejected:** client-inferred “related” lines, raw private traversal payload and graph score as confidence-of-truth.

### ADR-IS-005: LangGraph only for genuine multistep workflows
**Decision:** Quick search doesn't instantiate graph workflows by default. Complex research and actions use runtime-authorized LangGraph checkpoints, task receipts, audit and approvals.

### ADR-IS-006: Search continuity separates editable draft from completed evidence
**Decision:** Editing a question/mode/advanced control must not erase successful evidence; a stale indicator and completed-mode lenses preserve context. **Evidence:** PR #1118 (merged after initial snapshot). **Risk:** don't present the prior result as answering the new query; do not claim persistence beyond in-memory UI.

### ADR-IS-007: A published graph view is not hidden reasoning
**Decision:** Show inspectable evidence, source-backed claims, relationship paths, status and workflow receipts. Never render hidden model chain-of-thought or privileged reasoning prompts.

## 3. Known gaps and adversarial audit queue

**P0 correctness/security**
- Verify all active mode overrides and the auto default run through CORTEX/runtime eligibility.
- Resolve frontend camelCase crawl settings versus backend snake_case parse contract.
- Confirm source-lineage ACL and revocation rechecks before any selected memory graph node is public.
- Audit `InternetCapabilityService` query logging for privacy/retention concerns.
- Prove graph URL matching, source completeness and domain/egress controls with real provider data.
- Establish actual provider/model synthesis/answer provenance before “answer first” rollout.
- Verify only one canonical mounted plugin tree controls users, and packaged copies are generated or audited.

**P1 consumer features**
- Search composer / answer-first layout; improved typography and progressive controls.
- Real read-only Graph lens, evidence inspector and accessible adjacency list.
- Preserve research snapshots, query history and explicit server save acknowledgments.
- Temporal lens and contradiction evidence, scoped source-bound followup.
- Responsive 390/768/1024/1440 browser acceptance with keyboard support.

**P2 advanced capabilities**
- Authorized context comparison, research graph filtering, multi-entity relationship investigation.
- Graph ranking experiments after labeled benchmarks, high-degree distractors and p95 assessment.
- Monitoring/subscriptions, plugin action handoffs, multimodal extraction only under runtime policy.

## 4. Risk register

| Risk | Priority | Evidence required to close |
| --- | --- | --- |
| Source-to-memory graph data leak | Critical | Real cross-tenant, revocation, source ACL and cursor replay tests |
| Untrusted content promoted to instructions | Critical | Prompt-injection and tool-permission tests across search/synthesis |
| Graph connects unsourced claims | High | Exact provenance, source completeness and unknown-edge rejection tests |
| Source snapshots mislabeled after mode edit | High | PR #1118 continuity tests and real browser run |
| Config/options silently dropped | High | End-to-end payload/handler/request-model contract tests |
| Provider success confused with model synthesis | High | Per-claim citation, model/provider execution and degraded-path receipts |
| Vercel-only preview treated as target-host acceptance | High | Real authenticated deployment origin and backend revision attestation |
| Multiple plugin copies drift | Medium | Import/bundler and shipped-artifact comparison |
| Expensive graph traversal / fanout attack | High | Depth, resource/timeout/cycle denial tests, p95/p99 benchmarks |
| Future graph visual UI inaccessible | Medium | Keyboard, list alternative, reduced-motion, screen reader acceptance |

## 5. Proposed next Kiro-style handoff

**Task KIS-GRAPH-01C2: Governed cognitive graph read model**

**Objective:** Expose selected and authorized cognitive graph provenance for consumer investigation without bypassing NeuroRecall or leaking raw graph rows.

**Do:** identify runtime-approved recall entrypoint; add typed read-only projection over final eligible memories, preserving source/event IDs only where authorized, temporal fields, relationship evidence and degradation. Put output into existing response composition or one clearly owned runtime read service. Add cross-tenant, source revocation, ambiguity, timeout and absent-graph tests.

**Reuse:** existing memory graph repository/service, `HybridRetrievalRouter`, `NeuroRecall`, source-lineage authorizer, runtime auth and correlation; existing search types and plugin UI.

**Avoid:** new Neo4j/Kuzu database, raw graph-to-client RPC, new independent memory ranking, React-built edges, hidden chain-of-thought, direct unapproved memory persistence.

**Files to inspect:** `core/memory/retrieval/neuro_recall.py`, `retrieval/retrieval_router.py`, `core/memory/graph/`, `platform/memory/postgres/graph_repository.py`, `core/runtime/`, `services/tooling/internet_capability_service.py`, consumer `types/index.ts`, `ResultsWorkspace.tsx`.

**Proof:** exact-head CI; tenant/source ACL denial; no pseudo-memory; bounded graph; selected-memory-only output; existing search unaffected; live PostgreSQL acceptance; runtime and UI schema tests.

**Risk:** live source authorization may be unavailable for some legacy-derived memories. **Fail closed** and expose a truthful graph-unavailable state; never display a private edge because it was present in an intermediate retrieval result.

## 6. Wiki maintenance policy

- Source changes and this wiki are updated together in the same PR.
- Do not revise status to green because tests exist; cite exact-head runs and real deployment.
- Add an ADR for any change introducing a new backend, graph schema, persistence authority, routing owner, plugin execution boundary or external dependency.
- Retire dead/duplicate docs only after GitHub/code references, CI scripts and release links are audited. Historical summaries can be marked archived rather than rewritten to falsely match current implementation.
- On each major milestone, update the status table, security matrix, test commands, source diagram and consumer acceptance results.

### KIS-03B — Automatic workspace routing (source candidate)

Automatic now uses the same synchronous governed runtime as the supported
explicit retrieval modes when no specialized standalone options are requested.
CORTEX emits a decision-bound selected mode, not an authorization. The runtime
fails closed on missing/mismatched selection, private/no-web intent, and
incompatible observation filters. The existing weather clarification and
structured observation are distinct from grounded web synthesis. Stock market
mode is public market-context retrieval, not a quote/price-feed capability.
The three shipped clients display the actual returned mode and never retry a
denied runtime request via the plugin. Explicit extraction, crawl and
specialized mode controls remain on the existing governed plugin route.

Original dependency order: #1628 canonical mode selection was incorporated into
#1631; #1629 supplied article authority and #1632 implemented provider filter,
research and extraction contracts separately. The consolidated candidate below
now carries all four slices for joint review and exact-head acceptance.
54 focused UI contracts passed; 9 resolver/binding cases and 4 refusals passed.
Full backend and live provider/model/browser proof are final-stage requirements,
not implied by these source checks. Production hold remains active.


### KIS-05A — Consolidated search sprint integration (source candidate)

- Reconcile the existing #1631 head `61bf3cf0d0a8` with live main
  `4ff8da3174ff`; preserve the independent planner routing, declared timezone
  provenance, daily window, clarification/resume and all other main changes.
  The four overlapping files were merged against the verified common base;
  the ledger's concurrent append was resolved by preserving both entries.
- Integrate #1632 at `9ef7355cb215` into the same candidate. #1628 is an ancestor of #1631. The four shared
  search/contract files merged without textual conflicts. Final ancestry audit
  showed #1629 was not yet included; merge its exact three-file source changes
  (lazy scoped article service, regression tests and ownership ledger) and add
  that PR head as a merge parent. No duplicated authority, new
  router, provider, graph, or execution path is introduced by integration.
- Keep predecessor PRs as review evidence until the consolidated candidate
  is independently reviewed and passes merge-stage gates. Their prior
  CI does not certify the combined candidate. Do not merge the same patch
  twice or bypass the existing qualification or production-hold gates.
- Structured extraction continues to require explicit deterministic field
  rules. General semantic extraction, live acquisition, signed-in end-to-end
  acceptance and model-specific capability qualification are not proven.

- Focused integrated checks: 54/54 Search API and payload tests passed; 24 sprint Python files compiled, eight invalid patterns rejected and eight isolated extraction/response cases passed. The final article-wiring follow-up compiled; durable article readback and complete backend/live verification remain pending.

### KIS-05E / KIS-06A — Separate provider prerequisite, advance evidence retrieval

KIS-05E is blocked on immutable executed-revision evidence from a supported
local provider; not an authorization to bypass qualification or extend the
runtime with speculative engines. Continue independent Intelligent Search work.
KIS-06A closes source-level URL/revision, ranked result and citation projection
drift with a single selected-source authority, actual redirect destination,
explicit unscored discovery previews, and retained retrieval bounds. The
security/provenance ledger records scope, controlled proof and outstanding
live acceptance; no release gate was waived.
