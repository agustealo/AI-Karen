import { chromium } from '@playwright/test';
import { DASHBOARD_ROUTE, LAUNCHER_LABELS } from './searchVisualContract';

/**
 * Warm the dashboard → launcher → plugin path once before the matrix runs.
 * The dev server compiles those chunks on first use; without this pre-flight
 * the very first cell pays the compile cost and can exceed its own timeouts.
 */
export default async function globalSetup() {
  if (process.env.KIS_VISUAL_AUTH !== '1' || !process.env.KIS_AUTH_STORAGE_STATE) {
    return;
  }
  const browser = await chromium.launch({
    executablePath: process.env.KIS_CHROME_PATH || undefined,
    args: process.env.KIS_CHROME_NO_SANDBOX === '1' ? ['--no-sandbox'] : [],
  });
  const baseURL = process.env.KIS_BASE_URL ?? 'http://localhost:8080';
  try {
    const context = await browser.newContext({
      viewport: { width: 1280, height: 900 },
      storageState: process.env.KIS_AUTH_STORAGE_STATE,
    });
    const page = await context.newPage();
    await page.goto(`${baseURL}${DASHBOARD_ROUTE}`);
    await page.getByRole('button', { name: LAUNCHER_LABELS[0], exact: true }).click({ timeout: 120_000 });
    await page.getByRole('button', { name: LAUNCHER_LABELS[1], exact: true }).click({ timeout: 120_000 });
    await page.getByLabel('Search question').waitFor({ state: 'visible', timeout: 180_000 });
    await context.close();
  } finally {
    await browser.close();
  }
}
