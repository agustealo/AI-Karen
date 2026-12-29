#!/usr/bin/env node
/**
 * KIS-UX-12I: render the approved, immutable HTML design references at the
 * capture widths so they can be compared with the implementation.
 *
 * The references are not part of the production runtime. They load Tailwind and
 * Google Fonts from their CDNs; this script only needs network access in the
 * disposable capture environment. Originals and checksums live in
 * docs/design/intelligent-search/references/.
 *
 * Usage (inside ai-karen-web):
 *   KIS_REFERENCE_DIR=/tmp/kis-references \
 *   KIS_REFERENCE_OUT=/tmp/kis-reference-captures \
 *   KIS_CHROME_PATH=/root/.cache/ms-playwright/chromium-<rev>/chrome-linux64/chrome \
 *   KIS_CHROME_NO_SANDBOX=1 node /app/tests/visual/reference-capture.mjs
 */
import { chromium } from '@playwright/test';
import { pathToFileURL } from 'node:url';
import fs from 'node:fs/promises';
import path from 'node:path';

const referenceDir = process.env.KIS_REFERENCE_DIR;
if (!referenceDir) {
  console.error('MISSING_KIS_REFERENCE_DIR');
  process.exit(2);
}
const outDir = process.env.KIS_REFERENCE_OUT || '/tmp/kis-reference-captures';
const widths = (process.env.KIS_REFERENCE_WIDTHS || '390,768,1024,1280,1536')
  .split(',')
  .map((value) => Number(value.trim()))
  .filter((value) => Number.isFinite(value) && value > 0);

const references = [
  { name: 'discovery', file: 'discovery-workspace.reference.html' },
  { name: 'investigation', file: 'investigation-workspace.reference.html' },
];

await fs.mkdir(outDir, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.KIS_CHROME_PATH || undefined,
  args: process.env.KIS_CHROME_NO_SANDBOX === '1' ? ['--no-sandbox'] : [],
});

const report = [];
try {
  for (const reference of references) {
    for (const width of widths) {
      const context = await browser.newContext({
        viewport: { width, height: 900 },
        deviceScaleFactor: 1,
        reducedMotion: 'reduce',
      });
      const page = await context.newPage();
      const url = pathToFileURL(path.join(referenceDir, reference.file)).href;
      await page.goto(url, { waitUntil: 'networkidle', timeout: 180_000 });
      await page.evaluate(async () => {
        await document.fonts.ready;
        await document.fonts.load('700 32px Manrope');
        await document.fonts.load('400 16px Inter');
      });
      await page.waitForTimeout(500);

      const metrics = await page.evaluate(() => {
        const style = (selector) => {
          const element = document.querySelector(selector);
          if (!element) return null;
          const computed = getComputedStyle(element);
          const rect = element.getBoundingClientRect();
          return {
            family: computed.fontFamily,
            fontSize: computed.fontSize,
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          };
        };
        return {
          viewport: { width: window.innerWidth, height: window.innerHeight },
          manrope: document.fonts.check('700 32px Manrope'),
          inter: document.fonts.check('400 16px Inter'),
          header: style('header'),
          nav: style('nav'),
          main: style('main'),
          heading: style('h1'),
          body: style('body'),
        };
      });

      const file = path.join(outDir, `${reference.name}-reference-${width}.png`);
      await page.screenshot({ path: file, animations: 'disabled', caret: 'hide' });
      report.push({ state: reference.name, width, file, metrics });
      await context.close();
    }
  }
  console.log(JSON.stringify({ outDir, cells: report }, null, 2));
} finally {
  await browser.close();
}
