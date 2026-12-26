# KIS-UX-12F — Responsive and accessibility sweep

Date: 2026-12-24. Base: `b8c8b7997` (12E merged). Structural/behavioural
verification only; no new dependencies, no axe install, no design tokens changed.

## Changes

- **Landmark and skip navigation** — both compositions expose exactly one
  `<main id="intelligent-search-main">` target and a "Skip to research" link
  that is visually hidden until focused.
- **Heading structure** — discovery headline is the page `h1`; workspace keeps
  the compact header `h1`; sections remain `h2` (Recent research, Research
  library, Search evidence) and cards/answer details `h3`. One `h1` per view,
  verified in both compositions.
- **Touch targets (44px minimum on small viewports)** — capability pills,
  composer submit, Options disclosure, header actions (Library / Save / Clear),
  investigation navigation items, inspector Hide/Show and close controls,
  library search/clear/submit, Open/Rename/Delete, rename/delete confirmations
  all use `min-h-11` (and `min-w-11` for icon-only actions) below `sm`, keeping
  the denser desktop sizes at `sm:` and above.
- **Inspector** — side pane keeps its 288px width; the narrow-layout dialog uses
  44px close/control targets and keeps `role="dialog"`, `aria-modal`, focus
  entry and Escape handling from 12D.
- **Long content** — retained `min-w-0`, `truncate`, `break-words` on titles,
  queries, answer text and citations so cards and the reading column cannot
  force horizontal scrolling.

## Verification

- `tsc --noEmit` → 0 errors.
- New suite `intelligent-search-accessibility.test.tsx` (4 tests): skip link and
  single main/h1 in discovery; single h1 + main target + 44px header action in
  workspace; 44px pills/submit/Options; 44px library actions with explicit
  accessible names.
- Full Intelligent Search suite → 11 files / **132 tests passed** (serial, dev
  container paused to avoid CPU-starvation timeouts; no assertion or timeout
  changed).
- `test_intelligent_search_ui_source_authority.py` +
  `test_search_consumer_readiness_contract.py` → 13 passed.
- Canonical vs both mirrors: byte-identical.

## NOT_RUN (honest)

- Real-browser responsive measurements at 390/768/1024/1280/1536 (overflow,
  computed sizes, 44px hit areas) are **NOT_RUN** — authenticated browser
  capture remains blocked (login bound to `:8010`, stack serves `:8080`; host
  IPv4 loopback proxy currently not forwarding, use `http://localhost:8080`).
- Automated contrast/axe audit: not run; adding axe is a dependency decision
  outside this slice. No contrast token was changed in this slice.
- Approved reference comparison remains deferred to 12G.

`PRODUCTION_HOLD` unchanged; no deployment.
