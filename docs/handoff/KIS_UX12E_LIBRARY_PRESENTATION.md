# KIS-UX-12E — Research library presentation

Date: 2026-12-24. Base: `7a2706893` (current main; 12D merged earlier at
`c18ab0164`).

## Before → after

| Aspect | Before | After |
|---|---|---|
| Surface | Nested card panel inside the search page with an inline list | First-class browse surface: labelled section, 20px/600 heading, live count and description |
| Layout | Single-column list | Responsive card grid: 1 column mobile, 2 at `md`, 3 at `xl` |
| Identity | Title, mode, revision, updated timestamp | Same, plus the saved query line so cards are distinguishable before opening |
| Empty state | One line of text | Honest empty panel that distinguishes "nothing saved" from "nothing matches", with guidance |
| Search | Submit-only, no clear action | Role-search form with a Clear action and a result-count line |
| Errors | Alert + Retry | Alert + Retry that retries the *active* search term |
| Actions | Open / Rename / Delete with inline confirmation | Unchanged behaviour, laid out per card; rename and delete confirmation remain inline and explicit |

The behaviour that existed before (tenant-scoped listing via the API, focus-safe
rename, delete confirmation before any destructive call, honest failure text) is
preserved; this slice changes presentation only.

## Verification

- `tsc --noEmit` on the branch base: 0 errors.
- New component suite `intelligent-search-research-library.test.ts` (component):
  6 tests, covering card grid + count, empty state, error + retry, rename
  through `updateResearchInvestigation`, destructive delete gated behind
  confirmation, and open-through-restore.
- Targeted group (library render, library contract, discovery, investigation
  layout): 27/27 passed.
- Full Intelligent Search suite: 11 files / **128 tests passed** (serial run
  with the dev container paused to remove CPU contention; no timeout or
  assertion was changed).
- `test_intelligent_search_ui_source_authority.py` +
  `test_search_consumer_readiness_contract.py`: 13 passed.
- Canonical vs both mirrors: byte-identical.

## NOT_RUN / residual

- Authenticated screenshots remain blocked (saved login bound to
  `http://127.0.0.1:8010`; stack serves `:8080`, and the host's IPv4 loopback
  proxy is currently not forwarding — use `http://localhost:8080`).
- Approved HTML references still absent; pixel comparison deferred to 12G.
- 12F (responsive/a11y sweep) and 12G (screenshot regression) remain.

`PRODUCTION_HOLD` unchanged; no deployment.
