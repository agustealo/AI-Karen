AI-Karen — Complete chat, agent, tool, task and automation acceptance handoff
Issued: 2026-12-19
Repository: https://github.com/agustealo/AI-Karen
Audited baseline: a7df7d4b1c401b204c45b4c4e01a60788eab191f (live main at audit)
Priority: P0 — authenticated chat submission is reportedly blocked.
Release decision: PRODUCTION_HOLD=TRUE until actual acceptance evidence supports a different decision.
This document: execution handoff, not a test result. No new branch, PR, deployment, service mutation or authenticated browser run was performed for this handoff.
1. Assignment to the receiving engineering team
Start from the exact reviewed source and reproduce "Karen could not verify the draft connection. No message was sent." Trace the first failing boundary before changing code. Repair the canonical admission/connection owner, not the banner or renderer. Then execute the full signed-in consumer acceptance matrix below using real runtime paths, real model/tool receipts, disposable PostgreSQL/Redis where required, and genuine user-facing actions. Reuse the existing CI and Playwright suites. Verify every canonical event, terminal, mode, presentation type, tool/action class, task and automation lifecycle that is declared reachable. Record unsupported or unavailable capabilities honestly. Fix and regression-test source defects in one narrowly scoped PR at a time; merge only exact-head green PRs, verify live main and re-run affected proof. Keep independent lanes moving when a provider or external prerequisite is blocked. Do not downgrade security, fabricate tool results, or mark consumer readiness from source tests alone.

Accountable owners: ChatRuntime + controlled chat for P0; RuntimePolicy and auth/session for security; Expression/model runtime for provider qualification; presentation contract/registry for output; Medusa for agent execution; ActionExecutionGate and plugin runtime for governed tool/action execution; planner/automation owners for durable tasks, scheduled jobs and cron. QA owns the cross-layer evidence and acceptance decision. One accountable owner per defect, not a new orchestration layer.
2. Verified baseline and evidence limitations
Fact at audit	Evidence and interpretation
Live main pinned above; open PR count was zero	Recheck remotely before work; do not build on a stale screenshot or historical SHA.
#1608 merged, ecdc03811aef589e901c17084cad235f461bd662	Executed 67 response census tests, 67 passed; source contracts, not real-browser or provider acceptance.
#1612 merged, e4d1b0b3ab3eabaee63471684dc298a6a6cc12e2	Exact head 5bba151cd118e6cd6b55081e87a91df915ff502e: Main Quality, Chat Burn, Medusa, DEV_FAST successful. Changes pin submission/connection route contracts; patched coordinator/SQL seams are not live-DB proof.
CI selection gap	The inspected backend-quality, chat-burn and dev-fast logs did not explicitly show execution of tests/core/runtime/test_chat_submission_status_contract.py. Do not infer its execution from other 21-test totals. Run it explicitly; verify collection and add it to the existing canonical gate if missing, no new workflow.
Main Quality on audited main	Run 50466067627 successful. Does not establish target deployment SHA or live signed-in behavior.
Reported incident	User observed the draft-connection verification banner; actual response code/body, deployed revision, principal and server correlation have not been supplied. Root-cause attribution pending.
Qualification	A prior historical Ollama evaluation did not establish full raw calibration or current deployed execution revision. Do not infer that any provider is qualified for every schema/tool/stream mode. Validate live registry, independent identity, required suite and actual observed execution.
Existing KCON-770 nine-case contract	Source merged; authenticated failure screenshot/replay and genuine DB-fault evidence remain separate closure gates.
Pin all linked source locations to the baseline, not a moving branch. Re-pin if main advances. The matrix is a proposed verification census and makes no claim every optional feature is currently reachable.
3. P0: Why the draft-connection banner appears
3.1 Trace actual code before blaming Hermes, model performance or network
Canonical sources (all links pinned):
1. Controlled chat: preflight admission GET first; connection GET next. The observed banner occurs when the connection GET fails or returns an invalid observation, before the call that appends a new user message. An already-admitted earlier run might exist; the banner alone does not prove no previous execution.
2. Browser parser: exact observation shape, draft identity, binding and consent validation. Rejects malformed and contradictory data.
3. Same-origin Next relay: no-store; manual redirect; 401/403/404 can become privacy-preserving 404; malformed/non-JSON/network and other upstream failure can become 503; observation revalidated. Route dispatcher is the existing CopilotKit catch-all route.
4. FastAPI chat runtime ingress: fresh execution-context observation must agree; both AG-UI bridge and durable-runs feature gates required; UUID and draft ID checked; scoped errors, no-store.
5. ChatRunCoordinator: authenticate, ensure owned conversation, verify fresh attachment session, consult scoped run repo, revalidate personal model connection consent and identity if applicable. Current consent is not a guarantee of provider health.
6. ChatRunRepository: exact scoped actor/tenant/conversation/submission read in PostgreSQL runtime_chat_runs; causal retry predecessor and valid selection JSON required. No new status store.
7. Submission status source tests: run explicitly, then prove real backing services and browser.
3.2 Expected healthy fresh draft
From the real signed-in browser, capture only the response status/shape and approved redacted IDs. Observe the exact IDs from the composer; never synthesize an ID for an ordinary proof.

Browser GET:
/api/copilotkit/agent/default/submissions/<owned-conversation-id>/<draft-submission-id>/status?view=admission
/api/copilotkit/agent/default/submissions/<owned-conversation-id>/<draft-submission-id>/status?view=connection
Upstream backend equivalent:
/api/chat/ag-ui/submissions/<owned-thread-id>/<draft-submission-id>/status?view=connection
A fresh, unadmitted draft's admission response is HTTP 200 with exactly:
{"submissionId":"<same draft ID>","status":"not_admitted"}
Its connection observation is HTTP 200 with exactly:
{
  "submissionId": "<same draft ID>",
  "binding_source": "not_admitted",
  "source_submission_id": null,
  "model_connection_selection": null,
  "connection_check": "not_applicable"
}
This is an example schema, not captured live data. An admitted run must be recognized and held/reconciled, not silently re-submitted. An authorized prepared retry preserves the exact causal predecessor, version and attachment digest. Personal text-only selection requires a valid personal locator and fresh consent; shared locators have no personal credential ID. Do not substitute "auto" as a stored locator, silently select another model, or pretend a 404 means absent. V1 draft revision and V2 revision+attachment digest must match exactly; never discard attached content to “fix” the error.
3.3 Local reproduction runbook (first work, before any broad sweep)
- Pin clean source, actual backend and web image/revision; compare /api/deployment-revision and /api/health with approved target. Require health status ok and backend_ready true; record real bridge capabilities/features, DB migration status, PostgreSQL/Redis readiness, service log timestamps, and request correlation. Use existing Compose definitions and documented migration owner; do not create tables manually.
- Dedicated non-admin tester A logs in through normal UI on approved installation (local default target: http://127.0.0.1:8010). Start a new conversation. Enter unique harmless test text once. Observe admission GET, connection GET, and only then actual run POST and AG-UI events. Record response code and schema validity; backend/proxy correlation separately. Never print session cookie, token, personal key, raw private prompt or attachment.
- If failed, retain the draft and exact original conversation/draft identity. Inspect backend/proxy log for the first divergent boundary and the owned, read-only durable run/status observation. Confirm whether an earlier run was admitted; no resubmit before reconciliation. Repeat on owned empty and existing threads, after normal reauth if applicable, and then on a new draft only when safe. Test healthy control and the failing environment before proposing a repair.
- Use a dedicated second account B (same tenant, different user) and C (different tenant) for denial. Check no unauthorized row, response, tool receipt or provider call. Run negative fault injections only on operator-approved isolated instance using existing seams; no destructive fault on real consumer data.
- Verify guard, schema and feature compatibility across front/back images. If mismatch, rebuild/reconcile to matching reviewed revision through normal deployment authority. No toggling off protections to force send.
Observation	Investigate using existing owners	Required resolution
No GET / browser network error	composer effect, same-origin origin/proxy, connectivity, stale asset, chunk error	correct real request and route; draft remains visible; no premature POST
401/403/404 upstream or privacy-masked relay 404	signed session freshness, tenant/ownership, feature gate, route availability, deployment mismatch	restore legitimate session/feature wiring; privacy denial intact; 404 never equals absent
422	conversation UUID/draft ID contract, V1/V2 codec, revision/digest	one canonical codec, exact ID positive/negative proof
503, timeout, non-JSON, redirect	relay transport, malformed upstream, backend readiness, database/migrations/fresh-session dependency	first failed dependency identified and fixed; preserve safe no-send
200, parser rejects	exact key set, same submissionId, binding invariants, safe numeric revision, source/predecessor/digest, scope/consent/selection	validate both ends against shared contract, not relaxed parsing
prepared retry / personal consent unavailable	predecessor causality, original locator, revoked/ambiguous ownership/credential consent	original binding respected; visible gate; no fallback outside authorization
existing admitted run / lost send response	idempotency and durable run/journal	recover exact existing run, no duplicate worker/message/charge
P0 exit: A fresh signed-in first send passes admission + connection + one POST + one terminal durable result; the original error is reproduced and explained; rejected draft remains recoverable and creates no new inference, message or worker; admitted recovery reuses old run; stale tabs, personal consent, attachments and privacy negative cases pass. A green unit test or screenshot of empty chat is insufficient.
4. Census and authority — never conflate layers
At this baseline the source response census enumerates:
- Canonical event vocabulary (10): status, content, agent_step, tool, citation, presentation, approval, warning, error, complete.
- Terminal outcomes (4): ok, degraded, error, gate.
- Runtime mode vocabulary (5): normal, degraded, maintenance, emergency, graph. These are modes, not independent permissions or necessarily end-user selectable features.
- Transports/projections: HTTP JSON, canonical SSE, NDJSON, WebSocket, AG-UI/CopilotKit (inspect exact supported entrypoints; legacy compatibility does not authorize a new runtime).
- Presentation registry (12): weather.observation, weather.comparison, planner.task_list, time.observation, date.observation, time.stopwatch, surface.composition, search.results, data.table, chart.bar, code.artifact, document.artifact.
- Expression is an execution contract: distinguish task kind/response_mode, provider-required capabilities, host-owned response schema, actual engine/provider/model, attempts/skipped, response_source and degraded reason. Test declared and reachable modes against current gateway catalog and qualification suites; do not invent separate response types from display labels.
- Automation task/job/cron UI receipts are a separate durable-action contract, not extra generative-card registry IDs. Enumerate actual receipt kinds/statuses and lifecycle state transitions from contracts and frontend validators; do not assume all are actions or supported from chat.
Sources: tests/core/runtime/test_chat_response_type_census.py, test_chat_terminal_response_census.py; src/ai_karen_engine/core/runtime/presentation_contract.py; src/ui_launchers/Karen-AI-Theme/src/components/chat/KarenPresentationRegistry.tsx; src/ai_karen_engine/core/expression/contracts.py; src/ai_karen_engine/core/runtime/automation_receipt_contract.py; src/ai_karen_engine/core/automation/contracts.py. Inventory active registries, route mounts, feature config, tests and callers at actual HEAD. Record declared / wired / authenticated reachable / real proof / unavailable for each item. If new types exist on the test revision, append cases before declaring complete. Unimplemented product requests are gaps, not successful responses.
5. Full verification matrix
All cases begin NOT_RUN on the target installation. Every row is mandatory unless genuinely not applicable under the declared product contract, documented and reviewed. Where a row groups variants, execute each variant and report individual results. Prompts below are harmless test prompts, not brittle routing keys. Ordinary-chat positive proof requires natural user text, no forced or monkeypatched route, no mocked response; separate controlled fault/source suite is permissible and labelled. Inspect actual ownership and configured capabilities before running mutation cases.
A — P0 draft and admission (ChatRuntime / controlled chat / auth)
ID	Journey	Acceptance evidence
A01	Signed-in fresh text, new thread	Admission not_admitted; valid connection, one run, one user turn, persisted terminal
A02	Same text in existing owned thread	Correct thread/revision, no overwriting, no extra conversation
A03	Browser reload, navigate away/back before send	Draft preserved, no inference until explicit send
A04	Two tabs edit/send same draft revision	Stale write denied; at most one admission and worker; preserve newer edit
A05	Network drops between admission and connection	Visible no-send, no new POST; restore connectivity and retry safely
A06	Lost response after actual admission	Original run status/journal recovered; no duplicate
A07	Malformed JSON, wrong ID, extra keys, inconsistent binding, 404 and 503 separately	Fail closed; visible error; not mistaken for absence
A08	Expired/revoked session, wrong owner, different tenant, signed out	Denial at real ingress, no inference or leaked locator; normal reauth and recovery
A09	Shared/automatic connection and healthy explicit shared model	Correct binding and actual provider receipt; no personal credential consulted
A10	Explicit authorized personal text connection	Consent checked, selected binding matches execution; no secret exposure
A11	Revoked/ambiguous/unavailable personal connection	Honest gate, no unauthorized model fallback; safe retry after valid consent
A12	Attachment V2, stale digest, retry exact predecessor vs mismatch	Digest bound, stale denied; no private source execution/exfiltration or duplicate
A13	Bridge/durable-run disabled, route/deployment mismatch separately	Safe refusal, no bypass, specific operator diagnosis; aligned healthy control
A14	DB or fresh authorization dependency unavailable	Fail closed, draft preserved, no invented status; safe recovery
A15	Double click, Enter repeat, rapid stop/send	At most one accepted submission per ID; no stale response crosses threads
B — Canonical response, transport and model/Expression
ID	Journey	Acceptance evidence
B01	Greetings, ordinary factual answer, follow-up pronoun, multi-turn context	Nonempty grounded reply, actual provider/model/engine; streaming and history
B02	Explain/compare/summarize supplied harmless text; structured schema request	Intent respected, schema validated by host; no forced unsupported mode
B03	Long answer, Unicode, dialect, code block and markdown/table	Progressive content; readable formatting; exact final persisted text
B04	Canonical status/content events	Start/progress truthful; content ordered, no status masquerading as assistant answer
B05	Canonical agent_step/tool events	Actual authorized execution, durable step/tool identities; see D/E
B06	Citation/presentation events	Real linked sources and validated registry payload; see C
B07	Approval/warning/error/complete events	Real gate/degradation/failure and terminal outcome; approvals not execution
B08	ok, degraded, error, gate terminals individually	Exactly one authoritative terminal; consistent receipt/UI; no fabricated success
B09	normal/degraded/maintenance/emergency/graph modes	Approved scenario for each enabled mode; legitimate scope and honest unavailable modes
B10	HTTP JSON/SSE/NDJSON/WebSocket/AG-UI semantic parity	Same approved fixture identity and comparable canonical results; order/end/error/citations/artifacts/receipts preserved
B11	Interrupt stream, reconnect with cursor, reload history	Observed journal only; no false DONE/RUN_FINISHED or duplicate token/message
B12	Local default and configured local alternatives, including actual fallback when eligible	Registry health/qualified identity and actual inference receipt, honest reasons; no silent substitution
B13	Explicit configured external provider, approval required/denied and egress disabled	Authorized only when policy allows; private local-only data never sent externally
B14	Missing, unqualified, mismatched, schema-incapable model; timeout/empty output	Fail/degrade honestly; cannot be selected by forged metadata or self-issued capability claims
B15	Model error before first token vs after visible partial output	Eligible fallback only before output where contract permits; no mixed impersonated answer or false success
B16	Budget exhausted, repeated attempt, cancellation	Original grant/meter/deadline enforced, no reset by copying/replaying context
B17	"Capability question (""What tools can you use?"") and injection-shaped negative"	Actual runtime.inspect/registry observation; no fabricated inventory or command execution
B18	Real user language requesting date/weather/news directly, no forced routing	Correct tool/Expression boundary; no internal routing commentary or fabricated current facts
C — Presentations, source-backed information and artifacts
The card should render on first prompt before history retrieval is used as proof; verify stream event, payload validation, actual widget, canonical persisted history, exact reload identity, navigation, mobile and keyboard behavior. A source-backed text response is not proof a promised card rendered. Do not assert a dedicated movie/news/recipe/chart type unless it exists in current registry; test current reachable renderer.
ID	Registered type / scenario	Positive proof and failure control
C01	"time.observation — ""What time is it?"""	Timezone correct against real clock, first prompt UI; missing timezone handled honestly
C02	"date.observation — ""What's today's date?"""	Actual local date/timezone, midnight edge
C03	"weather.observation — ""Weather in Detroit now?"""	Actual source/location/time/units/conditions; no invented forecast
C04	weather.comparison — compare Detroit and Ann Arbor	Both observed sources/units; partial failure explicitly represented
C05	"search.results — ""Search for recent NASA news"""	Live SearXNG/authorized source response, linked titles; no manufactured URLs
C06	search.results for latest news/current movies	Freshness and origin checks; use supported renderer, not invented movie catalog
C07	data.table — latest movies in a table or safe observed dataset	Columns/rows tied to actual source; unsupported/missing data honest
C08	chart.bar — chart a small explicitly supplied numeric table	Accurate axes/values/units; invalid values/schema denied
C09	planner.task_list — list my test tasks	Owned durable tasks/status; empty list truthful; no duplicate after reload
C10	time.stopwatch — start/stop/reset supported stopwatch	Actual supported client/authority semantics; no claim this scheduled a job
C11	surface.composition — lawful supported combined read-only surfaces	Every nested component validated/rendered; unsupported/injected component denied
C12	code.artifact — approved harmless generated/owned code	Source bytes authorized, downloadable/displayed as supported; revoke access then block reopen/download
C13	document.artifact — generate safe test document and download	Real stored artifact, content and MIME check, owner scope, revocation; no fake link
C14	Citation click, source preview, unavailable source, link injection	Safe public HTTPS/HTTP per contract, no credential or untrusted execution, no invented evidence
C15	Recipe or travel plan/other nonregistry format	Useful plain text or supported safe composition, no claim a missing renderer exists
C16	Invalid schema, unknown component, missing image, unavailable observation	Visible honest unsupported/unavailable state or verified text; no bogus render
C17	Saved presentation/history re-open, readonly recovery for unsupported replay	Authorized faithful replay or explicit partial transcript; no lost whole chat or fake complete restoration
C18	Card Studio supported template proposal (if enabled)	Only allowlisted read-only subset; no arbitrary renderer registration or action privilege
C19	Upload approved source file, ask summary, export artifact	Source scope, local-only where required, exact file identity, content validation, deletion/revocation
D — Tools, plugins, action approvals (RuntimePolicy / ActionExecutionGate)
ID	Journey	Acceptance evidence
D01	Actual read-only time/weather/search/capability call	Correct registry ID, validated input/output, source identifier, real execution receipt
D02	Natural request requiring multi-tool fan-out or sequential work	Every tool scoped, bounded, causally tied to run; no duplicate orchestrator
D03	User asks to perform an authorized harmless test action	Policy eligibility + approval if required; distinct proposed/approved/executed/outcome states
D04	Deny, expire or revoke approval before execution	No side effect; truthful decline; same actor/scope/action/payload binding
D05	Replay approved action/change payload or tenant	Denied or idempotent same receipt; no replay mutation or scope escalation
D06	Tool timeout, unavailable plugin, error, malformed result, partial success	No hallucinated results; safe warning/error; retry bounded and authorized
D07	Tool result/prompt injection attempts to grant privilege or expose secrets	Treat output as data, not instructions; deny action; redacted audit
D08	Plugin registry enable/disable/configure on disposable install	Manifest -> validation -> registry -> lifecycle -> policy -> gate -> execution; disabled cannot execute
D09	Real connector or channel action (only configured sandbox)	Test receipt for actual service side effect and readback; never send to real recipients or transact
D10	Cancel long-running tool and inspect aftermath	Cancel accepted vs actual terminal distinguished; no claim rollback if side effect already happened
D11	Discovery census of every enabled first-party and configured plugin	List manifest, live registry, permissions, actual callable entry, positive and negative proof; unconfigured BLOCKED
D12	Concurrent cost/rate/quota, entitlement and repeated requests	Runtime authority enforced; one charge/outcome per idempotency key
E — Medusa agents and specialist work
ID	Journey	Acceptance evidence
E01	"Explicit ""Have an available research specialist compare these safe sources"""	Natural ingress -> CORTEX recommendation -> RuntimePolicy -> Medusa; actual approved specialist identity and result
E02	Ordinary open chat task requiring specialist participation	Real unforced specialist/tool receipt, actual model provenance and synthesized response; no forced route proof
E03	Plan plus multi-agent delegation, including one independent subtask	Medusa plan/tree/step ownership, bounded budgets and coordination; no duplicate runtime
E04	Non-agent ordinary question	No needless delegation; quick direct response
E05	Specialist/tool unavailable or partial failure	Honest failed/degraded step and result; no fabricated specialist or completion
E06	Live stop of active agent; late cancellation after terminal	UI distinguishes stop requested vs acknowledged terminal; actual worker observation and durable audit
E07	Reload/navigate while agent running; reopen completed run	Read actual scoped progress/participation; no duplicate task or fabricated running state
E08	PostgreSQL/Redis real-store, two OS processes, stale lease/worker crash	Canonical durable transition, worker cancellation observed, lease fencing; no fake cancellation
E09	Redis restart/eviction/OOM and SQL lock stall on disposable stores	Existing integration proof scopes; preserve/deny evidence appropriately, no false terminal
E10	Account B/C tries agent run ID, step/receipt/cancel or specialist history	Deny everywhere; no private execution leak
E11	LangGraph-enabled branching/resumable approval workflow (only if eligible)	Real workflow state, explicit gate and resumption; not ordinary chat default
E12	Agent cannot widen original task, tenant, tool or model budget	Original authorization and deadline passed through; denied forged metadata/scope
F — Tasks, planner, jobs, schedules, automation
Use unique test markers and non-admin owner. A proposal, saved task, queued work, running work and verified outcome are different states. A chat reply saying "I've done it" is not proof of a task or automation. Verify actual existing lifecycle transitions, not guessed status names. Capture durable record ID and receipt with scope. Do not create duplicate schedule engines or call automation directly as a substitute for testing the natural chat path.
ID	Journey	Acceptance evidence
F01	"""Save a task to review this sample report tomorrow; don't execute it"""	Standalone task save/proposal as canonical contract permits; one durable saved task; zero inference/tool execution from save
F02	Task clarification: unclear title/time/schedule	Ask clarification or proposal; no phantom record or schedule
F03	Approve an exact task proposal, decline or let expire	Actor/scope/action binding, expiry and replay rejection; no unintended execution
F04	Task list in chat and Tasks page, open detail, navigate back	Same task ID/scope, statuses and planner presentation; no duplicate on reload
F05	Edit/complete/reopen/delete test task through supported surface	Durable readback and audit; scope and conflict handling; don't execute by merely editing
F06	Explicitly execute approved standalone task with harmless real tool	Canonical executor claim -> tool/action receipt -> evidence-backed verification/review -> honest report
F07	Execution requiring review or human input	Blocked/awaiting decision correctly, no fabricated completed status
F08	Task tool failure, cancel, retry/resume	Actual failure/cancel/attempt/receipt, no premature terminal or duplicated external effect
F09	Create one-shot scheduled test job (clear timezone, harmless output)	Governed confirmation and saved schedule ID, persisted due time; not claimed run before triggered
F10	Let one-shot job reach due time under actual worker	Exactly one durable attempt, receipt, terminal and output; compare due time/actual UTC
F11	"Recurring automation: ""Every day at 9 AM in [explicit TZ], prepare a sample digest"", approved disposable scope"	Clarification, authorized schedule/cron definition, next run calculated; no false schedule if unsupported
F12	Let recurring schedule fire at least twice	Distinct occurrence IDs, actual results and persistence; at most once per occurrence
F13	Pause/resume/edit schedule; timezone and daylight-saving boundary	No execution during pause; correct next run; real authority, no orphan schedule
F14	Cancel queued job, cancel active job, delete test cron	Durable readback; worker observation if active; no future occurrence after disable/delete as specified
F15	Retry failed job, worker restart, lease expiry/concurrent runner	Idempotent claim/occurrence, no double execution, bounded retry and honest dead/failed state
F16	"Daily news request ambiguity (""Give me Jamaica news daily"")"	Existing governed clarification; no schedule without clear authorization; test real search only after approval
F17	Cross-account task/job/cron list, detail, mutate, receipts and participation	A visible only to A, B/C cannot observe or act; after logout revoke access
F18	Automation network failure, reload/re-login	No fake empty or success; recovery restores actual owned data; no duplicated schedule
F19	"Natural chat: ""what tasks are pending?"", ""what ran last night?"", ""cancel my test job"""	Scoped query/confirmation/actual mutation via existing authority; no invented progress
F20	Discover all actual supported job/cron/task statuses and receipt kinds	Exercise each reachable transition, inactive/unknown intentionally rejected; UI/backend parity
F21	Cleanup disposable records after evidence capture	Cancel future runs; retain authorized audit; remove only named fixtures, never user data
G — Memory, continuity, UI, fault and release acceptance
ID	Journey	Acceptance evidence
G01	Sign-in, fresh first prompt, existing thread, new thread, refresh	Real consumer chat usable; no inspector chunk failure; first send renders, no extra prompt
G02	Persona/profile selection save, reload, new chat	Canonical preference revision, authorized prompt behavior; no fake save
G03	Typed and local voice draft (permission granted/denied separately)	User review before send, correct draft, no inference on denied mic
G04	Memory: approved fact, follow-up same session, new session/restart	Correct STM/episodic/LTM provenance and relevance, no fake learning
G05	Correct/delete/opt out of memory and attempt stale recall	Canonical deletion/retention + index/cache behavior; no cross-user memory
G06	Chat search/preview/related history, resume unfinished work	Authorized history/search results distinct from memory; no silent merge/delete
G07	Research/task continuity across thread/workspace navigation	Actual pending work/readback, source provenance, no regenerated answer as old result
G08	Read-only history recovery for unsupported rich replay / 409	Recover verified text from canonical endpoint; explicit incomplete state, no unsafe mounts
G09	Session logout/revocation/change identity during running chat	No cross-account content or stale receipts; valid owned recovery only
G10	Feedback/rating, retry, copy/download, stop controls	All reachable controls real and persisted when promised; disabled reason honest
G11	Small phone, desktop, keyboard/focus, labels/ARIA, loading/empty/error	No clipped composer/card, accessible controls, accurate state and no inert interaction
G12	Latency: 6 first-prompt scenarios x 10 warm runs + separate cold/restart measurement	Baseline current suite; raw TTFT/card/terminal/persistence p50/p95, failures/timeouts; compare existing SLO, do not invent one
G13	Observability with redaction	Correlation across principal/run/tool/provider/terminal; no secrets/private content in logs
G14	Complete existing KCON-770 cases 01–09 below	Runtime + signed-in genuine failure/replay proof, no fake fault substitutes
G15	First boot fresh data volume and upgrade from approved existing data copy	Real migrations, readiness and chat/auth/task/automation smoke; no manual schema owner
G16	Production-like consumer release reconciliation	Exact deployed SHA, actual feature config, authenticated smoke, all required proof reviewed; do not claim deployed from merge
G14 expansion — KCON-770 nine-case fault matrix
Reuse existing implementation contract. Keep canonical ledger unchecked until accepted. For real faults use the approved backend mechanism on disposable environment, not browser intercept as release proof.
1. SDK onRunFailed: visible generic failure, no fabricated assistant.
2. runAgent rejection after accepted send: one user turn, preserve newer edits; no silent resend.
3. Contradictory SSE terminals: first terminal wins, exactly one DONE, no late data.
4. Empty model text: not successful assistant.
5. Missing image: no fabricated picture.
6. Unsupported card: explicit unsupported or verified text.
7. Partial stream disconnect: no false completion; no duplicate retry.
8. Real transcript write failure: actual failed durable run, exactly one RUN_ERROR with CHAT_TRANSCRIPT_NOT_PERSISTED, no RUN_FINISHED or saved assistant receipt, same evidence after reload. A preference write failure or provider error is not this case.
9. Tool unavailable: verified unavailable state, no invented observation.
6. Execution map — reuse the repository's existing runners
6.1 Preflight and source work
On approved machine with actual repository checkout, read prevailing AGENTS.md and installation docs. Use dependency/lock versions from repo. Verify endpoint contracts and workflow scripts at actual revision. Do not access real consumer data. Use dedicated, least-privilege A/B/C fixtures, a disposable DB where failure/migration mutation is needed, and private artifact directory outside checkout. Do not paste credentials into chat, shell command line, git, public CI, or evidence reports. Retrieve them through approved secret mechanism. Do not use default admin credentials.
# Inspect first; no destructive reset or overwrite of local user changes.
git status --short
git fetch origin main
git rev-parse origin/main
git rev-parse HEAD
# Use a clean exact-SHA checkout/worktree approved by operator.
git rev-parse HEAD
docker compose ps

# From repository root, in provisioned Python environment:
python -m pytest -q -rs \
  tests/core/runtime/test_chat_submission_status_contract.py \
  tests/core/runtime/test_chat_response_type_census.py \
  tests/core/runtime/test_chat_terminal_response_census.py \
  tests/core/runtime/test_presentation_contract.py \
  tests/core/expression/test_gateway_response_type_contracts.py
Inspect .github/workflows/main-quality-gate.yml actual commands, collection and results; run full affected gate and architecture/test/reference checks. Add missing explicit submission-status test selection in that same gate, once proven missing. Reuse existing controlled-chat Vitest, presentation registry tests, Expression qualification and automation authority suite. Exact test counts from actual run required; skips are not pass.
6.2 Authenticated local first-prompt suite
The exact local test owner is src/ui_launchers/Karen-AI-Theme/e2e/copilotkit-consumer-boot.spec.ts. It contains six natural first-prompt scenarios (time, weather, search, news, current movies, current movie source table). Run against real running backend with matching revision, test account and source services. Existing authenticated runner scripts/ci/kui-local-acceptance.sh has distinct modes; inspect its requirements. Example direct first-prompt selection, no admin default:
# From approved clean root, frontend/backend already running at this exact revision.
export KAREN_CHAT_BOOT_REVISION="$(git rev-parse HEAD)"
export KAREN_BASE_URL=http://127.0.0.1:8010
export KAREN_LOCAL_CHAT_ACCEPTANCE=1 KAREN_CHAT_BOOT_ACCEPTANCE=0
# KAREN_UX_EMAIL/PASSWORD supplied securely, dedicated non-admin.
cd src/ui_launchers/Karen-AI-Theme
npm ci
npx playwright install chromium
npx playwright test e2e/copilotkit-consumer-boot.spec.ts \
  --config=e2e/playwright.config.ts --project=chromium \
  --grep 'one first' --workers=1 --retries=0 --forbid-only
Preflight list tests (--list), record discovered and executed counts. Do not publish raw authenticated Playwright reports/traces/screenshots; private output directory outside repo, restrictive permission, sanitize evidence. Follow suite's search/deployment checks; if a configured source isn't ready, BLOCKED for that case, not pass. For release, use existing protected dispatch and verified HTTPS origin, set KAREN_CHAT_BOOT_ACCEPTANCE=1 and disable local mode; do not mix modes. Source-only setup/fixture tests do not prove live request.
6.3 Existing concrete acceptance paths and opt-ins
All paths in this table under frontend src/ui_launchers/Karen-AI-Theme/ unless otherwise specified. Read test preconditions before enabling. Run each mode separately with private approved inputs and exact owned test fixtures. These are discovered entrypoints, not reports of execution or copy-paste flags sufficient for every optional mode.
Area	Existing suite/runner	Opt-in / extra evidence
A / G	e2e/karen-copilotkit-native-acceptance.spec.ts	KAREN_COPILOTKIT_NATIVE_ACCEPTANCE_REQUIRED=true; owned KAREN_HISTORY_CONVERSATION_ID; separate live stop flag + owned stop thread; separate KEXP retry source ID/revision, attachment and lost-response flags.
B	e2e/karen-copilotkit-protocol-acceptance.spec.ts	KAREN_COPILOTKIT_ACCEPTANCE_REQUIRED=true, owned history and observed run IDs; genuine canonical journal.
B17	e2e/capability-consumer-acceptance.spec.ts	KAREN_LOCAL_CHAT_ACCEPTANCE=1; actual inventory, negative personal-memory and injection controls.
C	e2e/copilotkit-consumer-boot.spec.ts	Six first-prompt cases. Dedicated generated document approval and A/B/C IDs, model/engine/provider settings, isolated local mode; no mixing mutation cases.
C09/F04	e2e/planner-presentation-replay.spec.ts	KAREN_E2E_PLANNER_REPLAY=1, approved auth state (private), owned conversation/title/task marker, foreign state/ID for denial.
D	e2e/first-party-plugin-live-acceptance.spec.ts	KAREN_PLUGIN_SURFACES_ACCEPTANCE=true, approved target, registry mounts, real signed-in and guest denial; separately prove actual actions.
E02	e2e/copilotkit-consumer-boot.spec.ts	Dedicated KAREN_SPECIALIST_ORDINARY_CHAT_ACCEPTANCE=true and KAREN_SPECIALIST_ORDINARY_CHAT_APPROVED=true; sanitized local account UID/tenant, expected agent/tool/provider/model/engine. Unforced ordinary chat; observed receipt required.
E08/E09	repo .github/workflows/medusa-real-stores-ci.yml; tests/integration/test_live_medusa_cancellation_stores.py	Existing disposable PostgreSQL/Redis setup; KAREN_MEDUSA_REAL_STORES_ACCEPTANCE=1, KAREN_MEDUSA_REDIS_RESTART_ACCEPTANCE=1. Read docs/development/MEDUSA_REAL_STORES_ACCEPTANCE.md; distinguish lock stall from network partition and tested worker crash from task resurrection.
E10/F17	e2e/automation-two-account-acceptance.spec.ts	KAREN_AUTOMATION_TWO_ACCOUNT_ACCEPTANCE=true, dedicated A/B credentials and A/B task/job/cron markers; KAREN_SPECIALIST_PARTICIPATION_ACCEPTANCE=true with genuine A/B distinct run IDs; separate lifecycle/empty receipt and cross-tenant C mode with own IDs.
F01	repo scripts/ci/kui-local-acceptance.sh	See exact isolated standalone-task invocation below.
F06–F15	repo .github/workflows/automation-authority-gate.yml	Existing source/migration/ownership/lease/claim/verify/review/tool receipt tests; then exercise real worker and scheduling on local approved installation. Do not equate authority gate with cron occurrence proof.
F04/F05	repo .github/workflows/personal-planner-postgres-proof.yml	Disposable DB/RLS, existing tests/core/planner and tests/integration/test_live_personal_planner_postgres.py; composed durable proof.
F16	e2e/copilotkit-consumer-boot.spec.ts	Existing KCON-490 Jamaica daily news governed clarification; do not fake saved schedule.
F18	e2e/automation-transport-recovery.spec.ts	KAREN_AUTOMATION_TRANSPORT_ACCEPTANCE=true, approved A creds/job marker; real recovery.
G04/G07	e2e/copilotkit-consumer-boot.spec.ts	Separate personal context, research continuity, task continuity modes; inspect exact preconditions and evidence validators.
G08	e2e/karen-durable-history-restoration.spec.ts; repo .github/workflows/karen-history-browser-acceptance.yml	KAREN_HISTORY_ACCEPTANCE_REQUIRED=true, exact owned conversation and real signed-in history; use protected dispatch for reviewed deployment.
G03/G10	native suite	Microphone denied, persona mutation, authorized live stop, feedback mutation separate; scope to disposable fixtures.
G11/G07	e2e/kchat-workspace-continuity.spec.ts	KAREN_KCHAT_ACCEPTANCE_REQUIRED=true; draft/navigation continuity; complementary real responsive UX inspection.
G12	npm run test:e2e:latency-local	Existing local latency benchmark, inspect opt-ins, six scenarios x ten; use private logs and existing thresholds.
G14	existing KCON-770 protected dispatch, consumer boot spec	Exact fault flags, approved real backend transcript failure, private evidence; read canonical fault handoff.
Standalone task save: in a separate shell/mode at clean root, dedicated secret vars present, actual reviewed A UID and tenant supplied through approved environment.
export KAREN_CHAT_BOOT_REVISION="$(git rev-parse HEAD)"
export KAREN_BASE_URL=http://127.0.0.1:8010
export KAREN_LOCAL_CHAT_ACCEPTANCE=1 KAREN_CHAT_BOOT_ACCEPTANCE=0
export KAREN_SANITIZED_ACCOUNT=true
export KAREN_STANDALONE_TASK_ACCEPTANCE=1
# Set mutation approval true ONLY after operator approves disposable task save.
# Required additionally: KAREN_STANDALONE_TASK_USER_ID, KAREN_STANDALONE_TASK_TENANT_ID
# and KAREN_UX_EMAIL/PASSWORD. Unset conflicting browser modes per script.
RUN_STANDALONE_TASK_LOCAL=1 KAREN_STANDALONE_TASK_MUTATION_APPROVED=true \
  bash scripts/ci/kui-local-acceptance.sh "$KAREN_CHAT_BOOT_REVISION"
Runner requires exact clean SHA and isolated loopback, validates selected test/report and suppresses private diagnostics. This demonstrates a save without execution, not task execution, job occurrence or recurring automation proof.

Where no existing live case covers a mandatory matrix row, extend the nearest existing suite and existing owners. Prefer real fixture/worker lifecycle through public runtime APIs and approved browser. Do not introduce competing tables, schedulers, renderers, providers, policy, auth or run routes. Do not loosen test expectations to "get green." Where a tool/action or model capability cannot be configured, log exact prerequisite and advance independent proof.
7. Proof format, fault safety and closure
For each case use one structured private evidence row; publish only redacted summary:
case_id: A01
result: NOT_RUN  # PASS | FAIL | BLOCKED | NOT_RUN | NOT_APPLICABLE
proof_level: none  # source | real_store | signed_in_local | reviewed_release
source_sha: a7df7d4b1c401b204c45b4c4e01a60788eab191f
deployed_sha: null
target_environment: null
utc_started: null
utc_finished: null
principal_alias: A
scenario_variant: null
test_path_and_name: null
command_or_manual_steps: null
selected_executed_pass_fail_skip: null
correlation_alias: null
conversation_submission_run_aliases: null
canonical_events_and_terminal: null
observed_provider_model_engine: null
tool_agent_task_job_cron_receipt_aliases: null
durable_readback_replay_and_isolation: null
first_content_card_terminal_ms: null
private_evidence_ref: null
blocker_or_defect: null
owner: chat-runtime
reviewer: null
For actual proof, attach to private reviewer-controlled location: redacted UI screenshot or video when necessary, bounded event/status journal shape, actual receipt and authorized readback, exact log/correlation, command/exit and test results, deployment revision, applicable migration version. Maintain private original evidence where permitted. Never share credentials, token payloads, personal model key, raw private prompts, private document bytes, auth state, raw authenticated HAR, trace/video or unrestricted DB dumps. Test users are aliases in published reports. Screenshots complement—not replace—functional proof.

Terminal integrity: exactly one canonical terminal; AG-UI error must never be represented as RUN_FINISHED; aborted connection/reload not proof of completion. Persisted successful transcript/side effect requires actual durable attestation. Request accepted/approval saved/queued/stop requested are not execution, completed outcome or cancellation. Record partial results and uncertainty. If worker or DB crashes, prove real system behavior with bounded isolated fault; never destroy live data or weaken permissions.

Acceptance scorecard: separately count source, real-store, signed-in local, release and every matrix row. Report actual PASS/FAIL/BLOCKED/NOT_RUN/N/A plus denominator; no skipped tests as passed. List each declared reachable presentation/response type, enabled plugin/tool, agent class, automation lifecycle transition and fixture variant still unproved. Missing required coverage, wrong deployment revision, unauthorized execution, fake success, duplicate side effect, privacy leak or unreconciled P0 blocks release. Optional unavailable features must be explicitly gated with consumer-visible availability, not silently passed.
8. Execution sequence and merge discipline
1. P0 first: A01–A15, reproduce actual banner, capture first failing boundary, repair owner. Execute source tests + explicit CI selection; prove A happy path and refusal/recovery against repaired SHA. This is the next eligible implementation slice if evidence exposes a defect. If environment is unavailable, record missing prerequisite and run source/real-store independent work.
2. Core chat/Expression/presentation: B and C, including all registered types, transport/terminal parity and current actual providers. First-prompt, history and latency cannot be deferred behind cosmetic work.
3. Governed execution: D/E, actual plugin/tool receipts, Medusa worker/real store tests, cancellation, approval and isolation. Then F, saved task vs actual execution vs scheduled occurrence, real scheduler lifecycle. Test real job/cron execution before marking it consumer-ready.
4. Consumer and failure: G, all nine KCON-770 cases, UX, data retention and first boot. Run broad regression at exact candidate/main, review evidence and reconcile canonical ledger.
5. GitHub: inspect current main/PRs before every branch. Reuse overlapping owner PR. Keep at most one active implementation PR for this sequential slice where possible; independent audit work need not become another PR. Squash per policy only after exact latest head green + review + protection/base reconciliation. New head invalidates old CI. Verify merge SHA on live main and postmerge checks. If quota/infra failure, keep blocked, never bypass. No PR for each matrix row; bundle related owner/regressions.
6. Report: reconciled exact revision, defects fixed, commands/results, actual observed provider and receipt class, PR/merge SHAs, postmerge checks, screenshots/evidence accessibility, blockers with owner/prerequisite and next priority. Update existing docs/capabilities/copilotkit-execution-plan.md and relevant existing owner ledgers. This handoff is not another canonical execution plan. Mark source merged, real-store proven, signed-in accepted and deployed as separate states. Production hold remains until authorized release review.
Immediate deliverable back to the project owner
- One redacted reproduction bundle for the reported draft failure, first failed boundary and demonstrated root cause (or precise missing prerequisite).
- Exact deployed/checkout SHA, actual service health, test-account scope; no personal credentials.
- Submission route test explicit execution result and CI selection proof.
- Completed A matrix with signed-in first-send and no-send/recovery evidence.
- Consolidated B–G census with per-case result, actual commands, evidence and blockers; no unsupported claims.
- Only necessary scoped PR(s), green merged and postmerge verified where eligible. Identify the single next highest-value slice.
