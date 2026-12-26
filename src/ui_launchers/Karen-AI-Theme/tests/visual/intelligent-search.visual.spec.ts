import { expect, test } from '@playwright/test';
import {
  DASHBOARD_ROUTE,
  LAUNCHER_LABELS,
  MASK_SELECTORS,
  TOLERANCES,
  buildVisualMatrix,
} from './searchVisualContract';

const AUTH_READY = process.env.KIS_VISUAL_AUTH === '1' && Boolean(process.env.KIS_AUTH_STORAGE_STATE);

/**
 * Open Intelligent Search the way a person does: dashboard → launcher. Direct
 * URLs 404 in this build, and the composer wait doubles as an authentication
 * assertion — a login page or a 404 can never produce a passing capture.
 */
async function openSearch(page: import('@playwright/test').Page) {
  await page.goto(DASHBOARD_ROUTE);
  const advanced = page.getByRole('button', { name: LAUNCHER_LABELS[0], exact: true });
  await advanced.waitFor({ state: 'visible', timeout: 180_000 });
  await advanced.click({ timeout: 30_000 });
  const search = page.getByRole('button', { name: LAUNCHER_LABELS[1], exact: true });
  await search.waitFor({ state: 'visible', timeout: 120_000 });
  await search.click({ timeout: 30_000 });
  await page.getByLabel('Search question').waitFor({ state: 'visible', timeout: 180_000 });
  expect(page.url()).not.toMatch(/\/login/);
}

/**
 * Deterministic capture matrix for KIS-UX-12G.
 *
 * Execution requires an authenticated storage state (KIS_AUTH_STORAGE_STATE)
 * and KIS_VISUAL_AUTH=1. The suite is skipped — never silently passed — when
 * either is absent. Baselines are created with `--update-snapshots` on the
 * exact checkout under comparison, never against another revision.
 */
test.describe('Intelligent Search visual matrix', () => {
  test.skip(!AUTH_READY, 'Requires KIS_VISUAL_AUTH=1 and KIS_AUTH_STORAGE_STATE (authenticated session)');

  for (const cell of buildVisualMatrix()) {
    test(cell.name, async ({ browser }) => {
      const context = await browser.newContext({
        viewport: { width: 1280, height: 900 },
        reducedMotion: 'reduce',
        storageState: process.env.KIS_AUTH_STORAGE_STATE,
      });
      const page = await context.newPage();
      await openSearch(page);

      if (cell.state === 'search-results' || cell.state === 'search-inspector') {
        if (process.env.KIS_VISUAL_LIVE_SEARCH === '1') {
          await page.getByLabel('Search question').fill('Jamaica news');
          await page.getByRole('button', { name: 'Search', exact: true }).click();
          await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 240_000 });
        } else {
          // Deterministic evidence state: restore the owner's most recent saved
          // investigation instead of paying for a live search per cell. Set
          // KIS_VISUAL_LIVE_SEARCH=1 for the full live-search variant.
          await page.getByRole('button', { name: /revision \d+/ }).first().click({ timeout: 60_000 });
          await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 120_000 });
        }
      }

      if (cell.state === 'search-inspector') {
        // Selecting a citation opens the inspector; when the restored evidence
        // has no citation list, fall back to the first source row. Both clicks
        // are bounded — a missing control must fail the state, not hang.
        const citation = page.getByRole('button', { name: /show cited source/i }).first();
        if (await citation.count() > 0) {
          await citation.click({ timeout: 15_000 }).catch(() => {});
        } else {
          await page.getByRole('button', { name: /show sources search information/i })
            .click({ timeout: 20_000 }).catch(() => {});
          await page.locator('section', { hasText: 'Your research sources' })
            .getByRole('button').first().click({ timeout: 20_000 }).catch(() => {});
        }
        await expect(page.getByRole('heading', { name: 'Evidence inspector' })).toBeVisible({ timeout: 30_000 });
      }

      if (cell.state === 'research-library') {
        await page.getByRole('button', { name: /view all|library/i }).first().click();
        await expect(page.getByRole('heading', { name: 'Research library' })).toBeVisible();
      }

      // Interact at desktop width (the launcher is a desktop affordance), then
      // resize to the captured width so each cell reflects its real layout.
      await page.setViewportSize({ width: cell.width, height: 900 });
      await page.waitForTimeout(400);

      await expect(page).toHaveScreenshot(`${cell.name}.png`, {
        maxDiffPixelRatio: TOLERANCES.maxDiffPixelRatio,
        threshold: TOLERANCES.threshold,
        mask: MASK_SELECTORS.map((selector) => page.locator(selector)),
        animations: 'disabled',
        caret: 'hide',
        timeout: 30_000,
      });
      await context.close();
    });
  }
});
