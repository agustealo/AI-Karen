# KIS-UX-12H — responsive measurement, derived geometry and capture integrity

Date: 2026-12-26. Base: `85172209e` (KIS visual remediation). Branch:
`fix/kis-ux-12h-visual-convergence`. `PRODUCTION_HOLD` unchanged.

This slice answers the KIS-UX-12H audit. It does **not** certify design
fidelity: authenticated reference captures, the approved HTML design files and
the Manrope/Inter font assets are not in this workspace, so visual acceptance
remains **NOT_RUN** (see the end of this document).

## 1. Source-authority repair

The previous commit edited only the published mirror
(`src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/`), leaving
the canonical tree and the release mirror behind. All four files were brought
back into the canonical tree first; every change below was made there and then
distributed with the governed rsyncs:

```
rsync -a --delete --exclude manifest.json \
  src/ai_karen_engine/extensions/plugins/intelligent-search/ui/ \
  src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/
rsync -a --delete \
  src/ai_karen_engine/extensions/plugins/intelligent-search/ui/ \
  free_plugins/essential/intelligent-search/ui/
```

`diff -rq` reports all three trees byte-identical (manifest excepted).

## 2. Container measurement lifecycle — P1

`hooks/useContainerWidth.ts` now uses a callback ref plus an effect keyed on the
attached node. The loading → results transition attaches the observer when the
results container actually mounts; detach disconnects it. Without
`ResizeObserver` it re-measures the element on window resize instead of
guessing the viewport. The previous one-shot effect exited before the element
existed, which is why the workspace could keep using viewport width after the
first search.

## 3. Geometry derived from real requirements — P1

New `services/investigationLayout.ts` owns the arithmetic. It is not a
breakpoint constant:

- reading column: 540px minimum text + 24px padding per side → 588px
- rail: 224px
- inspector: 240–360px, 288px default

```
showRail      = width >= 224 + 588
showInspector = width >= 224 + 588 + inspectorWidth
readingWidth  = width - rail - inspector - 48
```

At 1080px with the default inspector the inspector is **not** shown: showing it
would leave 520px of text. It appears exactly when 540px survives (1100px with
the default, 1052px at the minimum 240px width). `min`/`max` on the details
slider now come from the same module.

`ResultsWorkspace` exposes `data-region` markers (`investigation-topbar`,
`investigation-rail`, `reading-column`, `evidence-inspector`,
`evidence-inspector-dialog`) and `data-investigation-layout` so the capture
harness measures rendered geometry instead of reading class names.

## 4. Toolbar hierarchy — P2

- The separate full-width "Search evidence" bar is gone. Its heading, source
  count and inspector toggle now live at the top of the reading column; the
  page keeps exactly one 56px investigation top bar.
- The compact composer is one row: question, capability `<select>`, Options,
  Search. The eight capability pills no longer occupy a second row during
  investigation. Discovery keeps the labelled pills.
- Inspector toggle and close no longer share an accessible name.

## 5. Citation inspection — P2

- Selecting a citation no longer forces the Sources lens. The active section and
  the reading scroll position stay where the user was.
- The narrow-width inspector is a real modal: focus is trapped (Tab/Shift+Tab
  wrap), body scroll is locked, Escape closes and focus returns to the trigger.
- Mobile targets: citation controls, "Clear selection" and the dialog close
  control are 44px at `<sm`.

## 6. Palette and typography — P2

Scoped to `.dark .kis-search-surface`:

| Role | Token |
|---|---|
| background | `#0f172a` |
| surface | `217 33% 17%` (`#1e293b`) |
| border | `#334155` |
| primary (fill) | `#000ba6` |
| accent / focus ring | `#50d8e9` |
| secondary ink | `#bec2ff` |

`#000BA6` is a fill colour (≈1.4:1 against the navy background), so primary
*text* roles on this surface resolve to the periwinkle secondary ink; filled
controls keep the reference primary with white foreground. Focus rings in the
plugin now use the accent token instead of the deep fill.

The global `--font-sans` is restored to the application face. `--font-heading`
(Manrope) and `--font-body` (Inter) are declared and applied separately to the
search surface, but **no font binaries exist in the repository**; a
`font-family` declaration does not ship a face. Typographic parity is therefore
not claimed.

## 7. Capture integrity — P1

`tests/visual/intelligent-search.visual.spec.ts` and
`tests/visual/intelligentSearchFixture.ts`:

- Empty and recent discovery are seeded from different library payloads
  (route interception), not from whatever the owner saved last.
- Restored evidence is one fixed fixture investigation; the evidence content
  cannot change between runs. The same fixture has citations, so the inspector
  cell proves source selection.
- Inspector clicks are no longer swallowed: a missing citation fails the cell.
- The capture measures the rendered DOM — top bar, rail, inspector, reading
  text width, composer radius/padding, heading sizes/weights, 390px targets —
  and fails outside the directive tolerances (±4px regions, ±2px spacing,
  1px type, 44px target).
- Masking is opt-in only (`[data-visual-mask]`); status and live regions are no
  longer blanket-masked. Library/recent timestamps are the only masked nodes.
- State interaction (citation selection, library open) happens after resizing
  to the captured width, so 390px cells prove operability at 390px.
- Two extra 1440px cells capture the global navigation expanded and collapsed;
  the 25-cell state matrix is unchanged.

## 8. Verification receipts

Run inside the local stack (web container mounts this checkout; api container
mounts the same tree):

| Command | Result |
|---|---|
| `docker exec -w /app ai-karen-web npx tsc --noEmit` | **PASS** — exit 0, no output |
| `docker exec -w /app ai-karen-web npx vitest run <15 intelligent-search suites> --no-file-parallelism` | **PASS** — 15 files, all tests passed |
| `docker exec -w /app -e PYTHONPATH=/app/src ai-karen-api python -m pytest tests/services/test_search_consumer_readiness_contract.py tests/extensions/test_intelligent_search_ui_source_authority.py -q` | **PASS** — 13 passed |
| `docker exec -w /app ai-karen-web npx playwright test --config=tests/visual/playwright.visual.config.ts --list` | **PASS** — 27 tests in 1 file (25 + 2 nav cells) |

New/updated frontend tests: `tests/intelligent-search-measured-layout.test.tsx`
(layout arithmetic, loading→results measurement, observer resize, lens
preservation, focus trap and scroll lock) and
`tests/intelligent-search-visual-contract.test.ts` (mask policy, nav cells).

## 9. NOT_RUN — and why

1. **Authenticated 27-cell capture run.** Requires `KIS_VISUAL_AUTH=1` plus a
   storage state; no authenticated session was used in this turn. The suite
   skips explicitly rather than passing.
2. **Reference-based comparison.** The two approved HTML design references are
   not present in the repository or this workspace. Pixel comparison against
   the approved design cannot be performed; self-comparison is regression
   protection, not design acceptance.
3. **Typography parity.** Manrope and Inter binaries are absent; the theme
   declares and scopes the intended pairing but does not ship it.
4. **Design acceptance ledger.** The 25 cells remain unchecked. This document
   records engineering evidence only.

No merge, deployment or production activation is performed by this slice.

## 10. KIS-UX-12I amendments (2026-12-26)

- **Inspector resizing now clamps instead of disappearing.** The earlier
  "reject at 1080" rule was mathematically honest but could remove the inline
  pane while the user dragged its width. `deriveInvestigationLayout` now
  clamps the requested width to `container - 812`, so the pane stops at the
  largest width that keeps 540px of text (268px at 1080, 288px at 1100, 360px
  from 1172). Below 1052 the inline pane is impossible and the inspector is the
  modal dialog.
- **The two approved HTML references were imported** to
  `docs/design/intelligent-search/references/` with recorded SHA-256 checksums.
  They are immutable design assets, not production runtime.
- **Manrope and Inter are bundled locally** as latin variable WOFF2 under
  `src/ui_launchers/Karen-AI-Theme/public/fonts/` with their SIL OFL 1.1
  licenses; `globals.css` declares both faces and the search surface uses
  heading/body roles. Browser font loading is asserted by the visual harness.
