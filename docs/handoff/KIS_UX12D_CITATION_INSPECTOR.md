# KIS-UX-12D — Unified citation and source inspector

Date: 2026-12-24. Base: `855a66e8e` (12C merged).

## Behavior

- Selecting any citation in the answer, or any source in the Sources/Results
  panels, opens the evidence inspector with that exact source selected.
- When the measured workspace width supports the inspector column (≥1280px),
  the inspector opens in place at 288px and receives focus. On narrower
  layouts where the column cannot fit, the same detail opens as a labelled,
  modal dialog (`role=dialog`, `aria-modal=true`) instead of being silently
  dropped.
- The inspector shows the selected source's title, domain, evidence level,
  publication date, bounded retrieved preview, an "Open source" link and a
  "Clear selection" action. With nothing selected it keeps the existing
  featured-preview summary.
- Keyboard and assistive-technology contract: focus moves into the inspector on
  selection, `Escape` closes it and returns focus to the triggering control,
  and a polite `role=status` announcement names the opened source.
- Hiding details with the header control closes the inspector; selecting
  another citation re-opens it (selection always wins).

## Verification

- `docker exec -w /app ai-karen-web npx tsc --noEmit` → 0 errors.
- Citation suite (new, 3 tests): side inspector with title/metadata/preview/
  link and focus; Escape closes and restores focus; narrow layout uses the
  accessible dialog — all pass.
- Full Intelligent Search Vitest suite → 11 files / **122 tests passed**
  (serial run with the Next dev container paused; a parallel run under host
  load ~36 produced timeout-only failures that pass when the CPU is available —
  no timeout or assertion was relaxed).
- `tests/services/test_search_consumer_readiness_contract.py` → 4 passed;
  `tests/extensions/test_intelligent_search_ui_source_authority.py` → 9 passed;
  canonical vs both mirrors `diff -r` identical.

## Updated tests

The new suite asserts the 12D interaction directly. No existing assertion was
weakened; the 12C Python contract guard already covers the default-visible
inspector and width bounds.

## NOT_RUN / residual

- Authenticated screenshots remain blocked (vault login bound to
  `http://127.0.0.1:8010`, stack serves `:8080`).
- Approved HTML references remain unavailable; pixel-diff baselines deferred.
- 12E (library presentation), 12F (responsive/a11y sweep), 12G (screenshot
  regression) remain pending.

`PRODUCTION_HOLD` unchanged; no deployment.
