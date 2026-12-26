import { expect, test } from '@playwright/test';
import {
  MASK_SELECTORS,
  SEARCH_ROUTE,
  TOLERANCES,
  buildVisualMatrix,
} from './searchVisualContract';

const AUTH_READY = process.env.KIS_VISUAL_AUTH === '1' && Boolean(process.env.KIS_AUTH_STORAGE_STATE);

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
        viewport: { width: cell.width, height: 900 },
        reducedMotion: 'reduce',
        storageState: process.env.KIS_AUTH_STORAGE_STATE,
      });
      const page = await context.newPage();
      await page.goto(SEARCH_ROUTE);
      await page.waitForLoadState('networkidle');

      if (cell.state === 'search-results' || cell.state === 'search-inspector') {
        await page.getByLabel('Search question').fill('Jamaica news');
        await page.getByRole('button', { name: 'Search', exact: true }).click();
        await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 180_000 });
      }

      if (cell.state === 'search-inspector') {
        await page.getByRole('button', { name: /show cited source/i }).first().click();
        await expect(page.getByRole('heading', { name: 'Evidence inspector' })).toBeVisible();
      }

      if (cell.state === 'research-library') {
        await page.getByRole('button', { name: /view all|library/i }).first().click();
        await expect(page.getByRole('heading', { name: 'Research library' })).toBeVisible();
      }

      await expect(page).toHaveScreenshot(`${cell.name}.png`, {
        maxDiffPixelRatio: TOLERANCES.maxDiffPixelRatio,
        threshold: TOLERANCES.threshold,
        mask: MASK_SELECTORS.map((selector) => page.locator(selector)),
        animations: 'disabled',
        caret: 'hide',
      });
      await context.close();
    });
  }
});
