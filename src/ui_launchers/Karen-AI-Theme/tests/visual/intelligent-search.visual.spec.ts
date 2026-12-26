import { expect, test, type Page } from '@playwright/test';
import {
  DASHBOARD_ROUTE,
  DESIGN_TOKENS,
  LAUNCHER_LABELS,
  MASK_SELECTORS,
  TOLERANCES,
  buildNavigationComparisonCells,
  buildVisualMatrix,
  type VisualCell,
} from './searchVisualContract';
import {
  FIXTURE_INVESTIGATION,
  FIXTURE_SUMMARIES,
  INVESTIGATIONS_ROUTE,
} from './intelligentSearchFixture';

const AUTH_READY = process.env.KIS_VISUAL_AUTH === '1' && Boolean(process.env.KIS_AUTH_STORAGE_STATE);
const LIVE_SEARCH = process.env.KIS_VISUAL_LIVE_SEARCH === '1';

/**
 * Open Intelligent Search the way a person does: dashboard -> launcher. Direct
 * URLs 404 in this build. The composer wait doubles as an authentication
 * assertion, so a login page or a 404 can never produce a passing capture.
 */
async function openSearch(page: Page) {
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
 * Seed the research library from the fixture. The empty and recent discovery
 * states are now genuinely different data, and restored evidence is one fixed
 * investigation instead of whatever the owner saved last.
 */
async function seedLibrary(page: Page, empty: boolean) {
  await page.route(INVESTIGATIONS_ROUTE, async (route) => {
    const request = route.request();
    if (request.method() !== 'GET') return route.continue();
    const { pathname } = new URL(request.url());
    const item = pathname.match(/\/investigations\/([^/]+)$/);
    if (item) {
      const id = decodeURIComponent(item[1]);
      if (id !== FIXTURE_INVESTIGATION.id) {
        return route.fulfill({ status: 404, json: { detail: 'Visual fixture only' } });
      }
      return route.fulfill({ json: { investigation: FIXTURE_INVESTIGATION } });
    }
    return route.fulfill({ json: { investigations: empty ? [] : FIXTURE_SUMMARIES } });
  });
}

async function openInvestigation(page: Page) {
  const card = page
    .getByRole('button', { name: new RegExp(FIXTURE_INVESTIGATION.title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) })
    .first();
  await card.waitFor({ state: 'visible', timeout: 60_000 });
  await card.click({ timeout: 30_000 });
  await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 60_000 });
}

async function resizeTo(page: Page, width: number) {
  await page.setViewportSize({ width, height: 900 });
  await page.evaluate(async () => {
    await document.fonts.ready;
  });
  await page.waitForTimeout(300);
}

async function resetScroll(page: Page) {
  await page.evaluate(() => {
    const region = document.querySelector('[data-region="investigation-reading"]');
    if (region) (region as HTMLElement).scrollTop = 0;
    const discovery = document.querySelector('[data-region="discovery-column"]');
    if (discovery) (discovery as HTMLElement).scrollTop = 0;
    window.scrollTo(0, 0);
  });
}

interface MeasuredBox {
  width: number;
  height: number;
}

interface Geometry {
  containerWidth: number | null;
  topbar: MeasuredBox | null;
  rail: MeasuredBox | null;
  inspector: MeasuredBox | null;
  dialog: MeasuredBox | null;
  readingColumnWidth: number | null;
  readingTextWidth: number | null;
  discoveryColumnWidth: number | null;
  composer: { width: number; height: number; radius: number; paddingTop: number; variant: string } | null;
  headline: { size: number; weight: number; family: string } | null;
  answer: { size: number; weight: number; family: string } | null;
  fonts: { manrope: boolean; inter: boolean; bodyFamily: string } | null;
  citationTarget: number | null;
  mobileTarget: number | null;
  submitTarget: number | null;
}

async function measure(page: Page): Promise<Geometry> {
  return page.evaluate(async () => {
    const box = (selector: string) => {
      const el = document.querySelector(selector) as HTMLElement | null;
      if (!el) return null;
      const rect = el.getBoundingClientRect();
      return { width: rect.width, height: rect.height };
    };
    const styleOf = (selector: string) => {
      const el = document.querySelector(selector) as HTMLElement | null;
      if (!el) return null;
      const style = getComputedStyle(el);
      return { size: parseFloat(style.fontSize), weight: Number(style.fontWeight), family: style.fontFamily };
    };
    const reading = document.querySelector('[data-region="reading-column"]') as HTMLElement | null;
    let readingColumnWidth: number | null = null;
    let readingTextWidth: number | null = null;
    if (reading) {
      const style = getComputedStyle(reading);
      readingColumnWidth = reading.clientWidth;
      readingTextWidth = reading.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    }
    const discovery = document.querySelector('[data-region="discovery-column"]') as HTMLElement | null;
    const composer = document.querySelector('[data-region="search-composer"]') as HTMLElement | null;
    const composerStyle = composer ? getComputedStyle(composer) : null;
    const dialog = document.querySelector('[data-region="evidence-inspector-dialog"]') as HTMLElement | null;
    const close = dialog?.querySelector('button[aria-label="Close evidence inspector"]') as HTMLElement | null;
    await document.fonts.load('700 32px Manrope');
    await document.fonts.load('400 16px Inter');
    const bodyElement = document.querySelector('textarea') || document.body;
    const bodyFamily = getComputedStyle(bodyElement).fontFamily;
    const host = document.querySelector('[data-investigation-container-width]') as HTMLElement | null;
    return {
      fonts: {
        manrope: document.fonts.check('700 32px Manrope'),
        inter: document.fonts.check('400 16px Inter'),
        bodyFamily,
      },
      containerWidth: host ? Number(host.dataset.investigationContainerWidth) : null,
      topbar: box('[data-region="investigation-topbar"]'),
      rail: box('[data-region="investigation-rail"]'),
      inspector: box('[data-region="evidence-inspector"]'),
      dialog: box('[data-region="evidence-inspector-dialog"]'),
      readingColumnWidth,
      readingTextWidth,
      discoveryColumnWidth: discovery ? discovery.clientWidth : null,
      composer: composer && composerStyle
        ? {
            width: composer.clientWidth,
            height: composer.clientHeight,
            radius: parseFloat(composerStyle.borderTopLeftRadius),
            paddingTop: parseFloat(composerStyle.paddingTop),
            variant: composer.dataset.composerVariant ?? '',
          }
        : null,
      headline: styleOf('.kis-search-surface h1'),
      answer: styleOf('section[aria-label="Grounded search answer"] h3'),
      citationTarget: (() => {
        const el = document.querySelector('button[aria-label^="Show cited source"]') as HTMLElement | null;
        return el ? el.getBoundingClientRect().height : null;
      })(),
      mobileTarget: close ? close.getBoundingClientRect().height : null,
      submitTarget: (() => {
        const el = document.querySelector('[data-region="search-composer"] button[aria-label="Search"]') as HTMLElement | null;
        return el ? el.getBoundingClientRect().height : null;
      })(),
    };
  });
}

function expectNear(actual: number, expected: number, label: string, tolerance: number = TOLERANCES.regionPx) {
  expect(
    Math.abs(actual - expected),
    `${label}: measured ${actual.toFixed(1)}px, target ${expected}px (±${tolerance})`,
  ).toBeLessThanOrEqual(tolerance);
}

function assertGeometry(state: string, width: number, geometry: Geometry) {
  expect(geometry.fonts, 'font probe must run').not.toBeNull();
  expect(geometry.fonts?.manrope, 'bundled Manrope face must load').toBe(true);
  expect(geometry.fonts?.inter, 'bundled Inter face must load').toBe(true);
  expect(geometry.fonts?.bodyFamily ?? '', 'body text must use the bundled Inter face').toContain('Inter');
  if (!state.startsWith('discovery')) {
    expect(geometry.topbar, 'investigation top bar must exist').not.toBeNull();
    if (width >= 768 && geometry.topbar) {
      expectNear(geometry.topbar.height, DESIGN_TOKENS.investigation.topBarHeight, 'investigation top bar');
    }
    if (geometry.rail) {
      expectNear(geometry.rail.width, DESIGN_TOKENS.investigation.railWidth, 'navigation rail');
    }
    if (geometry.inspector) {
      // The pane is clamped to the space the container can host; at comfortable
      // widths the directive default (288px) must be what is rendered.
      expect(geometry.inspector.width).toBeGreaterThanOrEqual(DESIGN_TOKENS.investigation.inspectorMinWidth - TOLERANCES.regionPx);
      expect(geometry.inspector.width).toBeLessThanOrEqual(DESIGN_TOKENS.investigation.inspectorMaxWidth + TOLERANCES.regionPx);
      if ((geometry.containerWidth ?? 0) >= 1100) {
        expectNear(geometry.inspector.width, DESIGN_TOKENS.investigation.inspectorWidth, 'evidence inspector');
      }
      expect(geometry.readingTextWidth, 'reading column must be measured').not.toBeNull();
      if (geometry.readingTextWidth != null) {
        expect(
          geometry.readingTextWidth,
          `reading width ${geometry.readingTextWidth}px must keep ${DESIGN_TOKENS.investigation.readingMinWidth}px`,
        ).toBeGreaterThanOrEqual(DESIGN_TOKENS.investigation.readingMinWidth);
      }
    }
    if (geometry.readingColumnWidth != null) {
      expect(
        geometry.readingColumnWidth,
        'reading column must not exceed the 768px measure',
      ).toBeLessThanOrEqual(DESIGN_TOKENS.investigation.centreMaxWidth + TOLERANCES.regionPx);
    }
    if (geometry.answer) {
      expectNear(geometry.answer.size, DESIGN_TOKENS.investigation.answerHeadingSize, 'answer heading size', 1);
      expect(geometry.answer.weight, 'answer heading weight').toBe(DESIGN_TOKENS.investigation.answerHeadingWeight);
    }
  } else {
    if (geometry.discoveryColumnWidth != null) {
      expect(
        geometry.discoveryColumnWidth,
        'discovery column must not exceed the 768px measure',
      ).toBeLessThanOrEqual(DESIGN_TOKENS.discovery.contentMaxWidth + TOLERANCES.regionPx);
    }
    if (geometry.headline) {
      expectNear(geometry.headline.size, DESIGN_TOKENS.discovery.headlineSize, 'discovery headline size', 1);
      expect(geometry.headline.weight, 'discovery headline weight').toBe(DESIGN_TOKENS.discovery.headlineWeight);
    }
  }
  if (geometry.composer) {
    expectNear(geometry.composer.radius, DESIGN_TOKENS.discovery.composerRadius, 'composer radius', 1);
    if (geometry.composer.variant === 'discovery') {
      expectNear(geometry.composer.paddingTop, DESIGN_TOKENS.discovery.composerPadding, 'composer padding', 1);
    }
  }
  if (geometry.headline) {
    expect(geometry.headline.family, 'headline must use the bundled Manrope face').toContain('Manrope');
  }
  if (geometry.answer) {
    expect(geometry.answer.family, 'answer heading must use the bundled Manrope face').toContain('Manrope');
  }
  if (width === 390) {
    const target = geometry.citationTarget ?? geometry.mobileTarget ?? geometry.submitTarget;
    expect(target, 'a mobile interaction target must be measurable at 390').not.toBeNull();
    expect(target ?? 0).toBeGreaterThanOrEqual(DESIGN_TOKENS.interaction.mobileTarget);
  }
}

async function capture(page: Page, cell: VisualCell) {
  await resetScroll(page);
  const geometry = await measure(page);
  assertGeometry(cell.state, cell.width, geometry);

  await expect(page).toHaveScreenshot(`${cell.name}.png`, {
    maxDiffPixelRatio: TOLERANCES.maxDiffPixelRatio,
    threshold: TOLERANCES.threshold,
    mask: MASK_SELECTORS.map((selector) => page.locator(selector)),
    animations: 'disabled',
    caret: 'hide',
    timeout: 30_000,
  });
}

async function prepareCell(page: Page, cell: VisualCell) {
  if (cell.state === 'discovery-empty') {
    await expect(page.getByText(/saved research will appear here/i)).toBeVisible({ timeout: 30_000 });
    return;
  }
  if (cell.state === 'discovery-recent') {
    await expect(
      page.getByRole('button', { name: new RegExp(FIXTURE_INVESTIGATION.title) }).first(),
    ).toBeVisible({ timeout: 30_000 });
    return;
  }

  if (LIVE_SEARCH) {
    await page.getByLabel('Search question').fill('Jamaica news');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Search evidence' })).toBeVisible({ timeout: 240_000 });
  } else {
    await openInvestigation(page);
  }
}

/**
 * State-specific interaction happens at the captured width, after the resize.
 * A desktop-only journey does not prove the same task is operable at 390.
 */
async function interactAtCaptureWidth(page: Page, cell: VisualCell) {
  if (cell.state === 'search-inspector') {
    const citation = page.getByRole('button', { name: /show cited source/i }).first();
    await expect(citation, 'a citation must exist to prove source selection').toBeVisible({ timeout: 20_000 });
    await citation.click({ timeout: 20_000 });
    await expect(page.getByText('Selected source')).toBeVisible({ timeout: 20_000 });
  }
  if (cell.state === 'research-library') {
    const library = page.getByRole('button', { name: 'Library', exact: true });
    await expect(library).toBeVisible({ timeout: 20_000 });
    await library.click({ timeout: 20_000 });
    await expect(page.getByRole('heading', { name: 'Research library' })).toBeVisible({ timeout: 30_000 });
  }
}

/**
 * Visual regression / design geometry captures for KIS-UX-12H.
 *
 * Requires KIS_VISUAL_AUTH=1 and KIS_AUTH_STORAGE_STATE; skipped — never
 * silently passed — otherwise. Baselines are created with --update-snapshots
 * on the exact checkout under comparison. These captures prove the UI's own
 * geometry and state rendering; they are not authenticated journey acceptance.
 */
test.describe('Intelligent Search visual matrix', () => {
  test.skip(!AUTH_READY, 'Requires KIS_VISUAL_AUTH=1 and KIS_AUTH_STORAGE_STATE (authenticated session)');

  for (const cell of [...buildVisualMatrix(), ...buildNavigationComparisonCells()]) {
    test(cell.name, async ({ browser }) => {
      const context = await browser.newContext({
        viewport: { width: 1280, height: 900 },
        reducedMotion: 'reduce',
        storageState: process.env.KIS_AUTH_STORAGE_STATE,
      });
      const page = await context.newPage();
      await seedLibrary(page, cell.state === 'discovery-empty');
      await openSearch(page);

      if (cell.nav === 'collapsed') {
        await page.locator('[data-sidebar="trigger"]').click({ timeout: 20_000 });
      }

      await prepareCell(page, cell);
      await resizeTo(page, cell.width);
      await interactAtCaptureWidth(page, cell);
      await capture(page, cell);
      await context.close();
    });
  }
});
