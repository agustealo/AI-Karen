# KIS-UX-12I — visual and consumer qualification (captures EXECUTED, design acceptance FAIL)

Date: 2026-12-26. Base: `50dacccc7` (KIS-UX-12H remediation, PR #1703).
Branch: `fix/kis-ux-12h-visual-convergence`. `PRODUCTION_HOLD` unchanged.
No merge, no deployment.

This slice executes the qualification the previous receipt deferred. It
produces real screenshots, real diffs, real fonts and a real signed-in journey.
It does **not** certify design fidelity: the measured whole-viewport difference
against the approved references is 46–75%, far outside the 1% tolerance, and
the dominant contributors are listed below rather than hidden. The signed-in
consumer journey (live search, evidence, inspector, resize, 390px modal,
save/rename/delete, follow-up) **passed** on the local stack; see section 8.

## 1. Source-authority recovery audit (audit item 2)

Three-way comparison of the canonical tree, the published mirror and the final
canonical revision:

| Comparison | Result |
|---|---|
| Commits touching `…/plugins/intelligent-search/ui` between `85172209e` and `672968396` | none (`git log` empty) |
| `canonical@85172209e` vs `mirror@85172209e` | identical except the mirror's `manifest.json` (the GUI manifest lives beside the mirror by design) |
| `mirror@672968396` vs `canonical@85172209e` | exactly PR #1703's four files (`IntelligentSearchPage.tsx`, `ResultsWorkspace.tsx`, `SearchControlsPanel.tsx`, `SearchQueryInput.tsx`) |
| final canonical vs final mirror vs release mirror | byte-identical (`diff -rq`, manifest excepted) |

Conclusion: no canonical-only work was overwritten by the recovery. The mirror
at the PR head contained the canonical baseline plus the four PR files, and
nothing else existed to lose. Canonical ownership is now the editing authority:
every 12H/12I change was made in the canonical tree and distributed by rsync.

## 2. Approved design references imported (audit item 3)

Originals preserved byte-for-byte, read-only, with checksums; they are design
assets, never production runtime:

- `docs/design/intelligent-search/references/discovery-workspace.reference.html`
  — 16,925 bytes, SHA-256 `b1b344606172686b6df98d264a84caa1d68c41a9b1987575ecdf620adb541c11`
- `docs/design/intelligent-search/references/investigation-workspace.reference.html`
  — 26,434 bytes, SHA-256 `a48b79416d5dd722b7b2f9836761056e7a96ed6bc2f22fb79e4892060877723f`
- `docs/design/intelligent-search/references/SHA256SUMS`

They render through the Tailwind CDN and Google Fonts, so reference capture
needs network in the disposable capture environment (host Chrome used here).

## 3. Typography bundled locally (audit item 4)

| Asset | Bytes | SHA-256 |
|---|---|---|
| `public/fonts/manrope-latin-var.woff2` | 24,436 | `8bd97e6bbbc1f602a8f791530eed1064c9a357d5731bbc76e3fc587fb068728f` |
| `public/fonts/inter-latin-var.woff2` | 48,260 | `b7d69bafd0704aab5f420a560e89d7d1d9794670d298c0f9c643313cc15fbe38` |
| `public/fonts/OFL-Manrope.txt` | 4,387 | `58172e0c0fac2cda8a37b348164bb55e44b0e69051e557e92b1d3f6910141f7b` |
| `public/fonts/OFL-Inter.txt` | 4,377 | `5b9321a4298cfeb6b34354164a1c3afc3db114569984c502b9b35d988fd58c57` |

`globals.css` declares both faces (`font-display: swap`, weight ranges
200–800 / 100–900, latin subset) and applies `--font-heading` to headings and
`--font-body` to the search surface. No runtime CDN.

Browser verification is part of every capture cell: `document.fonts.load()`
then `document.fonts.check()` for both faces, plus computed-family assertions
on the plugin headline (Manrope) and body text (Inter). All 27 cells assert
this and passed.

## 4. Inspector resizing at the responsive boundary (audit item 5)

The inline pane can no longer disappear while the width control is being
dragged. `deriveInvestigationLayout` clamps the effective inspector width to
`container - 812` (rail 224 + reading 540 + padding 48) before deciding the
arrangement:

| Container | Requested | Rendered | Reading |
|---|---|---|---|
| 1080 | 288 | 268 | 540 |
| 1100 | 288 | 288 | 540 |
| 1136 | 360 | 324 | 540 |
| 1172+ | 360 | 360 | ≥540 |
| < 1052 | any | modal dialog | — |

The range control's `max` is the same computed value, so the control itself
cannot request a width the workspace cannot host. Unit-tested including the
monotonic invariant that any inline arrangement keeps ≥540px of text.

## 5. Top-bar wrap defect found by the captures

The first executed run failed at 768/1024: the investigation top bar measured
**76px, not 56px** — at a 768px viewport the global sidebar leaves the plugin
~510px, and the bar wrapped its actions onto a second row. Fixed by making the
bar non-wrapping (truncating title, `shrink-0` actions) and hiding the
supplementary status text below `xl` (the workspace header already reports the
retrieved counts). Re-run: top bar measures 56px in all 27 cells.

## 6. Capture matrix — executed

Environment: `ai-karen-web` (Next dev, 9 GiB), full Chromium
(`chromium-1217`), authenticated storage state from the authorized local test
principal (`/tmp/kis-state.json`, outside version control), fixture-seeded
states, `KIS_BASE_URL=http://127.0.0.1:8010`.

Command:
`npx playwright test --config=tests/visual/playwright.visual.config.ts --update-snapshots`

Result: **27/27 passed in 7.9 minutes** (25-cell matrix + 2 navigation cells).
First run before the header fix: 20/27 (7 failures: 2 × 390 mobile-target
assertion bug in the spec, 4 × 56px wrap, 2 × wrong `h1` selector picking the
shell heading). All were fixed and re-run from scratch; the second run is the
receipt.

Captures (gitignored):
`src/ui_launchers/Karen-AI-Theme/tests/visual/__screenshots__/<state>-<width>.png`

## 7. Reference comparison — measured, FAIL at every width

Method: the two approved references rendered at 390/768/1024/1280/1536
(Chrome headless, DPR 1, 900px viewport), compared with the implementation
captures of the nearest state (`discovery-recent`, `search-results`), per-pixel
channel tolerance 16, identical viewport size. Diff and side-by-side images per
cell in `/tmp/kis-diffs/` (`report.json`).

| Width | Discovery diff | Investigation diff |
|---|---|---|
| 390 | 52.3% | 71.7% |
| 768 | 71.3% | 75.5% |
| 1024 | 58.5% | 66.8% |
| 1280 | 52.6% | 64.6% |
| 1536 | 45.6% | 61.3% |

All ten comparisons FAIL the 1% pixel tolerance. **This is not evidence that
the whole implementation is wrong; it is evidence that a whole-viewport pixel
ratio against a static mock is not yet a valid acceptance instrument, and it
also exposes real composition gaps.**

Dominant, visually confirmed contributors:

1. **Global shell.** The implementation renders inside the KAREN shell (224px
   sidebar + top header); the reference is the workspace alone on a full-width
   canvas. Everything shifts horizontally by ~224px.
2. **Discovery composition (addressed in §11).** The reference composer is a
   single input with an inline "Explore →" action, capability pills *below* the
   field, then Options and a helper line; at the time of this comparison the
   implementation stacked pills above a two-row textarea with the action
   below-right and had no discovery top bar. The follow-up slice in §11
   implements the reference composition; the ratios in the table above are the
   pre-fix baseline.
3. **Content.** Reference sample text (3 recent cards, 12 sources, a specific
   Jamaica energy question) vs fixture content (2 cards, 3 sources). Text
   pixels dominate any whole-viewport ratio.
4. **Investigation composition.** Reference has a query bar in the top header
   with a "Shared state · 12 sources" pill and a Save action; lenses are
   Answer/Sources/Graph/Timeline; the implementation's rail carries its own
   section list and the top bar carries Library/Save/Clear.

Agreed next step for design acceptance: compare under *matched conditions*
(same seeded content, same shell state, DPR and fonts) and report region
geometry + a curated visual review per cell, instead of a raw whole-viewport
ratio. Until that runs, design fidelity remains **0/25 certified**.

## 8. Consumer acceptance — real signed-in journeys

Spec: `tests/visual/consumer-journey.spec.ts` (opt-in `KIS_CONSUMER_JOURNEY=1`,
no route interception, no fixtures). One test walks: discovery → live search →
evidence truth → evidence selection → inspector resize → 390px modal →
follow-up draft → save → library rename → delete. Executed against the local
stack (`ai-karen-web/api/redis/searxng`, web raised to 9 GiB).

| Attempt | Observable result |
|---|---|
| run 1 | live search completed; no grounded answer and no citations; the early-return skip path aborted the remaining legs (spec design) |
| run 2 | live search completed; the no-citation branch measured the wrong target (spec bug) — fixed |
| run 3 | discovery PASS · live search PASS · evidence `5 sources · 4 websites` PASS · source-row selection → inspector PASS (`via=source_row`) · inspector resize **288 → 344px with 571px reading PASS** · 390px modal opened with a measurable close target, but **Escape did not dismiss it — product defect, fixed** (see below) |
| run 4 | live search failed upstream: `POST /api/chat` → **502 after 135.6s** (`proxy_deadline`, `timeout_ms: 30000` on the model provider), so the evidence state never arrived. Not a UI failure; the local model runtime was unavailable at that moment |
| run 5 | discovery PASS · live search PASS (`5 sources · 3 websites`) · source-row inspector PASS · resize PASS · **390px modal Escape now PASS** (`close_target=44`) · failed at the follow-up leg because a ready chat accepts the draft and hands the workspace over to the conversation, so the plugin's own feedback text is gone by then — spec reordered (journey legs first, follow-up last) |
| run 6 | **PASS (3.3 min), all legs:** discovery · live search (`5 sources · 4 websites`) · source-row selection → inspector · inspector `288 → 344px` with `571px` reading · 390px modal `close_target=44` and Escape close · save (`Acceptance …`) · rename · delete · follow-up draft accepted into Karen chat |

Findings from the live path:

1. **Live evidence is retrieval-only in this environment.** The runtime returns
   retrieved sources (5 sources / 4 websites) but no grounded answer and no
   citations while model synthesis is unavailable; the UI states this
   truthfully (`No grounded model answer was returned for this search`).
   Citation-driven inspector entry therefore cannot be exercised live; the
   Sources lens is the real entry point, and that path is covered.
2. **Source stepper controls had no accessible names.** Fixed:
   `aria-label="Previous source"` / `aria-label="Next source"` on the
   Deep Source Inspection controls.
3. **390px modal Escape defect (found by the journey).** A viewport change can
   mount the modal while focus is still on the unmounted inline pane; Escape
   then reached the page and the dialog could not be dismissed. Fixed: the
   dialog takes focus on activation and the focus-trap hook listens for Escape
   at the document level; covered by a new unit test
   (`closes the narrow dialog from the document when focus is outside it`).
4. **Follow-up handoff works, but it hands over.** A ready Karen chat consumes
   the draft event and the application moves to the conversation; the plugin's
   inline confirmation is therefore not the observable proof. The journey now
   asserts the drafted text in the chat, which is the real consumer outcome.
5. **Remaining live-path limitation:** with model synthesis unavailable the
   live evidence stays retrieval-only (no grounded answer, no citations), so
   the citation-driven inspector entry and answer-scoped journeys can only be
   exercised when the local model runtime is up. The consumer journey records
   this rather than pretending otherwise.

## 9. Verification receipts (this head)

| Command | Result |
|---|---|
| `docker exec -w /app ai-karen-web npx tsc --noEmit` | PASS (0 errors) |
| `npx vitest run <15 intelligent-search suites> --no-file-parallelism` | PASS |
| `python -m pytest tests/services/test_search_consumer_readiness_contract.py tests/extensions/test_intelligent_search_ui_source_authority.py` | PASS (13) |
| `npx playwright test … --list` | 27 matrix cells (+ consumer spec, opt-in) |
| capture matrix with auth | PASS 27/27 |
| consumer journey with auth (`--grep "consumer acceptance"`) | **PASS (3.3 min)** — discovery, live search, source selection, inspector resize, 390px modal + Escape, save, rename, delete, follow-up draft |

## 10. Outstanding / NOT_RUN

- **Design acceptance ledger remains 0/25 certified.** The reference
  comparison exposed composition gaps; it did not certify any cell.
- **Citation-driven live inspector entry NOT_RUN.** With model synthesis
  unavailable the live runtime returns sources without a grounded answer or
  citations; the source-row path to the same inspector is covered instead
  (section 8).
- **Whole-viewport 1% parity** against the approved mock is not achievable
  while content and shell differ; the comparison conditions need agreement
  (or reference-matched seeding) before it can be used as a gate.
- Acceptance of the remaining implementation design gaps (discovery composer
  arrangement, discovery top bar, shell-vs-workspace chrome) is a design
  decision for the owner, not silently "fixed" here.
- PR #1701 is green (10/10 checks, MERGEABLE) but has no recorded independent
  review, so it was not merged; repository policy requires review before merge.
- No merge, no deployment, `PRODUCTION_HOLD` unchanged.

## 11. Discovery composition fix (owner-requested follow-up)

The 12I review listed the discovery composition as one of the dominant
difference contributors. This follow-up changes the composition, not the copy:

- **Composer is one field row.** Search icon, a single 44px auto-growing field
  (`rows=1`, still expands for long questions), and the submit action inline at
  the trailing edge — filled, `rounded-lg`, `min-h-11`.
- **Capability pills moved below the field** onto their own row with the
  Options disclosure at the trailing end, matching the reference order
  (field → capability → options).
- **The mode description is the closing hint line** under the composer instead
  of sitting between the pills and the action.
- **Discovery has a top bar** (56px): search mark, "Intelligent Search" as a
  `span` (the headline stays the only `h1`), "Personal research library"
  subtitle, and a Library toggle on the trailing edge. The column keeps its
  768px measure and gains the reference's vertical rhythm
  (`py-8 / sm:py-12 / lg:py-16`, 40px gap to Recent research).
- **Intentional deviation, recorded:** the approved reference labels the submit
  "Explore"; this implementation keeps the visible label and accessible name
  "Search" for consistency with the investigation composer, the announcement
  copy and voice control. Composition matches; copy was not silently changed.

Verification: `tsc --noEmit` 0 errors; 15 intelligent-search Vitest files pass;
13 Python contracts pass; the 27-cell capture matrix re-ran with an
authenticated session and the same assertions (27 passed, 14.3 min). Measured
discovery difference against the approved reference, before → after:

| Width | Before | After | Change |
|---|---|---|---|
| 390 | 52.3% | 54.1% | +1.8 (slightly worse) |
| 768 | 71.3% | **56.9%** | −14.4 (largest gain) |
| 1024 | 58.5% | 55.6% | −2.9 |
| 1280 | 52.6% | 50.3% | −2.3 |
| 1536 | 45.6% | 43.7% | −1.9 |

The 768px width improves most because that is where the old stacks (pills above
a two-row field, action below-right) diverged most from the reference. At 390
the added top bar and the second composer row cost slightly more vertical
offset than the rearrangement gained; the ratio is still dominated by shell
chrome and the reference's different sample content. Investigation ratios are
unchanged (61–76%), as expected — this slice touches discovery only.

All captures above were regenerated from scratch on the current head
(`92b0104122575d4ec9eb7a3776f1d267022c2395`) on the restarted server — the
previous baseline set was moved aside to `__screenshots__-pre-12i-followup/`
and the full 27-cell matrix re-ran clean (27 passed, 1 opt-in skip, 4.7 min),
so the set now includes the placeholder tweak. The prior baseline set is kept
for before/after reference; `docs/handoff` never depends on either directory
(both are gitignored capture artifacts).

The shell chrome itself is deliberately **not** changed here: it is shared
application structure, and the reference renders the workspace alone.
