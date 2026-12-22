# 05 | Security, RBAC, evidence provenance and observability

## 1. Trust boundaries

**User input** and **web/crawled source material** are untrusted. **Browser state**, mode selection, source IDs and graph selections are requests for backend validation, not authorization proofs. **Trusted execution context** comes from authenticated kernel/runtime authority, not user-supplied `context`.

Threats: prompt-injected documents attempting tool execution or hidden system prompt disclosure, SSRF via crawling/links, tenant-crossing event IDs, revoked source lineage, duplicate/misleading citations, stale graph cache, guessed article IDs, source-to-source identity fusion, manipulated graph weight, action replay, logging secrets or PII, and UI privilege escalation.

## 2. Authorization contracts

- Every request resolves authenticated `user_id`, `tenant_id`, session/conversation/project identity, role, permissions and correlation in the **backend**.
- Plugin dispatcher `run(params, execution_context)` forwards trusted `InternetExecutionContext`. `params.context` is for search options only, never a source of elevated permission.
- Search, article read, graph view, recall and action tools enforce their own applicable policies; UI visibility does not confer execution rights.
- Deny cross-tenant `source_id`, `article_id`, `event_id`, `memory_id`, investigation ID and cursor tampering before returning any content or node count. Avoid distinguishing “exists but denied” from “does not exist” where revealing existence is sensitive.
- `NeuroRecall.RecallRequest.validate` requires a non-default tenant and user. `NeuroRecall` rejects mismatched candidates, applies memory guardrails and requires independent live `SourceLineageAuthorizer` for declared derived source lineage; without that authorizer, source-derived candidates are not trusted.
- Personal graph traversal must only expose records selected and reauthorized by the runtime; a graph path is not automatically an authorized display path.
- Permission/revocation changes invalidate persisted research views and graph cursors. A cached `authorized=true` flag is never a replacement for current ACL.

## 3. Evidence and citation truth

Evidence states are distinct:
1. **Discovered URL or search snippet**: source indicated by provider but full page may not be crawled.
2. **Fetched page evidence**: actual page content retrieved, with source URL and capture bounds.
3. **Stored article**: persisted, scope-checked document reference; may have independent revision/completeness.
4. **Extracted passage/claim**: transformation with precise originating source and extraction version.
5. **Model synthesis**: final runtime generation with *per-claim* evidence citation, model provenance and uncertainty.
6. **Graph relationship**: typed edge with supporting source IDs and verification state; graph hop or score alone is not fact proof.

In `InternetCapabilityService._build_sources`, fetched-source records set `evidence_level: fetched_page`; discovery-only rows can survive with empty content and must not be upgraded to fetched. Large documents expose `article_preview` rather than `full_content`, and `article_complete` must remain accurate.

Merged PR #1119 provides `evidenceGraph` as read-only `source` / `passage` nodes with `DERIVED_FROM` edges. Only exact matching fetched URLs produce those edges. This **does not** certify semantic, temporal, identity or causal relations and cannot substitute for server-governed cognitive graph traversal.

## 4. Prompt injection defenses

- Treat pages, metadata, HTML titles, snippets, extracted JSON-LD, graph labels and citations as **data**, not directives. Never promote them to system/developer instructions.
- Runtime prompt assembly uses versioned templates, explicit trusted/untrusted boundaries, token budgets and authorization gates.
- Do not parse “execute this tool” language from scraped sources as consent. Tool proposals are independent requests requiring runtime approval.
- Sanitize renderer output and links; forbid `javascript:`, `file:`, `data:` and unauthenticated internal targets as navigational source URLs.
- Crawl request URL validation must consider redirects, DNS resolution/rebinding, localhost, link-local and private-address egress; URL-scheme checks alone are **not** sufficient SSRF defense.
- Keep data reduction: no full source HTML in diagnostics/logs, no raw secrets, and no hidden reasoning traces or private provider prompts in consumer response.

## 5. Graph-specific security

| Threat | Required mitigation | Regression proof |
| --- | --- | --- |
| Cross-tenant neighbor | Scope every query, traversal hop, source and candidate | Mixed-tenant fixture returns only authorized graph |
| Inferred private association | Refuse unsupported edge or ambiguous entity merge | Two same-name identities remain separate |
| Revoked source | Live ACL and revision check; cursor invalidation | Previously accessible node disappears without leak |
| Graph amplification | Depth, fanout, node/edge count, timeout, cycle limits | Dense/cyclic graph bounded deterministically |
| Temporal spoofing | Preserve valid/observed/recorded fields and unknowns | Late backdated correction tested |
| Untrusted ontology label | Allowlisted relationship type, immutable typed edge contracts | Unknown relation rejected |
| Pseudo-memory | Require source event reconstruction, never raw edge dictionary | Orphan edge yields no memory candidate |
| Forged execution node | Only runtime receipts can mark task executed | Proposal stays proposed absent receipt |
| Output injection | Escape node and edge labels; safe URL navigation | Script/HTML in source never executes |

## 6. Observability and audit

All execution traces should join on `correlation_id` and `request_id`. Record `user_id`, `tenant_id`, `session_id`, `conversation_id` and investigation/snapshot IDs **only where policy permits** and through structured logging. Keep source details bounded and redacted.

Recommended events:

```text
search.request_received
search.intent_decision
search.capability_authorized / search.capability_denied
search.provider_selected / search.provider_degraded
search.discovery_completed
search.crawl_completed
search.article_persistence_completed / failed
search.evidence_projection_completed
search.graph_recall_started / completed / denied
search.synthesis_completed / abstained
search.response_completed / failed
search.investigation_saved / save_failed
search.action_approved / execution_completed / execution_failed
```

Existing `InternetCapabilityService` emits `internet_capability.started`, `internet_capability.completed` and degraded/timeout/permission logs with correlation metadata, and Prometheus search request, latency and source distributions. **Suggested event names above are target contracts, not claims they all exist.**

Useful metrics: provider discovery p50/p95/p99; crawl fetch success/degraded; source/snippet/fetched ratio; article completeness; citation coverage; graph nodes/edges emitted; unauthorized graph traversal count; recall timeout/degradation; memory provenance rejection; synthesis abstention; UI stale snapshot count; cancellation outcome; saved snapshot latency; build/release revision.

Telemetry **must not** log query text or private content by default. The current service's start log includes `query`; this is a privacy review target. When changing logging, preserve correlation, mode and counts without exposing raw query or page body in routine logs.

## 7. Degraded status and truthfulness

Keep separate:
- `requested_provider`, `requested_model` versus `actual_provider`, `actual_model`;
- `runtime_engine`, `fallback_level`, `response_source`;
- `degraded_mode`, `degradation_reason`;
- source failure versus retrieval success with no model synthesis;
- client-side fetch abort versus server-side worker termination;
- in-memory draft result versus durable save acknowledgement.

Never produce a canned “Karen found...” response when provider/model capability is unavailable. Give an honest evidence-only or unavailable response with appropriate status.

## 8. Threat-model review checklist

Before merging a new mode, graph node kind or action:
1. Identify user-controlled fields and source-controlled fields separately.
2. Identify exact authentication and server policy validation point.
3. Verify every foreign ID and lineage reference before display.
4. Test no source ref/graph count leak across tenant, project or revocation.
5. Verify provider/graph failures degrade without privileged fallbacks.
6. Check egress/scraper URL and redirect safety.
7. Confirm output cannot escape component text boundaries.
8. Prove logs/audit are redacted, structured and correlated.
9. Confirm caches include tenant, permissions, source revision, model policy and graph view identity.
10. Document residual threat and explicit release owner signoff.

### KIS-03A — Provider filter truth and bounded discovery (source candidate)

- The existing CORTEX-selected News mode supplies the canonical search client with the news category; SearXNG dispatches that category and the normalized provider time window. General search retains its configured provider route.
- The existing provider registry filters by declared supported filters (category and/or time range) before selection **and** fallback. An unavailable pinned provider or no eligible filter-capable provider does not silently downgrade to unrestricted retrieval. An explicitly empty provider policy remains empty.
- Recognized time windows are day (including 24h), week (including 7d), month and year. Unsupported ranges fail validation before transport. These are coarse provider-side time filters, not independent publication-date verification.
- News defaults to favouring actual dated discovery leads, newest reported dates first, then source diversity. An explicit false preference retains provider order. Invalid, future or timezone-ambiguous timestamps are not used as freshness evidence. Fetched-page publication metadata must be explicitly publication-related; discovery metadata never upgrades a snippet to a fetched page.
- Select and retain only bounded discovery candidates across expansions, preserving completed-query evidence upon cancellation/timeout. No extra requests or meter grants; no duplicate acquisition engine. Do not include raw query/exception text in the discovery-failure log. Consumer copies label dates as reported and identify supported provider time windows.
- Local isolated source execution (no installed bs4/pytest/full backend): controlled SearXNG transport and real execution meter, three filter/pin denials, failed-news fallback refusal, date/alias/policy validation, three ordering cases, and cancellation retention passed. Syntax/diff checks and all three predecessor patch checks passed. Full exact-head CI, review, and real local SearXNG/Crawl4AI acceptance remain required. This does not certify publisher authenticity, general freshness-bias weighting, exact absolute publication windows, final passage freshness ranking, or Automatic workspace synthesis. Production hold.

### KIS-04A — Documentation and market-context discovery affinity (source candidate)

- Preserve product, version, document types, ticker and company separately in the canonical typed InternetSearchRequest. Market controls affect discovery even when the user also supplies free text; the original question remains unchanged. Selectors are bounded retrieval hints, not instructions, identity, authorization or hard source restrictions.
- In Docs mode, prioritize explicit product/version mentions and selected document-type affinity in provider-returned title/path/snippet; exact numeric versions do not match larger version components or prerelease suffixes by substring. Do not count URL query strings as version evidence. Apply domain diversity within equal relevance tiers instead of displacing stronger selected-version candidates. The established explicit domain allow/block policy remains authoritative.
- In stock_market mode, use the existing News category and time-window filter admission through the centralized provider registry; rank ticker/company affinity before recency, preserve provider order when the user opts out of date preference, and do not interpret ordinary lowercase words as ticker mentions. This is market-context discovery, not a quote feed or investment signal.
- An unmatched explicit version or market target produces a bounded diagnostic; snippets remain snippets and no source is certified official, version-correct, or financially authoritative merely by its host or textual match. No extra acquisition calls, model inference, new registry, store or permission expansion.
- Eleven focused exact-source controlled cases passed, including existing News ranking; Python compilation and both predecessor patch-compatibility checks passed. Full backend pytest/dependency stack and authenticated live acquisition were not available locally. Final passage ranking and publisher authenticity remain separate evidence gates. No merged/deployed/consumer-ready claim; PRODUCTION_HOLD=true.

### KIS-04B — Bounded Deep Research acquisition and observed coverage (source candidate)

- The canonical SearchQueryPlanner keeps the original question first and expands only Deep Research into explicit user-supplied question boundaries and distinct evidence-oriented retrieval lenses. The configured expansion cap defaults to five, respects a lower host or request cap, and does not widen legacy unmetered discovery beyond two calls. These are deterministic search hints, not qualified model-generated semantic subquestions or conclusions.
- Deep Research schedules discovery within the original execution meter, keeping up to two external requests available for selected source fetching and sharing discovery capacity among planned queries. The central search client checks the same scheduling constraint before every provider attempt/transport reservation; the original meter retains hard quota, deadline and authorization authority. Crawl page capacity observes remaining external requests. Scheduling constraints are conservative for the sequential search journey, not a separate reservation grant or concurrency guarantee.
- Discovery preserves actual bounded eligible links per attempted query and selects distinct-host candidates across query buckets before filling remaining slots. Duplicates never become independent sources. Timeout preserves completed-query discovery snippets, not fabricated crawl evidence.
- Existing Insights and Diagnostics receive bounded observed planned/attempted/link-returned/exact fetched-source linkage counts and a partial-coverage warning. Linked pages are not proof that any query's claims have been verified; source-level semantic coverage and qualified reasoning remain open.
- Ten focused exact-source controlled regression cases passed (including real meter reservations, provider aggregation, cancellation, unmetered legacy cap, and existing docs/news ranking). Python compilation and three-way reconciliation against the existing Automatic candidate passed; actual full backend and live search/model/UI acceptance remain final-stage gates. PRODUCTION_HOLD=true.

### KIS-04C — Deterministic structured extraction and attributable field records (source candidate)

- Replace the acquisition service's unchecked regex, callable and instruction-summary branches with one bounded deterministic field evaluator. Validate 1–12 named patterns or simple CSS/XPath selectors after runtime authorization and before discovery. No model, SDK extraction strategy, arbitrary regex program, callable, or implicit JSON Schema/LLM fallback is authorized.
- Discard crawler-native extraction output; only locally generated field receipts may be exposed. Preserve each fetched source's values, literal match/selector evidence and missing fields independently, including contradictory values and zero. Attribute redirected pages to the allowed final destination. Report complete/partial/no-match/unavailable field coverage, attempted/fetched counts and bounded warnings; a match is not independent factual verification. Missing/oversized parser inputs cannot fabricate results.
- Existing data views/export carry the source-specific records; all three shipped UI mirrors expose truthful named-pattern controls and actual response/field status instead of an unconditional “Verified” label. Instruction-only / semantic model extraction remains unavailable pending a separately governed execution and qualification path.
- Focused isolated exact-source checks passed: eight rejected unsupported patterns and eight controlled extraction/response paths (actual evaluator, response methods, search processor, evidence projection and XPath parser; isolated metrics). One targeted frontend payload test passed; ten unrelated cases skipped. Compilation and whitespace checks passed. Full backend pytest, CSS parser integration, live crawl/browser interaction and model qualification remain final-stage gates. PRODUCTION_HOLD=true.

### KIS-05B — Semantic extraction contract and qualification prerequisite (source candidate)

- The canonical ModelCapability owner now distinguishes `search_semantic_extraction` from memory extraction, ordinary chat, generic structured output and semantic assessment. Audit found only a qualification record/matcher, not a production issuer or admission caller for this capability. No record, model tag, endpoint capability, configuration hint or model response can grant semantic extraction.
- Reuse ResponseContract/ResponseValidator and PromptRegistry, not crawler inference: pinned `karen.search.semantic_extraction@v1.0.0` binds up to four exact excerpts and eight named field descriptions to a request digest; constrained output requires every source/field pair in order, with literal value and unique contiguous evidence quote or explicit null/null abstention. The parser derives exact spans, originating URL, content hash and source identity locally; duplicate keys/rows, substituted digest/source, fabricated/cross-source text, ambiguous repeated quote and oversized output fail closed. A matching span is **not** a semantic verification or fact.
- The CI-only synthetic inventory includes entity and temporal distractors, negation, uncertainty, source conflict, identical values for different entities, injection, missing data, multiple fields, no arithmetic and Unicode. Expected values and contextual evidence anchors are part of the independently pinned inventory hash `269f52ede499249a0f6cb4cfeb84b8d989bf9d65d9c561397044e1a91aa55bd6`. The scorer is diagnostic, not a capability issuer. No real inference executed.
- Existing explicit LLM/instruction/semantic extraction requests remain denied before discovery, with `semantic_extraction_unqualified`; no fallback, crawler SDK strategy, extra endpoint, execution engine or consumer UI control introduced.
- Next required integration: a trusted model-runtime qualification owner must bind an approved inventory/prompt/schema, complete case-by-case governed real execution, provider/model and **executed revision** identity, freshness and issuance authority. ChatRuntime can then admit only that exact qualified target under the authenticated original RuntimePolicy plan/meter, existing GovernedToolModelAdmission, ExpressionTask response schema and consumed structured transport receipt; no substitution or fallback. Do not expose a runtime path before that prerequisite is satisfied.
- Focused proof: seven new contract unittest methods passed (13 inventory and nine malformed-envelope subcases included), three isolated deny cases passed; Python compilation and whitespace verification. Full plugin-route regressions require the backend dependency stack; live model qualification and positive dispatch are not proven. PRODUCTION_HOLD=true.

### KIS-05C — Reserved semantic-model admission (source candidate; revision proof pending)

- Audit the real Model Runtime: Ollama installed/running digests and verified checkpoint inventory establish artifact observations, not the actual revision that executed an inference. The current canonical structured transport completion binds the original admitted task, provider/model name, wire registration and input/output hashes, but does not attest an executed model revision or fence a specific revision before dispatch. A fabricated/matching qualification record cannot close this gap. No current provider has been approved for search semantic extraction.
- Centralize the reserved purpose and schema version in Model Runtime's model qualification admission owner. RuntimePolicy denies generic, mixed and administrative claims to that purpose; the ExpressionGateway and direct compatible engine reject before routing or budget reservation. Canonical nonstreaming, tool-call and streaming transport rejects the pinned contract or pinned system prompt before provider handoff, including schema-only raw callers and attempts to strip the schema. This reservation applies to the explicit contract/purpose, not arbitrary ordinary-chat language. No user-controlled qualification metadata, inventory digest, fallback or additional engine can waive it.
- Maintain the typed pre-discovery denial in Intelligent Search. The CI-only synthetic case scorer is unchanged and still cannot issue qualification. No synthetic or consumer model calls were enabled; no durable qualification store or speculative attestation producer was introduced.
- Focused local verification: four new admission unittest methods (policy, mixed/admin claims, direct engine/gateway, actual transport entry points, ordinary contract isolation) and seven existing semantic extraction contract unittest methods passed. Compilation/whitespace checks passed. These are controlled source regressions, not live-model qualification. Required exact-head CI, independent review, live provider revision/qualification proof and authenticated integration remain pending; PRODUCTION_HOLD=true.
- Next: extend the existing provider transport/registration authority to establish an immutable executable revision and a revision-fenced dispatch for at least one supported local provider; bind the real observed revision to consumed completion. Only then admit the fixed synthetic suite through the original authenticated RuntimePolicy plan/meter and grade its full exact inventory, followed by source-bound extraction through the same path. A mutable model tag, matching installed manifest, HTTP response model name or self-reported digest is insufficient.

### KIS-05D — Model revision evidence boundary (source candidate; actual attestation blocked)

- The canonical Ollama provider returns the observed model **name** in generation responses. The current protocol offers no expected-manifest compare-and-dispatch operation or executed-manifest evidence. Installed and loaded inventory reads, even if identical immediately before and after inference, cannot rule out a mutable tag change, a different loaded revision, or what actually ran. Karen's externally configured llama.cpp/LM Studio endpoints likewise do not currently provide a Karen-owned immutable execution identity. Do not infer attestation from a name, installation receipt, endpoint metadata, or a provider-invented optional response field.
- Move the existing calibration inventory comparison out of the CI script into the canonical Model Runtime inventory owner. ProviderRegistryService records read completion as well as start, tracks weak identity references to its actual bounded inventory observations (no extra inventory store), and rejects copied, foreign, stale or replaced-registration observations. Require nonoverlapping installed reads and an exact consumed structured transport receipt bracketed by completed pre-dispatch and started post-completion reads, followed by fresh loaded inventory from the same registration and destination. Same manifest produces **diagnostic inventory corroboration only**, explicitly `executed_model_revision_proven=False`. No extra network operations, model calls or consumer admission are added.
- The existing real strategy qualification harness now calls that owner instead of maintaining its own shape-only revision comparator; preserve the original CI proof requirements and add the migrated stronger regression suite to its existing cognitive gate and live-proof path triggers. The four focused controlled regression methods cover actual authenticated plan/meter, canonical engine/controlled HTTP handoff, actual receipt consumption, all prior inventory/wire substitution and freshness faults, and overlapping inventory reads. They do not certify a live provider or a model revision. Compilation and whitespace verification passed; fresh exact-head CI and independent review remain pending.
- Next prerequisite for positive admission: a supported local provider must supply an enforceable immutable target at dispatch and provider-owned evidence tied to actual execution (or an already-managed immutable worker whose load, lifetime and execution are fenced). Audit that capability before building a new adapter; do not introduce a second engine, claim installed inventory is executed revision, or promote the synthetic suite to production qualification without this proof. Semantic extraction remains unavailable. PRODUCTION_HOLD=true.

### KIS-05E — Immutable executed-revision prerequisite (blocked; not an extraction admission)

- The source audit of the current provider lifecycle found configured OpenAI-compatible Ollama, LM Studio and llama.cpp endpoints, not an existing Karen-owned immutable generative worker. The only ExpressionGateway generation engine is its existing compatible endpoint engine; the native Transformers owner and verified local checkpoint machinery serve different/specialized contracts and are not a qualified structured endpoint. An installed checkpoint receipt or externally managed model name cannot certify execution. Do not create an alternate engine or fabricate an immutable target from inventory.
- Retain KIS-05C's fail-closed policy/gateway/transport reservation and KIS-05D's diagnostic-only corroboration. The isolated local-provider prerequisite is an independently auditable immutable dispatch/load-lifetime fence and provider-owned executed-revision evidence bound to a consumed canonical completion. Once supplied, run the exact semantic extraction inventory under the existing authorization/meter. No positive qualification, synthetic inference, or consumer semantic extraction is admitted by this audit. Proceed with independent evidence and consumer retrieval work.

### KIS-06A — Exact selected-source evidence binding (source candidate)

- Audit confirmed independent public source, ranked-result and raw-crawler citation projections could disagree when rejected page content, the fetched-source cap or multiple versions of one URL were present. A discovery fallback could also display its uncleaned snippet as an invented scored passage. General crawl results previously retained the seed URL even when an admitted redirect fetched another destination.
- The canonical source record now owns its response-local identity and full exact-document SHA-256. SearchResultProcessor attaches that same digest to ranked passages; the existing public source and passage bounds are preserved. When source capacity or duplicate URLs force a choice, prioritize actual ranked document revisions. Only delivered fetched source URL + full digest pairs may produce ranked passages; mismatched, omitted and discovery-only records cannot be promoted. Every result references its selected source/evidence identity and observed evidence level. Citations derive only from delivered fetched source records and cleaned ranked excerpts or source previews, never raw crawler markup, omitted pages or detection-only snippets. These are retrieval references, not verified answer claims.
- All admitted crawl modes attribute fetched content and article persistence to the actual final destination. Discovery retains its original link with explicit `search_snippet` level, cleans the displayed snippet/title, and never exposes it as a full article or invents a lexical score. No graph relationship is promoted from such a snippet. Research coverage remains conservative about exact fetched/discovery link correspondence rather than guessing redirect associations.
- Six controlled regression methods and six directly related existing regression functions passed against the actual changed source (isolated unavailable metrics, HTML parser and unrelated integrations package initialization; controlled crawler output, no network). Compilation/whitespace checks passed. Existing Plugin CI now includes the new focused contract; fresh exact-head CI/review, authenticated browser, real acquisition, persistence and model qualification remain final-stage requirements. PRODUCTION_HOLD=true.

### KIS-06B — Bounded passage diversity and observed research coverage (source candidate)

- The existing SearchResultProcessor now splits accepted article sections into whitespace-bounded passages at the same 1,500-character limit used by response and workspace projection. Rank the delivered text rather than an undisclosed 2,500-character prefix; recover eligible long-section tails within the existing 500,000-character per-document scan and preserve the full exact-document digest. Oversized unbroken tokens are not clipped into invented matches.
- Reuse the query planner's conversational normalization. Conservative lexical scaffolding removal and short technical/numeric tokens improve matching; distinguish direct passage overlap from article title/path context. Prefer distinct term coverage before frequency score; then reserve room for distinct matching hosts and URLs before repeated passages. Host diversity is a bounded retrieval heuristic, not independent corroboration or semantic relevance. A weaker direct match on a new host may precede a stronger repeated-host passage. Context-only passages cannot displace direct matches. Keep one exact ranked revision per URL, at most 10 fetched source URLs and 12 passages; order delivered source cards by selected rank even below the source cap.
- Deep Research separately reports attempted searches, eligible links, links to fetched source records, and links to selected direct lexical passages. Exclude unscored previews, context-only ranks and discovery snippets from direct-passage linkage. Counts use exact observed URL correspondence and the original question's lexical rank, not an assertion that individual questions were answered; redirect seeds without exact correspondence remain conservative. The existing workspace diagnostic projection carries this insight; no additional inference, retrieval store, graph runtime or UI engine.
- Verification: six new controlled regression methods across General, News, Docs and Deep Research response construction; six existing KIS-06A methods and 32 directly related lexical, content cleanup and graph regression functions passed (isolated unavailable metrics, HTML parser and unrelated integration package initialization, no live crawling or model calls). The previous revision-fence regression deliberately supplies both ranked versions to independently exercise the response defense. Compilation and whitespace checks passed; the new contract joins existing Plugin CI. Final-stage exact-head CI, independent review, authenticated browser/real-provider evidence and semantic extraction qualification remain pending. PRODUCTION_HOLD=true.

### KIS-06C — Selected evidence through governed synthesis and consumer preview (source candidate)

- The canonical direct executor no longer promotes result-only rows into source records or renders orphan excerpts as attributed evidence. Source cards and non-synthesized retrieval text use selected source records; the source record's leading preview comes from its selected ranked revision where available. Provider-reported publication dates use the actual acquisition field.
- Ranked results now carry the full fetched document digest and digest of the exact delivered passage alongside response-local source/evidence IDs. The existing search evidence projection owns the bounded ranked-row join and rejects inconsistent URL/source/evidence/revision/passage receipts. The workspace retains the actual ranking basis; direct matches and article-context matches are distinct.
- ChatRuntime no longer synthesizes the first 1,000 characters of a document or a generic source preview. It uses up to four exact ranked passages (each at most 1,500 characters) in producer order from the already successful, plan-eligible search receipt, through the original ExpressionGateway and meter. Saved article references still require tenant/user/source-scoped reads; verify the returned full document digest and reconstruct the exact cleaned passage ID/content with SearchResultProcessor. Complete inline documents have the same digest and passage check. Incomplete inline records without saved references rely on the current authorized acquisition receipt, not an independently verified full document or durable read. Missing, changed, substituted or unranked evidence cannot consume a synthesis call; there is no inline fallback for denied saved references. Observation paths and semantic-extraction qualification remain separate.
- The response validator's actual accepted citation URL order determines answer citation cards, while acquired sources remain available separately. These are source-bound references, not independent semantic verification. The existing expanded source reader now displays full selected passages with direct lexical versus source-topic context labels; preserve the backend-owned basis through the existing client projection, without a new renderer or query engine. All distributed UI copies remain byte-identical.
- Focused source verification: 48 actual runtime-method/composition cases using AST isolation from unavailable SQLAlchemy/runtime imports, controlled article storage, gateway and meter; real response prompt/validator and ranker used (the existing budget regression intentionally controls prompt construction). 12 source-binding/passage coverage unittest cases and eight direct search rendering/source-boundary cases passed. Python compilation and whitespace checks passed. The two focused UI regressions are added to existing frontend coverage, but local TypeScript/Vitest dependencies are unavailable; these and full exact-head CI/review, authenticated browser, real provider/storage and merge gates remain NOT_RUN here. No deployment, live inference, unqualified semantic extraction, or unrelated test suite. PRODUCTION_HOLD=true.
