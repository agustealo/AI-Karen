/**
 * KIS-UX-12H: investigation geometry is derived from the space the workspace
 * actually has. Breakpoints are not hand-tuned constants; every region that is
 * rendered contributes its own requirement to the decision.
 *
 * Required geometry (directive):
 *   navigation rail   224px
 *   reading column    >= 540px of text, 24px padding per side, 768px maximum
 *   evidence inspector 240-360px, 288px default
 */
export const INVESTIGATION_LAYOUT = {
  railWidth: 224,
  centreMaxWidth: 768,
  centrePadding: 24,
  readingMinWidth: 540,
  inspectorDefaultWidth: 288,
  inspectorMinWidth: 240,
  inspectorMaxWidth: 360,
} as const;

/** Reading column including its horizontal padding. */
export const CENTRE_MIN_WIDTH =
  INVESTIGATION_LAYOUT.readingMinWidth + INVESTIGATION_LAYOUT.centrePadding * 2;

/** The narrowest container that can hold the rail beside a full reading column. */
export const RAIL_MIN_WIDTH = INVESTIGATION_LAYOUT.railWidth + CENTRE_MIN_WIDTH;

export interface InvestigationLayout {
  /** The rail is shown only when the reading column keeps its minimum width. */
  showRail: boolean;
  /** The inspector is shown only when rail + reading column + this width fit. */
  showInspector: boolean;
  /** Text width the reading column really receives after padding. */
  readingWidth: number;
  /** The inspector width the decision was made against (clamped 240-360). */
  inspectorWidth: number;
}

export function clampInspectorWidth(width: number): number {
  if (!Number.isFinite(width)) return INVESTIGATION_LAYOUT.inspectorDefaultWidth;
  return Math.min(
    INVESTIGATION_LAYOUT.inspectorMaxWidth,
    Math.max(INVESTIGATION_LAYOUT.inspectorMinWidth, Math.round(width)),
  );
}

/**
 * Decide the arrangement from the measured container width and the width the
 * user has chosen for the inspector. An unmeasured container (0) renders the
 * stacked, mobile-safe arrangement instead of guessing from the viewport.
 */
export function deriveInvestigationLayout(
  containerWidth: number,
  requestedInspectorWidth: number = INVESTIGATION_LAYOUT.inspectorDefaultWidth,
): InvestigationLayout {
  const width = Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : 0;
  const inspectorWidth = clampInspectorWidth(requestedInspectorWidth);
  const showRail = width >= RAIL_MIN_WIDTH;
  const railAllowance = showRail ? INVESTIGATION_LAYOUT.railWidth : 0;
  const showInspector = width >= RAIL_MIN_WIDTH + inspectorWidth;
  const inspectorAllowance = showInspector ? inspectorWidth : 0;
  const readingWidth = Math.max(
    0,
    width - railAllowance - inspectorAllowance - INVESTIGATION_LAYOUT.centrePadding * 2,
  );
  return { showRail, showInspector, readingWidth, inspectorWidth };
}
