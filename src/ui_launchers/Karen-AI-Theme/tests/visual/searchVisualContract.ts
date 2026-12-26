/**
 * KIS-UX-12G visual contract: capture matrix, tolerances and measured targets.
 * Pure data and maths only — shared by the Playwright capture spec and the
 * Vitest contract guard. No React, no browser APIs.
 */

export const VISUAL_WIDTHS = [390, 768, 1024, 1280, 1536] as const;

export const VISUAL_STATES = [
  'discovery-empty',
  'discovery-recent',
  'search-results',
  'search-inspector',
  'research-library',
] as const;

export type VisualWidth = (typeof VISUAL_WIDTHS)[number];
export type VisualState = (typeof VISUAL_STATES)[number];

export const DASHBOARD_ROUTE = '/dashboard';

/** The plugin is opened through the dashboard launcher, not a direct URL. */
export const LAUNCHER_LABELS = ['Advanced tools', 'Intelligent Search'] as const;

export interface VisualCell {
  state: VisualState;
  width: VisualWidth;
  name: string;
}

export function buildVisualMatrix(): VisualCell[] {
  const cells: VisualCell[] = [];
  for (const state of VISUAL_STATES) {
    for (const width of VISUAL_WIDTHS) {
      cells.push({ state, width, name: `${state}-${width}` });
    }
  }
  return cells;
}

/** Directive tolerances: regions ±4px, spacing ±2px, <=1% pixels, threshold 0.2. */
export const TOLERANCES = {
  maxDiffPixelRatio: 0.01,
  threshold: 0.2,
  regionPx: 4,
  spacingPx: 2,
} as const;

/** Only volatile regions are masked; layout changes cannot hide behind a mask. */
export const MASK_SELECTORS = [
  '[data-visual-mask]',
  '[role="status"]',
  '[aria-live]',
  'time',
] as const;

export const DESIGN_TOKENS = {
  discovery: {
    contentMaxWidth: 768,
    headlineSize: 32,
    headlineWeight: 700,
    headlineLineHeight: 40,
    bodySize: 16,
    bodyLineHeight: 26,
    composerRadius: 12,
    composerPadding: 16,
    headlineToComposerGap: 24,
  },
  investigation: {
    topBarHeight: 56,
    railWidth: 224,
    centreMaxWidth: 768,
    centrePadding: 24,
    inspectorWidth: 288,
    inspectorMinWidth: 240,
    inspectorMaxWidth: 360,
    answerHeadingSize: 24,
    answerHeadingWeight: 600,
    answerBodySize: 16,
    answerBodyLineHeight: 26,
  },
  interaction: {
    mobileTarget: 44,
  },
} as const;

export function withinTolerance(actual: number, expected: number, tolerancePx: number): boolean {
  return Math.abs(actual - expected) <= tolerancePx;
}
