# KIS-UX-04 — Discovery composer (first slice)

Date: 2026-12-24. Baseline: `a06547cd2`. Scope: the Intelligent Search discovery
surface only. Prototype HTML/JS, CDN assets and prototype tokens were not used.

## Changed

- Canonical UI (`src/ai_karen_engine/extensions/plugins/intelligent-search/ui/`):
  - `components/SearchQueryInput.tsx`: expanding multiline textarea (auto-grows
    to 240 px), Enter submits, Shift+Enter inserts a line break, IME composition
    respected; the send button anchors to the composer's lower edge; the helper
    text states the search reports what was actually retrieved.
  - `configs/modeConfig.ts`: consumer labels now match the approved contract —
    Automatic, Web Search (`general`), News, Documentation (`docs`), Deep
    Research, Extract Data (`structured_extract`), Weather, Market Research
    (`stock_market`). Weather is described as provider-supported observations
    only; Market Research states it is web research, not live price feeds. Mode
    ids and their backend mapping are unchanged.
- Distribution mirrors refreshed from canonical bytes: installed copy under
  `src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/` and the
  release mirror under `free_plugins/essential/intelligent-search/ui/`.
  `scripts/sync_free_plugin_release_mirrors.py --sync` verified 2 mirrors; the
  authority test enforces byte equality across all three copies.

## Verification

- `pytest tests/extensions/test_intelligent_search_ui_source_authority.py
  tests/extensions/test_intelligent_search_mode_contract.py` → 16 passed
  (no shadow source, mirrors byte-identical, manifest contract, import map).
- No backend, ChatRuntime or policy changes in this slice.

## Still required for KIS-UX-04 acceptance

- Authenticated browser re-check of the new composer at 390/768/1024/1440 px,
  keyboard focus and submission, and mode-label rendering.
- Capability-specific control qualification against actual backend options
  (the existing `visibleControls` mapping is retained; unsupported prototype
  controls were not added).
- Research library, lenses, evidence inspector and continuity remain in
  KIS-UX-05/06/09 and are NOT_RUN.
