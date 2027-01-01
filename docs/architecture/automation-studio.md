# Automation Studio · Jobs

## First pass · 2026-12-23 · source candidate

Baseline 7d65f66eb. Start with a reusable saved task. Choose an ordered sequence when several tasks must run together. Save a manual job before attaching a schedule. Inspect the saved definition separately from run evidence.

JobsPage reads /api/tasks/ and /api/automation/stats/ under its current principal. JobWorkflowCanvas edits task references, optional instructions and conditions. api_routes/automation/jobs.py accepts the definition. services/job_service.py resolves owned tasks and agents, enforces unattended eligibility, selects the branch, overlays nonblank instructions and invokes execute_task_definition. services/automation/job_conditions.py rejects missing evidence. Only a required boolean on an earlier unconditional step can drive a branch. A sequence alone does not bind the preceding answer to the next prompt.

The editor previously copied primary defaults into an override shared by both branches. New steps inherit each selected task's instructions. Existing overrides stay untouched because intent cannot be reconstructed. Inspect older conditional jobs before reuse. Preview receives effective primary instructions, so it cannot establish override provenance.

## Product scope and proof

| User decision | Present surface | Next required evidence |
| --- | --- | --- |
| What runs and who performs it? | Saved task library, agent and defaults, explicit reset | Signed-in save, reload and runtime inspection of both routes |
| Which route runs? | Qualified boolean source, named alternate and blocking guidance | True, false and missing output against the local runtime |
| How does a report consume research? | No general data binding in JobTask | Typed source/output selectors with owner validation, size limits and provenance through execution |
| Which model and persona? | Task determines agent. JobTask has no model or persona selector | Trace existing registries and policy through the task executor before adding eligible overrides |
| Can someone approve or receive the report? | Review-required tasks excluded from unattended jobs | Durable pause, scoped approval, resume, authorized channel destination and duplicate-safe delivery receipts |

Next acceptance journey is a Jamaica briefing. Prove sourced retrieval, explicit transfer of citations into a summary and a verified report before adding delivery. Never treat successful step order as proof of data transfer. Keep drafts, scheduling, authorization and delivery separate. No additional graph executor or registry introduced.

## Portable job templates · 2026-12-23 · karen.job-template.v1

Baseline d77c28945. A job template is a redistributable JSON artifact, not a persisted entity: the job row stays the only authority, and a template carries the orchestration plus provenance and nothing else. The n8n portable-workflow model is borrowed with its documented boundary made explicit: identity, tenancy, credentials and execution state never travel.

services/automation/job_templates.py owns the contract. Export (JobService.export_job_template) reads the raw owned record, resolves each step's task and alternate into task-library names, fails closed on unresolvable references, and constructs the document from an explicit allowlist — it never copies or filters the stored record, so tenant ids, user ids, job ids, revisions, statuses and execution evidence cannot leak by construction. Import (JobService.import_job_template) validates the raw document with a secret-shaped key guard before schema parsing, a closed schema (unknown fields rejected), an explicit version gate and bounded sizes, then renders the canonical create_job payload. Every create-time gate (RBAC, owned-task resolution, unattended eligibility, verification contracts, condition qualification) applies to template imports unchanged. Importing creates a manual, never-scheduled, never-executed job. Template steps reference saved Task Definitions by name; the importing workspace resolves them against its own library through an explicit task_map, mirroring n8n's reference-only dependency policy with local connections.

api_routes/automation/jobs.py adds GET /automation/jobs/{job_id}/template (owner-scoped export) and POST /automation/jobs/import-template (typed 400 codes for invalid, unsupported version, unsafe content and unresolved references; acceptance and authorization failures pass through unchanged). JobsPage adds an owner-scoped Export template download that verifies the returned document before saving it, and an Import template dialog that inspects the pasted or loaded document, presents the steps and conditions, collects the task mapping with exact-name defaults, blocks creation until every reference is mapped, and reports typed backend rejections without closing. Redistribution is file exchange; no template store, registry or execution path was added.

Proof for this slice: 268 backend automation tests including 22 new template contracts (export allowlist and leak assertions, fail-closed export, version/kind/schema/secret-key rejection, gates passthrough, round trip) and 8 new HTTP admission tests; 2088 frontend tests including 6 new portability tests; TypeScript clean. Live browser import/export acceptance remains outstanding with the rest of the consumer journey; PRODUCTION_HOLD unchanged.


## Typed input bindings & receipts · 2026-12-24 · KAS-02D (#1670)

Merged on `main` (`19e69540efcc5679` — squash of PR `#1670`, final PR head `5998fded8440`). `JobDefinitionResponse` now surfaces `last_results: List[JobStepResultResponse]` (per-step `accepted`, `success`, `status`, `response`, `degraded`/`degradation_reason`, `actual_provider`/`actual_model`, bounded `sources`, `machine_verification`, and `input_bindings` receipts with hashes/sizes only — raw bound values never persist). `JobWorkflowCanvas.tsx` exposes typed step inputs from earlier unconditional steps, contract-declared structured path selection, advisory validation mirroring `job_bindings.py`, and fail-closed reorder/duplicate/removal protection. `JobsPage.tsx` saves step `inputs`, shows bindings read-only in workflow preview, and renders the last run record with explicit separation between runtime completion and deliverable acceptance.

### Reconciled portability, security & runtime risks
- **Portable template V1 (`karen.job-template.v1`):** `services/automation/job_templates.py` does not represent typed input bindings yet; exporting bound jobs is refused fail-closed until `KAS-02E` (`karen.job-template.v2`).
- **Template secret guard limitation:** key-name scanning does not inspect free-text instruction/description values; redistribution requires an export preview and sensitive-content warnings before sharing.
- **Provider persistence risk:** shared provider enablement can be lost across API container recreation (tracked separately from KAS UI work).
- **Consumer qualification:** ordinary-user (non-super-admin) signed-in browser acceptance for `KAS-02D` remains `NOT_RUN`. `PRODUCTION_HOLD = true`.

## KAS-UX-03B1 · Authenticated editor and draft integrity · source candidate

Baseline `7a2706893ee6c79b814f2e45f31446ce12480d58` (KAS-UX-03 merged). Before rearranging the studio layout, bind the workspace's entire React lifecycle to the canonical API tenant/user/authentication-revision witness. An invalidated or changed witness unmounts old private state; scoped reads, writes and receipts cannot be re-bound to another session. Saved editor mutation uses the existing revision-bound PUT, a synchronous in-flight lock, selected-editor generation and scope checks on success, failure and cleanup. The same lock prevents competing editor navigation and edits while a write/reload/delete is pending. A provider's unavailable/foreign-tenant catalog does not grant saved-workflow edit eligibility through defaults.

Only dirty saved drafts require confirmation when intentionally switching definitions or reloading a conflict. The separate new-workflow draft remains intact while browsing saved definitions; both are session-local and cleared on identity transitions. Browser document exit warns only for unsaved/pending editor work. Conflict/uncertain save retains the draft and blocks retry until an explicit scoped GET of the same definition returns valid readback; failed or cancelled reload retains the draft. Import, export, creation, deletion and owned reads reuse the original workspace scope; no new store, scheduler, runtime, API or migration.

Proof on the candidate: five directly affected frontend files / 60 Vitest cases passed (14 added); the five selected negative regressions failed on the original JobsPage at the baseline and passed on the candidate. Typecheck, forbid-mocks, changed-file ESLint and diff whitespace passed. Standalone execution of the existing source assertions: jobs backend execution/chain contract passes on both revisions; the older joint Tasks/Jobs source-string contract fails at the identical pre-existing TasksPage assertion (`principalRef.current !== owner`) on base and candidate. Pytest itself unavailable; no assertion or CI gate changed. Exact-head CI and independent owner review pending.

Local authenticated browser acceptance, browser document-exit confirmation behavior, SPA-wide route-change draft recovery, five-viewport layout and runtime execution remain NOT_RUN. There is no new durable draft store; save completion after session change is unknown to the new workspace and backend authority is unchanged. KAS-UX-03B2 follows with dedicated browse/edit modes, container-driven layout, integrated library/inspector, unified toolbar and responsive panels. KAS-EXT-02B remains independent. PRODUCTION_HOLD = true.

## Pluggable Automation Systems & Studio Roadmap · 2026-12-24 · KAS-EXT / KAS-UX

Karen's native Task Management and Jobs services are transitioning to first-party extension providers behind versioned, provider-independent contracts (`src/ai_karen_engine/extensions/automation/contracts.py` and `ExtensionCapabilities.{task_provider,workflow_provider}`), reusing `PluginKernel` and `ExtensionCoreManager` without introducing a parallel plugin manager, registry, scheduler, or execution gate.

| Slice | Responsibility | Status |
| --- | --- | --- |
| **KAS-EXT-01** | Audit extension architecture & establish automation provider contracts | Merged (`#1684`) |
| **KAS-EXT-02** | Expose native Tasks and Jobs through first-party extension adapters | Merged (`#1685`, `c2702072`) |
| **KAS-UX-01** | Provider-independent Automation Studio workspace transformation | Merged (`#1686`, `98ee9004`) |
| **KAS-UX-02** | Editable saved workflow lifecycle & revision protection | Merged (`#1687`, `c5409f45`) |
| **KAS-UX-03** | Single spatial canvas and truthful ordered-sequence projection | Merged (`#1688`, `7a270689`; final head `ffa69090`); browser/pixel acceptance NOT_RUN |
| **KAS-UX-03B** | JobsPage layout completion (dedicated browse/edit modes, unified toolbar, panels, responsive drawers) | `KAS-UX-03B1` merged (`#1690`, `954a0fb9`); `KAS-UX-03B2` merged (`#1699`, `85e08290`); `KAS-UX-03B3` merged (#1706, `8f1b427c`; explicit refresh convergence); local browser proof outstanding |
| **KAS-EXT-02B** | Durable PostgreSQL provider selection & ownership resolution | Merged (#1702, `4cd128ed`; migrations 96 + 97; local acceptance not established by this audit) |
| **KAS-02E** | Portable workflow template V2 (provider-neutral + typed bindings) | KAS-02E1 merged (#1707, `4ea8f2f6`); KAS-02E2 merged (#1708, `a26bb2b0`) |
| **KAS-03** | Registry-backed capability discovery | KAS-03A merged (#1709, `1bda7b0d`); KAS-03B normalized workflow convergence pending; registry-backed palette pending |
| **KAS-04** | Extension-contributed configuration inspectors | Pending |
| **KAS-05** | Governed graph composition | Pending |
| **KAS-06** | Specialized capability integrations (approval, channels, tools) | Pending |
| **KAS-EXT-03** | Qualify a second real, locally hosted automation provider | Pending |
| **KAS-07** | Normalized execution monitoring | Pending |
| **KAS-08** | Provider-independent conversational composition | Pending |
| **KAS-09** | Multi-provider consumer acceptance (`PRODUCTION_HOLD` unchanged) | Pending |

### Recorded KAS-EXT-02B durability & native-route convergence
- `PostgresAutomationSelectionRepository` (`src/ai_karen_engine/extensions/automation/selection_repository.py`) persists tenant provider selections (`public.automation_provider_selections`), atomic revisioned audit records (`public.automation_provider_selection_audit`), and resource ownership (`public.automation_resource_ownership`) under RLS (`app.current_tenant_id`).
- Unpersisted workspace defaults return `revision=0`; persisted selections start at `revision=1` and increment under CAS (`expected_revision`) with HTTP `409` on mismatch. Even if the caller omits its revision, the gateway passes the revision it actually read to the durable repository; the repository requires that revision, preventing partial updates from silently clobbering one another.
- Extension eligibility requires `enabled`, `status in {"active", "ready"}`, `health_ok is True`, and a registered adapter; native providers (`karen-tasks`, `karen-jobs`) are enabled by default but replaceable rather than permanently mandatory.
- **Native ownership:** Migration `20261228010000_97_automation_native_resource_ownership.sql` backfills only authoritative native task/job/schedule rows and installs invoker triggers that pin ownership in the native insert transaction, including legacy bundles and chat-created schedules. Contradictions abort rather than reassign. The resolver rejects missing ownership, unavailable connections, and mismatched installation/connection identities instead of falling back to the workspace default. Ownership metadata is not an authorization grant; native ingress and existing owner-scoped services remain the execution authority. No external dispatcher or second live provider is qualified; provider-switching UI remains withheld until `KAS-EXT-03`. Local migration/backfill, native creation, restart, authenticated journey and RLS proof are pending; see [local acceptance](../handoff/KAS_EXT_02B_1702_LOCAL_ACCEPTANCE.md).

### KAS-UX-03 merge reconciliation · PR #1688

- Squash merge `7a2706893ee6c79b814f2e45f31446ce12480d58`, final PR head `ffa690900b1038afe051d1b270a2aa16e96c30c3`. The local remediation SHA `13cab566f` was not pushed as that commit; [the application receipt](https://github.com/agustealo/AI-Karen/pull/1688#issuecomment-8084862151) records equivalent content applied via the connector. All four recorded blob hashes were verified at the squash revision.
- The spatial projection now preserves sequential control flow through conditional slots, displays both conditional outcomes, distinguishes decision and typed-binding dependencies, removes static edge animation and the conflicting inline height, and uses non-interactive ports. The existing ordered JobService remains the runtime authority.
- Exact-head [DEV_FAST](https://github.com/agustealo/AI-Karen/actions/runs/51840189490) and [Main Quality](https://github.com/agustealo/AI-Karen/actions/runs/51840189392) succeeded; [post-merge Main Quality](https://github.com/agustealo/AI-Karen/actions/runs/51846271254) succeeded. The application receipt reports 177 files / 2,174 passing Vitest cases (2,162 base + 12 new), clean typecheck and forbid-mocks. This reconciliation did not rerun tests or obtain a separate review submission for #1688.
- KAS-UX-03B remains the workspace completion slice, including container-driven sizing, browse/edit separation, unified toolbar, responsive panels and execution drawer. KAS-EXT-02B remains the durable provider selection and ownership slice. Neither is implemented by #1688. Live authenticated browser, real node measurement and five-viewport pixel acceptance remain NOT_RUN. `PRODUCTION_HOLD = true`.

## KAS-UX-03B3 · Explicit workspace refresh convergence · source candidate

Base `6deaf9c5690c044eee99bd5d8be71a44237c1396` (2026-12-29). #1699 merged as `85e08290c4a4638872e4186a003775c0b713bf0a`, #1702 as `4cd128ed9f755a7461d83c8a0340588f66d08952`, and cron outcome integrity #1705 as the base SHA. Merged source and local acceptance are distinct.

The previous Refresh action was available only in the library and required reopening the selected workflow to adopt status, revision or last-results changes. Focus Studio hid it altogether. An open draft could still offer Save after a failed list read or when the refreshed list no longer contained its workflow. The backend CAS remains intact. This slice moves Refresh to the shared toolbar and uses one principal-scoped list read. The open editor is locked while that read is pending and the original editor generation and identity are checked before adopting its result. A clean editor takes the fresh snapshot; a dirty editor retains its fields, updates observations only when the definition matches, and requires explicit same-ID reload on conflict, uncertain readback or missing record. An earlier conflict cannot be silently cleared by a list read. The drawer identifies retained evidence as the last verified execution when a conflict exists. No new storage, APIs, provider dispatch, runtime or scheduler.

Evidence: six selected regressions failed on the prior JobsPage with the revised assertions. Focused Studio suite and its direct job canvas/template integration suites exercised in an isolated frontend source reconstruction: unchanged files from `954a0fb91c952a0cc096b61f984233ee8a89bb72`, all 46 changed frontend file blobs retrieved and hash-verified at the pinned base (no frontend dependency changes), existing lock-matched dependencies. Typecheck and changed-file lint run; no signed-in local runtime or visual acceptance. See PR for exact results. No deployment or production activation.

### Remaining product gates (priority order after this correction)

1. Native consumer proof: ordinary account, manual research → explicitly bound synthesis → saved evidence with real local source/model provenance; reload and restart; then schedule, review recovery and delivery with the current cron outcome contract. Prior #1659 records authenticated runtime proof, not current signed-in browser acceptance. Apply and verify migrations 96–98 through the established local authority; do not activate production.
2. KAS-02E: portable typed bindings with explicit local task mapping, safe export preview, sensitive-value disclosure, no credentials or execution state, and round-trip verification. V1 remains fail-closed for bound workflows.
3. KAS-03/04: discover eligible task/tool/agent capabilities from existing registries, with honest configuration inspectors. The Studio currently invokes native Jobs and Tasks APIs; the provider catalog/default selection does not constitute a normalized external dispatch path. Qualify provider-owned resource routing before enabling a second provider or switching controls.
4. KAS-05/06: editable graph semantics only after durable graph execution contracts support them; no independent executor. Approval and delivery nodes reuse existing governed action and communication owners. Current canvas is an ordered sequence projection with qualified condition/binding edges, not arbitrary graph execution.
5. KAS-07/08/09: durable run-by-run monitoring, cancellation/reconciliation, conversational composition via canonical runtime, second-provider acceptance and responsive authenticated browser proof. Existing last-results drawer is a snapshot, not a live execution stream or full run history.

PRODUCTION_HOLD = true.

## KAS-02E1 · Portable template transfer integrity · source candidate

Pinned merged main `8f1b427ca9c9e20fbc63d02bd6b44925b19d4388`. #1706 independently reviewed on head `130e6331` with no findings; DEV_FAST and Main Quality green before squash. Local signed-in acceptance is still outstanding.

V1 export formerly downloaded the response immediately, without allowing the user to inspect private free-text content. The Studio now displays the exact serialized owner-scoped JSON in a read-only review dialog, with an explicit sensitive-content acknowledgement before a one-shot download of that same snapshot. Dismissal, review reset, scope invalidation or failed retrieval cannot initiate a download. This is a user review boundary, **not automated credential detection**; the backend structural allowlist and guard remain as-is. Do not describe templates as credential-safe.

Import formerly retained the inspected document when the text changed, silently chose the last same-name task, and could throw on a prototype-shaped reference. Changing text or selecting a file now invalidates inspection, mappings and overrides immediately; late file reads are fenced by a document revision and principal. The modal is locked during import. Mapping uses a Map (not inherited object properties), auto-maps only an unambiguous eligible name, identifies duplicate names by their actual task IDs, and checks every selection against the current eligible task list before submitting the original validated-by-server document. No client authorization grant, new store, API or execution path. The existing backend create gates remain mandatory for imported definitions.

Local acceptance (ordinary account, existing Docker Compose stack only): export a harmless owned workflow, review the exact JSON, cancel and verify no file, reopen/acknowledge and compare the downloaded document. Import it, edit the raw text before Create and verify that reinspection is required; choose between two same-name task definitions explicitly, reject review-required tasks, and verify the new manual definition does not run or schedule. Switch accounts with a preview open and confirm no private preview persists. Signed-in acceptance NOT_RUN here. No credentials or real personal content in fixtures or receipts.

Native workflow acceptance remains independent: verify migration versions 96–98 on the local stack and the manually run research→typed synthesis→accepted report journey before enabling delivery. The V1 document still rejects jobs with typed bindings rather than lose data flow. KAS-02E2 must reuse canonical StepInput validation and local task remapping to transport typed bindings in version 2, with explicit version gating and a round-trip through canonical create. KAS-03 registry discovery remains next after safe portable binding support. PRODUCTION_HOLD=true.

## KAS-02E2 · Portable V2 typed binding declarations · source candidate

Pinned `main@4ea8f2f6616c4b0812adbc8292fbf72cf6cf3c46`. #1707 merged from independently reviewed head `4f716826` (Main Quality and DEV_FAST passed; no review findings).

Format: `kind: "karen.job-template"`, integer `apiVersion` 1 or 2. Unbound workflows continue to export V1 for compatibility with existing shared files. Workflows with bindings export V2. V1 rejects even an empty or null explicit `inputs` field to prevent misleading downgrade. V2 uses the existing closed `StepInput` declaration schema (name, type, earlier source ordinal, field, optional path and required flag; maximum eight per step). It never serializes resolved values, execution receipts, connection IDs, task IDs, tenant identity or provider credentials. Invalid stored binding shapes fail rather than being dropped. Free text still requires the explicit review introduced by KAS-02E1. V2 is a portable native sequence contract, not proof of arbitrary external-provider compatibility.

The same import route accepts both versions. Task names are explicitly mapped to the importing principal's local definitions, while earlier-step indices remain unchanged. The original document is passed to the service, rendered into the canonical create request and revalidated by `JobService._normalize_job_payload` and `normalize_step_inputs`; owner lookup, review, condition qualification, source output contract/type, duplicate input, forward/conditional dependency and scheduling boundaries remain enforced there. Import creates a manual pending definition only. No new persistence, execution, registry or scheduling path. The Studio displays the actual exported JSON, previews declarations and uses the existing editor's advisory binding checks on mapped tasks. The backend remains authoritative.

Proof: dependency-light real Pydantic/StepInput suite, service round trip and negative gates, API ingress transport, and scoped frontend tests. The existing Automation Authority workflow did not exercise template tests; it now runs the directly relevant contract, job-template, job-binding and template-route suites. No new CI workflow or weakened gate. Local container/DB and signed-in browser proof remains NOT_RUN; cloud runner has no pytest/SQLAlchemy installation for service/route tests, so the full backend suite must pass on exact-head CI.

Local acceptance (ordinary authenticated account, existing local stack):
1. Build a manual two-step workflow binding answer, sources/citations and one declared structured field; run it manually and verify accepted source evidence and actual binding receipts (hash/size, never raw values in receipts).
2. Export; inspect V2 input declarations and acknowledge sharing, then compare JSON, including optional flags and path, without transferring receipts, IDs or secrets. Unbound V1 export and import of existing V1 files remain available.
3. Import into a disposable local workspace with distinct owned source/consumer task IDs and compatible output schema. Verify mapped IDs, binding ordinals and paths after reload, Pending/manual status, no automatic run or schedule.
4. Attempt import with incompatible structured schema, missing/foreign/read-only or review-required task, forward/self and conditional source; expect denial and no created job. For V1 with binding fields or future version, expect version/contract denial.
5. Run imported workflow once manually and compare actual accepted deliverable and binding receipts to the original journey; verify isolation and restart through existing authorities. Do not enable a schedule or delivery before manual proof.

Next KAS-03: registry-backed capability discovery (actual eligible tools, extensions, agents, model/persona contracts), then KAS-04 inspector composition. Native end-to-end acceptance remains an independent local gate. PRODUCTION_HOLD=true.


## KAS-03A · Native capability discovery contract convergence · source candidate

Pinned main `a26bb2b0d18574010214d150882e2b473030154a` (#1708 squash; Main Quality, First-Boot and Automation Authority passed post-merge). The existing `/api/automation/providers/capabilities` uses the selected provider and authenticated owner-scoped Task service. Previously the adapter consumed invented `requiresHumanReview` and `outputVerificationContract` keys; actual repository rows carry `acceptanceCriteria` and `verificationContract`. The old mocked fixtures repeated the mismatch.

Native discovery now invokes the existing JobService unattended-step validator: explicit standalone review is unsupported and marked approval-required; corrupt verification contracts are unsupported; valid structured-content schemas are projected without the version envelope, not a promise of successful output. Normalized task metadata uses canonical review criteria and validated nonempty contracts. The adapter does not grant execution or establish per-request RuntimePolicy eligibility. Ownership, admission, actual execution, review and verification remain with existing services. No new endpoints, stores, registries, execution paths or UI controls.

Focused regression uses actual repository row mapping, canonical verification and admission checks, capability route and tenant mismatch denial. The existing Automation Authority gate now explicitly includes directly relevant native adapter tests and paths. Local cloud runner lacks pytest/SQLAlchemy; compile and exact-head gate receipts required. Local acceptance: ordinary authenticated user creates an unbound task, structured task and review-required task; inspect the existing discovery endpoint, verify truthful metadata, reject review-required job creation, verify another account cannot see those definitions. No deployment; PRODUCTION_HOLD=true. KAS-03B consumes this provider projection and existing runtime registries only as qualified by real node execution contracts.


## KAS-UX-04A · Canvas-first consumer workspace foundation · source candidate

Pinned main `1bda7b0de49e76a1a9d090a82feb14e7602158eb` (#1709 squash; exact-head Main Quality, First-Boot, DEV_FAST, Plugin Ecosystem, Automation Authority and independent review passed). This is independent frontend work; do not include the uncommitted KAS-03B provider conversion in this PR.

### Product audit and target

The current Studio already has an ordered sequence projection, owner-scoped saved task library, typed bindings, conditional slot selection, scoped editor, portable templates and last-run receipts. The old layout used viewport lg/xl breakpoints even when the actual embedded canvas is narrowed by navigation, sidebar or a dialog. The static empty canvas offered no direct action, the library called saved task definitions general capabilities, and global DOM focus could target a different simultaneous canvas. A green backend does not prove consumer UX.

The target is a canvas-first workspace with a registry-backed capability palette, contextual inspector, explicit manual/schedule triggers, governed tools/agents/model/persona/resource nodes, typed port/data flow, qualified logic/approval/delivery nodes, durable receipts, and one workflow definition composed through either chat or UI. The sequence provider currently cannot execute arbitrary graphs, persistent positions, tool nodes, approval checkpoints or delivery channels. Do not advertise those as working before backend proof. The original pixel reference is not in this checkout; use existing Karen design tokens and validate against the owner-approved reference locally.

### First implementation boundary

Reuse JobWorkflowCanvas and StudioGraphCanvas, no second canvas, registry, store or runtime. The workspace queries its own container width. At 1000 CSS px and wider the task and inspector panels can independently collapse around a stable graph; panels have independent scroll and narrow containers use explicit Tasks/Canvas/Inspector views. The canvas empty state opens the real owned saved-task library, focuses search, and adding a saved task returns to the graph while preserving selection and input editing. Selecting a node reopens the wide inspector. The read-only projection has no add-task affordance. Focus lookup is scoped to this graph. Existing task selection, input, condition, revision, import/export, authorization and execution handlers remain unchanged. No pretend capability categories or drag handles.

### Local acceptance and subsequent slices

- Verify actual built revision in local Docker Compose; ordinary authenticated account; browser widths 320, 390, 768, 1024, 1440, plus a wide browser with expanded navigation and context panels (test embedded width, not just viewport). Ensure compact tabs hide inactive panes, all controls remain keyboard reachable, no horizontally overflowing page, visible labels and no inaccessible focus traps. Wide mode: independently collapse/reopen each pane, fit/zoom graph, scroll long library/inspector, inspect multiple simultaneous canvases. Capture light/dark actual screenshots and compare with approved reference.
- Start an empty workflow via Add first task; focus search, filter existing definitions, select and add, inspect/edit instructions, bind an earlier result, and preserve draft while switching panels. Save/readback; open an owned saved workflow; verify read-only view exposes no mutations; switch account and ensure no private state persists. Missing/loading library must be truthful with retry.
- Run the research -> typed synthesis -> accepted deliverable journey through existing local runtime once; verify actual receipts. Do not enable schedules or channels before manual proof. This remains independent of the UX slice.
- KAS-UX-04B: unify browse/editor header and expose selected saved workflow's current run/save/schedule/export actions using existing guarded handlers, with dirty/uncertain state and real execution evidence. KAS-03B: normalize native provider read/write/revision/condition/override contracts; KAS-03C: consume verified registry capability discovery. Then extension-contributed inspectors, executable graph and optional approval/delivery nodes. No duplicate engine or placeholder controls.

Evidence on source candidate: 63 focused Vitest cases passed across Studio, canvas integration and template UI (3 new). Typecheck and scoped lint receipts in PR. Attempted real Chromium component probe on local Vite: launcher failed because Chromium binary was absent at /usr/lib/chromium/chromium. No visual screenshots or authenticated UI acceptance claimed. No hosted dependency or deployment. PRODUCTION_HOLD=true.

## KAS-UX-04A-R1 · Shared conversation launcher clearance

Base a73d4b47 (#1710). DashboardWorkspace places the launcher in a non-shrinking row below the scroll region for non-chat views. The row reserves the device bottom inset and trades a small amount of vertical space for clear controls. The optional runtime tagline moves to large widths. The existing chat controller stays mounted.

Local proof pending. After verifying local migration history and schema for 96–98 and authenticated provider reads, run the shared conversation Playwright smoke at the existing local dashboard. In Studio scroll to Import template and Save job definition, verify hit targets and keyboard focus at 320/390/768/1024/1440px with sidebar expanded and collapsed. Check panel close and Escape focus return. Record screenshots and revision. Mobile drawer opening and first-screen content remain separate investigations. PRODUCTION_HOLD unchanged.

## KAS-UX-04D — Native task discovery in Studio

The existing principal-scoped task refresh joins /api/tasks/ metadata to /api/automation/providers/capabilities by exact karen.task.<id> under karen-jobs. Only supported action descriptors with explicit requires_approval=false and no local review criteria qualify for authoring. Discovery is advisory. JobService remains authoritative at save and execution. No provider switch, external node execution or new persistence is introduced.

The task palette combines search with availability filtering. Check the alternate branch picker and template import against the same eligibility rule. With a signed-in local user, verify available, review and unsupported tasks, discovery failure and retry, principal change, and save/reload of an eligible task with its original task ID. Repeat compact and wide layouts. Browser proof pending. PRODUCTION_HOLD unchanged.

## KAS-03B first slice — native workflow conversion

Candidate based on 0b03b42a3810. Native hydration reads tasks and nested binding sources with legacy steps compatibility. Create, update and structural validation share the native payload conversion. Preserve the native revision token on update. Mixed Search and task conversion checked in isolation with Pydantic. Adapter integration, real database concurrency and signed-in local acceptance pending.

PR #1727 follow-up. Native revision tokens use 16 lowercase hex characters. Binding names preserve case and condition fields preserve all 128 characters. Malformed capability identifiers fail validation. A failed workflow projection returns HTTP 503 with a redacted detail code so callers can distinguish an unavailable listing from an empty one.
