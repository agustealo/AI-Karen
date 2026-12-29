# KIS-UX-12G — Visual regression harness (captures NOT_RUN)

Date: 2026-12-24. Base: `2685870dc` (12F merged). This slice lands the
deterministic capture/regression harness and contract. It does **not** claim any
visual acceptance: no authenticated capture and no reference comparison has been
performed yet.

## What ships

- Files:
  - `tests/visual/searchVisualContract.ts` — the 5×5 matrix (discovery landing 390/768/1024/1280/1536 × discovery-empty, discovery-recent, search-results, search-inspector, research-library), directive tolerances (≤1% pixels, threshold 0.2, regions
    ±4px, spacing ±2px), volatile-only mask selectors, and the measured design
    targets inherited from KIS-UX-12A.
  - `tests/visual/intelligent-search.visual.spec.ts` — Playwright capture spec,
    authenticated via `KIS_AUTH_STORAGE_STATE` and gated by `KIS_VISUAL_AUTH=1`;
    skips explicitly (never silently passes) when either is absent; performs the
    real UI journey for results/inspector/library states.
  - `tests/visual/playwright.visual.config.ts` — isolated visual config
    (`toHaveScreenshot` thresholds, snapshot path, base URL from `KIS_BASE_URL`).
  - `tests/intelligent-search-visual-contract.test.ts` — Vitest guards over the
    matrix, tolerances, mask policy, nav cells and tokens.

## Verified now

- `tsc --noEmit` → 0 errors.
- Vitest contract suite → passed (25 unique cells; exact tolerances; masks
  limited to explicitly marked `data-visual-mask` nodes; token values).
- `npx playwright test --config=tests/visual/playwright.visual.config.ts --list`
  → **25 tests in 1 file**.
- Running the suite without an authenticated state → **25 skipped** with the
  explicit reason (auth gate works; nothing passes by accident).

## NOT_RUN — and why

1. **Authenticated captures**: the saved login is bound to
   `http://127.0.0.1:8010` while the stack serves `:8080`; the vault refuses to
   fill on the current origin. Re-save for `http://localhost:8080`.
2. **Browser binary**: Playwright browsers exist on the macOS host but not
   inside the Linux `ai-karen-web` container (`Executable doesn't exist at
   /root/.cache/ms-playwright/chromium_headless_shell-1217/...`). Install once
   with `docker exec ai-karen-web npx playwright install chromium` (dry-run
   resolves Chrome for Testing 147.0.7727.15), or run the suite on the host.
3. **Reference comparison**: the approved HTML design files are still not in the
   workspace, so pixel comparison against the approved design cannot be
   established. Baselines created without them would compare the product to
   itself — that is regression protection, not design-fidelity acceptance.

## Commands (once unblocked)

```
docker exec ai-karen-web npx playwright install chromium
KIS_VISUAL_AUTH=1 \
KIS_AUTH_STORAGE_STATE=/path/to/storage-state.json \
KIS_BASE_URL=http://localhost:8080 \
docker exec -w /app -e KIS_VISUAL_AUTH -e KIS_AUTH_STORAGE_STATE -e KIS_BASE_URL ai-karen-web \
  npx playwright test --config=tests/visual/playwright.visual.config.ts --update-snapshots
```

Then run without `--update-snapshots` on the candidate checkout to compare.

## Acceptance still owed

- 25-cell capture matrix on the candidate SHA, plus a recorded NOT_RUN list for
  any cell whose precondition (saved research, citations) is unavailable.
- Reference renders and masked diffs within the recorded tolerances.
- Keyboard and 390px overflow evidence captured in the same run.

## Corrections found by the first real capture runs (2026-12-26)

- **Direct URL was a 404.** `/plugins/intelligent-search` returns "404 This page
  could not be found" in this build; the earlier "passing" discovery snapshots
  were 404 pages. The spec now opens the plugin the way a person does —
  dashboard → Advanced tools → Intelligent Search — and waits on the real
  composer, so a 404 or a login page can never produce a passing capture.
- **Mobile launcher.** At 390px the launcher is behind the sidebar toggle, so
  the spec navigates at desktop width and resizes to the captured width before
  the screenshot; the capture still reflects the genuine layout at that width.
- **Screenshot timeout.** `toHaveScreenshot` needed more than the 5s default
  while fonts settle on the dev server; expect timeout is now 30s (thresholds
  unchanged).
- **Container capacity.** The web container was OOM-killed mid-run under the
  combined Next-dev + Chromium load (`OOMKilled=true`, 6 GiB cap). The local
  container limit was raised to 9 GiB for capture runs.
- **Composer collision (product defect, found by the captures).** The submit
  control was absolutely positioned and its computed offset was clobbered
  (`bottom: -44px` at 768px), colliding with the Options row. Fixed by moving
  submission into the composer's action row (no absolute positioning);
  Enter-to-submit unchanged.
- **Deterministic evidence states (superseded by KIS-UX-12H).** Restoring the
  owner's most recent saved investigation made evidence content vary between
  runs and could restore citation-less evidence. The capture now seeds a fixed
  fixture investigation through route interception
  (`tests/visual/intelligentSearchFixture.ts`); `KIS_VISUAL_LIVE_SEARCH=1`
  remains the opt-in live variant. See
  `docs/handoff/KIS_UX12H_REMEDIATION.md`.

`PRODUCTION_HOLD` unchanged; no deployment.
