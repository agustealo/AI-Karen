# KIS-UX-09 — Advanced research lenses

Date: 2026-12-24. Baseline: `37923a7a2`. Handoff scope: "Implement actual
evidence graphs, qualified timelines, structured data export and observed
activity." No backend/runtime changes; PRODUCTION_HOLD unchanged.

## Audit (what already existed)

- Graph lens already consumes backend-authored `evidenceGraph` nodes/edges
  with strict projection validation (bounded nodes/edges, DERIVED_FROM,
  source-matched verification state) and a dynamic tab that appears only when
  the graph exists. Untouched here.
- Diagnostics panel: orchestration metadata + connectivity warnings only.
  No timeline anywhere; no structured export beyond a full-payload JSON/MD
  dump; no dedicated observed-activity lens.

## Implementation (canonical UI, mirrored byte-identically)

- `services/researchLenses.ts` (pure):
  - `buildEvidenceTimeline`: timeline events only from http(s) sources whose
    provider reported a real, bounded calendar date (strict ISO shapes,
    1970–2100; "Not disclosed", locale formats and undated sources are not
    events). Deduped, sorted ascending, capped at 50.
  - `buildSourcesCsv` / `buildExtractionCsv`: allowlisted, RFC4180-escaped
    (quotes/commas/newlines), bounded (≤200 rows) CSV of data the authorized
    client already holds — evidence columns only; internal metadata is not
    exported; javascript:/ftp: URLs are dropped.
  - `buildObservedActivity`: receipts the runtime actually reported (provider,
    model, retrieval providers, URLs/pages/units receipt, latency, source
    count, degraded flag, answer source, correlation) — absent when nothing was
    observed; no estimates.
- `components/TimelinePanel.tsx`: chronological dated evidence with
  source-selection buttons and an explicit empty state.
- `components/ActivityPanel.tsx`: observed-activity receipts list.
- `components/ResultsWorkspace.tsx`: Timeline tab appears only when dated
  evidence exists; Activity tab appears only when a receipt exists (both
  dynamic, alongside the existing graph rule); render cases wired.
- `components/CapabilityPresentation.tsx`: "Export CSV" for retrieved sources
  (news/docs/market) and for extracted fields, downloading client-side from the
  builders above.

## Verification (local, before PR)

- vitest: 92 passed, 10 new — ISO qualification (rejects "Not disclosed",
  locale dates, 1969/2101), ascending sort/dedupe/cap, CSV quoting and
  allowlist (no correlation_id, no javascript:), 200-row bound, extraction CSV
  values/types, activity rows only when reported + unavailable-when-empty,
  Timeline tab present only with dates and opening to the events, and a real
  export click producing the CSV blob (createObjectURL + anchor spy).
- Backend: architecture handoff guards + UI source authority + mode contract →
  19 passed; mirrors byte-identical across canonical / plugin_repo /
  free_plugins.
- `tsc --noEmit`: zero errors in touched files.

## NOT_RUN

- Live signed-in browser pass for the two new lenses and the export buttons:
  the automation browser remains unstable on the dev dashboard; DOM render +
  export-blob tests cover the behavior but no interaction row is claimed.
- Graph lens live re-check (unchanged by this slice; existing projection tests
  still green).

## Risk / rollback

Frontend-additive: pure builders + two panels + two export buttons, all
derived from already-authorized response fields. Revert removes the lens tabs
and export buttons; graph/diagnostics behavior is untouched.
