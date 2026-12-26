import { defineConfig } from '@playwright/test';

/**
 * Visual-regression configuration for KIS-UX-12G. Kept separate from the
 * functional e2e config so visual runs never inherit live-chat flake.
 */
export default defineConfig({
  testDir: '.',
  outputDir: '.results',
  globalSetup: './warmup.ts',
  timeout: 300_000,
  fullyParallel: false,
  expect: {
    timeout: 30_000,
    toHaveScreenshot: {
      maxDiffPixelRatio: 0.01,
      threshold: 0.2,
      animations: 'disabled',
    },
  },
  snapshotPathTemplate: '{testDir}/__screenshots__/{arg}{ext}',
  use: {
    baseURL: process.env.KIS_BASE_URL ?? 'http://localhost:8080',
    browserName: 'chromium',
    viewport: { width: 1440, height: 900 },
    launchOptions: {
      executablePath: process.env.KIS_CHROME_PATH || undefined,
      args: process.env.KIS_CHROME_NO_SANDBOX === '1' ? ['--no-sandbox'] : [],
    },
  },
  reporter: [['list']],
});
