import { describe, expect, it } from 'vitest';

import {
  DESIGN_TOKENS,
  MASK_SELECTORS,
  NAV_COMPARISON_WIDTH,
  TOLERANCES,
  VISUAL_STATES,
  VISUAL_WIDTHS,
  buildNavigationComparisonCells,
  buildVisualMatrix,
  withinTolerance,
} from './visual/searchVisualContract';

describe('KIS-UX-12G visual contract', () => {
  it('defines the full five-state by five-width matrix with unique names', () => {
    const cells = buildVisualMatrix();
    expect(cells).toHaveLength(25);
    expect(new Set(cells.map(cell => cell.name)).size).toBe(25);
    expect(cells.filter(cell => cell.width === 1280)).toHaveLength(VISUAL_STATES.length);
    expect(VISUAL_WIDTHS).toEqual([390, 768, 1024, 1280, 1536]);
  });

  it('encodes the directive tolerances exactly', () => {
    expect(TOLERANCES.maxDiffPixelRatio).toBe(0.01);
    expect(TOLERANCES.threshold).toBe(0.2);
    expect(TOLERANCES.regionPx).toBe(4);
    expect(TOLERANCES.spacingPx).toBe(2);
    expect(withinTolerance(770, 768, TOLERANCES.spacingPx)).toBe(true);
    expect(withinTolerance(771, 768, TOLERANCES.spacingPx)).toBe(false);
    expect(withinTolerance(292, 288, TOLERANCES.regionPx)).toBe(true);
  });

  it('masks only explicitly marked volatile nodes', () => {
    expect(MASK_SELECTORS).toEqual(['[data-visual-mask]']);
    expect(MASK_SELECTORS).not.toContain('[role="status"]');
    expect(MASK_SELECTORS).not.toContain('[aria-live]');
    expect(MASK_SELECTORS).not.toContain('main');
  });

  it('adds the 1440px navigation comparison without changing the 25-cell matrix', () => {
    const cells = buildNavigationComparisonCells();
    expect(cells.map((cell) => cell.name)).toEqual([
      `investigation-${NAV_COMPARISON_WIDTH}-nav-expanded`,
      `investigation-${NAV_COMPARISON_WIDTH}-nav-collapsed`,
    ]);
    expect(new Set([...buildVisualMatrix(), ...cells].map((cell) => cell.name)).size).toBe(27);
  });

  it('records the measured design targets adopted from the directive', () => {
    const discovery = DESIGN_TOKENS.discovery;
    expect(discovery.contentMaxWidth).toBe(768);
    expect(discovery.headlineSize).toBe(32);
    expect(discovery.headlineWeight).toBe(700);
    expect(discovery.headlineLineHeight).toBe(40);
    expect(discovery.bodySize).toBe(16);
    expect(discovery.bodyLineHeight).toBe(26);
    expect(discovery.composerRadius).toBe(12);
    expect(discovery.composerPadding).toBe(16);
    expect(discovery.headlineToComposerGap).toBe(24);

    const investigation = DESIGN_TOKENS.investigation;
    expect(investigation.railWidth).toBe(224);
    expect(investigation.centreMaxWidth).toBe(768);
    expect(investigation.centrePadding).toBe(24);
    expect(investigation.readingMinWidth).toBe(540);
    expect(investigation.inspectorWidth).toBe(288);
    expect(investigation.inspectorMinWidth).toBe(240);
    expect(investigation.inspectorMaxWidth).toBe(360);
    expect(investigation.answerHeadingSize).toBe(24);
    expect(investigation.answerHeadingWeight).toBe(600);
    expect(investigation.answerBodySize).toBe(16);
    expect(investigation.answerBodyLineHeight).toBe(26);

    expect(DESIGN_TOKENS.interaction.mobileTarget).toBe(44);
  });
});
