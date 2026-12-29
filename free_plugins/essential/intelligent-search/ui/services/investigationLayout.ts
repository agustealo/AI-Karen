/**
 * KIS-UX-12H/I: investigation geometry is derived from the space the workspace
 * actually has. Breakpoints are not hand-tuned constants; every region that is
 * rendered contributes its own requirement to the decision.
 *
 * Required geometry (directive):
 *   navigation rail   224px
 *   reading column    >= 540px of text, 24px padding per side, 768px maximum
 *   evidence inspector 240-360px, 288px default
 *
 * KIS-UX-12I: the inspector width is clamped to the space that is actually
 * available *before* the inline arrangement is chosen. Dragging the resize
 * control can therefore never make the pane disappear mid-interaction; when
 * the workspace itself cannot host an inline pane the inspector is presented
 * as the modal dialog instead.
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

/** The narrowest container that can host the smallest inline inspector too. */
export const INLINE_INSPECTOR_MIN_WIDTH = RAIL_MIN_WIDTH + INVESTIGATION_LAYOUT.inspectorMinWidth;

export interface InvestigationLayout {
  /** The rail is shown only when the reading column keeps its minimum width. */
  showRail: boolean;
  /** True when an inline inspector still leaves the reading minimum intact. */
  showInspector: boolean;
  /** Text width the reading column really receives after padding. */
  readingWidth: number;
  /** Effective inline inspector width after clamping to the available space. */
  inspectorWidth: number;
  /** Largest inspector width this container can host without shrinking text. */
  maxInspectorWidth: number;
}

export function clampInspectorWidth(
  width: number,
  maxInspectorWidth: number = INVESTIGATION_LAYOUT.inspectorMaxWidth,
): number {
  if (!Number.isFinite(width)) return INVESTIGATION_LAYOUT.inspectorDefaultWidth;
  const ceiling = Math.max(INVESTIGATION_LAYOUT.inspectorMinWidth, maxInspectorWidth);
  return Math.min(ceiling, Math.max(INVESTIGATION_LAYOUT.inspectorMinWidth, Math.round(width)));
}

/**
 * The widest the inspector may become in this container while the reading
 * column keeps 540px of text. Never below the directive minimum.
 */
export function maxInspectorWidthFor(containerWidth: number): number {
  const width = Number.isFinite(containerWidth) ? containerWidth : 0;
  const available = Math.floor(width - RAIL_MIN_WIDTH);
  return Math.max(
    INVESTIGATION_LAYOUT.inspectorMinWidth,
    Math.min(INVESTIGATION_LAYOUT.inspectorMaxWidth, available),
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
  const showRail = width >= RAIL_MIN_WIDTH;
  const showInspector = width >= INLINE_INSPECTOR_MIN_WIDTH;
  const maxInspectorWidth = maxInspectorWidthFor(width);
  const inspectorWidth = showInspector
    ? clampInspectorWidth(requestedInspectorWidth, maxInspectorWidth)
    : clampInspectorWidth(requestedInspectorWidth);
  const railAllowance = showRail ? INVESTIGATION_LAYOUT.railWidth : 0;
  const inspectorAllowance = showInspector ? inspectorWidth : 0;
  const readingWidth = Math.max(
    0,
    width - railAllowance - inspectorAllowance - INVESTIGATION_LAYOUT.centrePadding * 2,
  );
  return { showRail, showInspector, readingWidth, inspectorWidth, maxInspectorWidth };
}
