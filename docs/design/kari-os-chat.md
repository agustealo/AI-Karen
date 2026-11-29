# Kari OS chat design contract (KUI-001)

Status: **active only in the canonical consumer chat (draft PR)**. This is a scoped visual adoption, not completed four-panel or artifact integration.
Source: approved Kari OS chat workspace HTML and KARI-OS-CHAT-DEV-SHEET v1.1 (2026-11-18), preserved in the project's persistent design Library.

## Ownership and non-negotiable behavior

- Existing frontend owner: `src/ui_launchers/Karen-AI-Theme` (Next.js / Tailwind / Radix).
- Existing global semantics: `src/app/globals.css`; don't duplicate or replace its existing classes.
- Kari OS's scoped, optional skin: `src/app/kari-os.css`. The canonical `KarenCopilotConsumerChat` root now opts in through `data-kari-root`; do not apply it to unrelated screens.
- Runtime alone determines model/provider availability, completion, persistence, tool execution, memory state, RBAC, and telemetry. Presentation must not make up operational values.
- The current `public/brand/karen-mark.svg` and layout metadata remain untouched until the product-wide brand migration is separately approved and tested. The proposed Orbital-K logo remains a design asset, not a silent replacement.

## Approved visual constants

| Element | Baseline |
| --- | --- |
| Canvas | `#070708` |
| Panel | `#0d0e0f` |
| Card | `#121315` |
| Raised | `#1c1b1f` |
| Brand indigo | `#5e6bff` |
| Primary lavender | `#bec2ff` |
| Telemetry cyan | `#50d8e9` |
| Text | `#e5e2e3` |
| Muted | `#9a9da3` |
| Header height | `64px` |
| Left navigation | `252px` |
| Response context | `332px` |
| Stationary pinned dock | `276px` |
| Chat text width ceiling | `820px` |
| Card radius | `12px` |

Typography: Manrope for display, Inter for body, JetBrains Mono for technical values, with system fallbacks until licensed, locally served font resources are verified. Avoid global font imports and unverified remote font requests.

## Four distinct regions

1. **Navigation:** conversation history and product modules; scrolls independently.
2. **Chat:** messages and a bottom-attached composer; never scroll the entire app for each message.
3. **Response context:** shows artifacts associated with the selected response/message; no orphaned cards.
4. **Stationary dock:** user-pinned cards, independent scroll, no implicit cross-conversation authorization.

Cards should retain their source `conversation_id`, `message_id`, `run_id`, `artifact_id`, `revision`, `tenant_id`, lifecycle status, and permission scope. Moving a card does not clone its underlying data or override access checks. Server-authoritative persistence must confirm pins before the UI claims a save.

Default placement is adaptive by artifact type: text/simple results inline, substantial artifacts in response context, user pins in the stationary dock. Switching placement is a view operation. If the screen is too narrow, retain discoverable drawer/tab access rather than silently discarding card functionality.

Breakpoints: four regions at 1600px and above; three at 1280–1599px; two regions at 768–1279px; chat-first under 768px. CSS only defines baseline visibility; the future React owner must implement keyboard-accessible navigation/drawer entry points so hidden regions remain reachable.

## Chat functionality required before rollout

- Existing authenticated chat execution and response streaming remain authoritative.
- Message/card linkage survives reload, conversation branching, regeneration, and cancellation.
- Independent, keyboard-accessible scroll containers and focus restoration.
- Real provider status and degraded-mode disclosures; never hardcoded sample models, latency or "online" badges.
- Artifact loading, ready, stale, failed, canceled, restricted, and archived states.
- Approval and execution receipts for high-risk actions; server-side RBAC and audit preserved.
- Typed, schema-versioned artifact manifests rather than arbitrary plugin-generated HTML.
- Draft and panel state restoration with server-validated preferences, not fictitious saves.
- Responsive sheets, proper aria labeling, touch targets, contrast and reduced motion.
- Dark reference is approved. Light theme is provisional pending visual approval.

## Acceptance and proof

- Compare actual browser screenshots with the approved HTML fixture at **390, 768, 1024, 1440 and 1920 CSS px**; do not weaken thresholds to hide regressions.
- Run `npm run lint`, `npm run typecheck`, `npm run build` in `src/ui_launchers/Karen-AI-Theme`.
- Run relevant existing authenticated chat E2E and first-boot tests.
- Verify DOM focus, panel restoration, draft continuity, artifact provenance, RBAC and tenant isolation across pins.
- No critical layout change may ship while the desktop reference is replaced with an unapproved, simplified dashboard.

## KUI-001 change scope

This draft PR introduces a scoped CSS contract and enables it only on the existing `KarenCopilotConsumerChat` root. It changes the appearance of the consumer chat but leaves authentication, session identity, provider decisions, draft persistence, message transport, and verified receipts to their existing owners. This visual change is **not release-approved** until exact-head checks and authenticated screenshot comparisons pass. The existing verified rail remains the context source; persistent user-pinned artifact dock is not yet implemented.

## Verified current component ownership (repository audit)

- Product shell and navigation: `src/app/dashboard/page.tsx` (uses Radix sidebar primitives; dynamically mounts consumer chat).
- Conversation/session navigation adapter: `src/components/chat/copilotkit/KarenCopilotConsumerChat.tsx`. Uses `SessionProvider`, guards active runs during navigation, and delegates chat execution to `KarenCopilotChat`.
- Runtime/model preference surface: `src/components/chat/KarenComposerRuntimeCatalog` (requested selection only, not proof of actual model execution).
- Chat execution display: `src/components/chat/copilotkit/KarenCopilotChat`, which must be audited before changing message rendering.
- Existing product mark: `public/brand/karen-mark.svg` and root metadata in `src/app/layout.tsx`. Do not silently overwrite until the full brand migration is approved.

**Next implementation slice:** audit the underlying `KarenCopilotChat` component and artifact rendering pipeline; add response-aware context and user-pinned dock as a separately reviewed change. Preserve `SessionProvider` as conversation-identity owner, and keep all persistence and action permissions backend-authoritative.

## KUI-002A: Response-linked verified context (draft integration)

The existing `KarenCopilotVerifiedHistory` now exposes the canonical ordered assistant message identities, each with its own already-validated execution receipt and bounded agent-step evidence. `KarenCopilotVerifiedRail` renders a response picker for saved assistant turns. The default remains the latest saved assistant turn, even when it contains no receipt; older evidence is never relabeled as current. Selection does not write to the server, execute a tool, or change the SDK message list.

**Remaining distinction:** This is an evidence-context selector, not yet a complete artifact workspace. Rich presentation cards still render through the canonical message presentation registry. Cross-message artifact navigation, scroll-follow selection, pinning, dock persistence and revision-aware artifact metadata are not implemented here and must remain gated until backend contracts and actual browser proof exist. At narrower viewports, verified context stays available through the existing disclosure.

**Proof needed:** An authenticated saved conversation with multiple assistant turns (including one without receipt), selection of older and latest turns, no stale details after switching conversations, responsive keyboard inspection, CSS fidelity at 390/768/1024/1440/1920, and exact-head CI with E2E acceptance.

## KUI-002B read-only response-linked presentation cards

The context panel now renders existing `KarenPresentationRegistry` cards for the selected, previously authenticated assistant message. Their `presentation_id` and `evidence_ref` are inherited from verified saved history, never copied from model prose or client-generated identifiers. The original inline presentation remains available. This is an explicit **read-only visual projection**, not placement migration or a persisted pin. Pinning, cross-session dock restore, automatic scroll-follow and revision-aware artifact storage remain blocked on verified owned backend endpoints and tests.

## KUI-002C stationary dock shell (no pin persistence yet)

The canonical `KarenCopilotChat` now mounts exactly one `KarenCopilotPinnedDock` alongside `KarenCopilotVerifiedRail`. At 1600px and above the independently scrolling dock is exactly 276px, matching the reference. It intentionally reports that secure pinning is unavailable and displays no simulated saved artifacts or actions. At narrower widths it is hidden pending an authorized responsive drawer when the backend service exists. This is layout groundwork only.

Before enabling pin/unpin: resolve canonical persistent ownership, versioned pin metadata, request context/tenant principal, re-authorize the referenced saved artifact on read, enforce delete/revocation, perform idempotent mutations with revision validation, audit action and deny stale/cross-tenant material. Existing browser-local `CustomizableCardDeck` preferences are not sufficient. Record API, persistence, authorization and browser proof in the existing KCON ledger and add negative tests. Never turn unavailable into a localStorage fallback.

## KUI-002D: Authenticated artifact pin service, implementation contract (NOT BUILT)

**Reuse:** Canonical `ConversationRepository` (`services/database/repositories/conversation_repository.py`) stores tenant-scoped conversations/messages; `ConversationRuntimeGateway` (`core/runtime/conversation_runtime_gateway.py`) owns `get_owned_snapshot` and `require_owned_conversation` authorization. Verified presentation admission happens in `owned_history_projection.py` and `KarenCopilotVerifiedHistory.tsx`. The pin service must reference these records, not copy the original card payload into an ungoverned store.

**Reference identity:** `tenant_id` and `user_id` come only from the authenticated request context; the client supplies `conversation_id`, `assistant_message_id`, `presentation_id`, `evidence_ref`, and expected pin revision. The backend derives permission/ownership and a server-generated `pin_id`. The server validates that the referenced canonical assistant message is present in the owned conversation and its persisted, completed-run presentation was admitted by existing projection rules. `evidence_ref` is an equality check, not authorization or a fetch URL.

**Persistence:** Add a versioned, relational pin-reference table through the project's established migration mechanism, keyed to authenticated principal + pin identity. Use a unique composite constraint for a principal and presentation origin; set bounded position and optimistic `revision` for reorder/conflict handling. Do not create another conversation or presentation copy. Deleting the source or revoking access makes a pin inaccessible (deny/omit with safe reason), even if an old reference still exists.

**Thin API contract:** `GET /api/.../pins` returns only currently reauthorized, bounded entries with revision; `POST` pins one verified source and returns a durable readback receipt; `DELETE /.../{pin_id}` unpins with idempotent outcome; `PATCH /.../order` performs optimistic compare-and-swap. Exact URL belongs to the existing authenticated API router; do not create an arbitrary parallel endpoint. All mutation paths require CSRF/session security where applicable, RBAC, tenant enforcement, audit events and request/correlation IDs. For a failure, show unsaved/pending/error without claiming success.

**Required proof before UI activation:** cross-tenant/user access denial, non-assistant/forged event rejection, revoked origin, deleted conversation, stale revision, conflicting writes, repeated pin/unpin, order limits, DB rollback, backend outage, audit receipt, reload and cross-device readback; authenticated real-browser keyboard/viewport acceptance.

**Current code status:** the stationary dock is a truthful unavailable visual shell. No pin endpoints, DB migration, authenticated mutations, or artifact readback are implemented by PR #1032. KUI-002D must remain blocked until these contracts are code-verified. This page is not authorization to bypass the runtime or loosen saved-history replay checks.

### Backend ownership audit: generated presentation versus uploaded file artifact

The existing `src/ai_karen_engine/api_routes/artifacts.py` and `services/database/repositories/artifact_store.py` handle file-like artifact upload/download, archive and purge. They do **not** establish that a saved `karen.presentation.v1` envelope is an uploaded file artifact or grant cross-conversation restoration. Do not coerce verified cards into blob uploads merely to reuse the word “artifact”. The identity and authorization check for pinning a generated card must remain anchored to the canonical conversation/message and its admitted saved presentation, and only the **reference** belongs in a governed pin-record repository. Confirm whether an existing user-scoped preference or workspace persistence repository can own pin records before adding a new table.



## KUX: assistant message action consolidation

Status: source candidate; exact-head CI, independent review and real signed-in browser acceptance remain open.

- Use the pinned CopilotKit 1.79.1 `additionalToolbarItems` extension point in `KarenCopilotVerifiedHistory` rather than duplicating copy or changing message execution. Reuse `KarenBrowserSpeechPlayback` and `KarenVerifiedReceipts` with compact presentation. No new runtime, inference, speech owner, or persistence.
- The normal text toolbar holds native copy, opt-in speech and response details only when a validated message-bound receipt exists. Textless, running-latest and explicitly hidden toolbars retain a separate unbordered receipt disclosure. Fallback/degradation evidence is visible without opening details; integrity, citations and presentations remain distinct.
- No new feedback, regeneration, pause, export or branch actions are claimed. Model identifiers remain exact; do not infer local/remote processing or friendly names from provider strings. Existing model registry labels can be evaluated separately.
- Regression coverage: rich-history toolbar integration, no duplicate receipt, receipt-only and streaming eligibility, fallback disclosure, existing speech lifecycle and backend-attested replay validation. Tests authored, not executed in the editing environment.
- Required acceptance: actual SDK integration, copy and speech including failure/cancellation, keyboard and focus, light/dark and 390/768/1024/1440/1920px, sanitized authenticated before/after captures. Do not mark release accepted until the exact revision passes required gates.
