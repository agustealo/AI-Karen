# KIS-UX-12C — Three-region investigation workspace

Date: 2026-12-24. Base: `cf0cc38`/`660ba0c` (12B merged). Source authority:
canonical `ui/` with byte-identical mirrors.

## Before → after

| Aspect | Before (12B base) | After |
|---|---|---|
| Space partitioning | Single stacked page; result sections only visible after pressing "Research tools" | Three regions: left navigation (224px), central reading column (max 768px), right evidence inspector (288px default) |
| Section navigation | Horizontal pills hidden behind a toggle, reset to "results" whenever tools were closed | Persistent vertical navigation (`role=navigation`, `aria-current`), present in all modes; no toggle |
| Reading measure | Full-width cards; answer body 14px | Central column capped at 768px with 24px padding; answer heading 24px/600; body 16px/26px |
| Inspector | Hidden by default, only reachable through the tools toggle; width slider 240–600px | Visible by default when space allows; 288px default, clamped 240–360px; explicit Hide/Show control |
| Responsive decision | Viewport `lg:` classes | Measured container width: rail at ≥1024px of real workspace width, inspector at ≥1280px; below that the navigation becomes a horizontal strip and no inspector is forced into the reading column |

## Implementation

- `hooks/useContainerWidth.ts` — ResizeObserver-based container measurement with
  a viewport fallback when the observer is unavailable (SSR/jsdom).
- `components/ResultsWorkspace.tsx` — rebuilt composition:
  - header (56px, 1px separator) with evidence counts and the inspector toggle;
  - left rail with section buttons (label, `aria-current`, 40px min height) and a
    technical-details disclosure;
  - central `<div>` with `max-w-3xl` and 24px padding; answer, weather,
    capability presentations, follow-up and section content all render here;
  - inspector `<aside id="evidence-inspector">` with featured preview, source
    metadata and the 240–360px width control.
- Unchanged behavior: all early states (`needs_query`, `needs_location`,
  failure/no-evidence), tab availability rules (graph/timeline/activity added
  only from real evidence), citation selection routing to the Sources section,
  export panels, follow-up continuity, and the restoration path.

## Verification

- `docker exec -w /app ai-karen-web npx tsc --noEmit` → 0 errors.
- Vitest: 5 targeted suites → 43/43 passed, including the new layout suite
  (three regions at wide container; no inspector and horizontal navigation at
  900px).
- Full Intelligent Search suite: 119 tests. When run in parallel under heavy
  host load (load average ~32, Next dev server at 142% CPU) three workspace
  tests exceeded the 5s per-test timeout; serial re-run with the host idle:
  **119/119 passed** (`--no-parallel`, 168 s). No test logic was changed to
  accommodate load; no timeout was raised.
- `tests/intelligent_search_ui_source_authority` → 9 passed.

## Updated tests

`tests/intelligent-search-research-lenses.test.tsx` previously revealed the
lenses by clicking a "Research tools" toggle. Sections are now first-class
navigation, so the tests assert the timeline lens directly (present with dated
evidence, absent without) — the behavioral guard is preserved without the
retired toggle.

## NOT_RUN / residual

- Authenticated screenshots (before/after) remain blocked: the saved login is
  bound to `http://127.0.0.1:8010`, the stack serves `:8080`. No pixel-level
  claim is made for 12C.
- Approved HTML references still absent; exact token comparison remains
  deferred to 12G.
- 12D (citation selection must open the inspector pane automatically), 12E
  (library presentation), 12F (responsive/a11y sweep), 12G (screenshot
  regression) remain pending.

`PRODUCTION_HOLD` unchanged; no deployment.
