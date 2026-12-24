# KIS-UX-05 — Answer and evidence workspace (first slice) + search transport fixes

Date: 2026-12-24. Baseline: `453e18214`. Scope: Intelligent Search evidence
workspace and the two authenticated search defects from the KUX-07 browser pass.
Production hold unchanged.

## Evidence workspace changes

- One canonical source selection. `ResultsWorkspace` owns `selectedSourceUrl`;
  `ResultsPanel` and `SourcesPanel` accept an optional controlled selection and
  fall back to their local state when used standalone. Selecting a source in
  either panel (including the prev/next controls) updates the shared selection.
- Citation navigation. Supporting-citation entries in the grounded-answer section
  are now buttons that open the matching authorized source in the evidence
  inspector; the external "Open" link remains separate. Selecting a citation
  switches to the Sources lens and expands the workspace tools.
- The details "Featured preview" follows the shared selection instead of always
  showing the first result.
- Evidence honesty is unchanged: retrieval-only results still say no grounded
  answer was returned; degraded and error states keep their existing copy; no
  card, citation or receipt is invented.

## Search defects

### 1. Fixed — consumer request killed by the BFF deadline

The KIS search request goes through `/api/chat` (plugin UI `executeSearch`). Live
probe on the current main: the backend returned the honest evidence response in
55.4 s, while the same-origin proxy uses a 30 s default deadline for catch-all
API paths, so the consumer received a 502 and the UI reported "backend service is
starting up". Fixed by classifying long-running consumer paths centrally
(`apiPathNeedsLongTimeout` in `backend-proxy.ts`): `/api/chat` and
`/api/plugins/execute` use the configured 120 s long deadline; every other path
keeps the 30 s default. Authorization is untouched.

### 2. Diagnosed — synthesis budget denial (not reproducible on current main)

The earlier browser pass logged `search_synthesis_skipped
reason=model_call_budget_denied`. Re-running the same request on current main
(`POST /api/chat` with `search_retrieval_options.mode=general`) reached
`search_synthesis_started` and returned an honest evidence-only response
("Retrieved evidence (not a synthesized answer)"), so the denial is not
reproducible from the request shape alone. The denial branch now logs the
bounded meter numbers (`model_calls`, `max_model_calls`) so a recurrence is
diagnosable without guessing. No budget was widened and no plan/policy was
changed: an unauthorized synthesis remains fail-closed.

## Verification (local, before PR)

- `vitest run tests/chat/backend-proxy-authority.test.ts tests/intelligent-search-payload-contract.test.ts` → 46 passed (proxy classification including negative cases; mode/payload contract).
- `pytest tests/extensions/test_intelligent_search_ui_source_authority.py tests/extensions/test_intelligent_search_mode_contract.py` → 16 passed (canonical == installed == release mirror).
- `tsc --noEmit` against the app workspace → zero errors in the touched files.
- Live probe: authenticated `/api/chat` search returned 200 in 55.4 s; plugin execute returned evidence in 5.0 s.

## NOT_RUN

- Signed-in browser interaction of citation→inspector selection and responsive layouts (the headless session is unreliable; belongs to KIS-UX-10).
- Multi-part surface planning and any recurrence of the synthesis budget denial.
- Research library lifecycle (KIS-UX-06).
