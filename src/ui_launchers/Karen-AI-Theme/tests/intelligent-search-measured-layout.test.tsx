import { describe, expect, it, afterEach, beforeEach } from 'vitest';
import { act, cleanup, render, screen, fireEvent } from '@testing-library/react';
import React from 'react';

import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import {
  INLINE_INSPECTOR_MIN_WIDTH,
  RAIL_MIN_WIDTH,
  deriveInvestigationLayout,
} from '../src/plugin_repo/intelligent-search/services/investigationLayout';
import type { IntelligentSearchResponse, IntelligentSearchState } from '../src/plugin_repo/intelligent-search/types';

const originalElementRect = Element.prototype.getBoundingClientRect;
const originalHtmlRect = HTMLElement.prototype.getBoundingClientRect;
const originalResizeObserver = globalThis.ResizeObserver;
let containerWidth = 1280;

type ObserverCallback = (entries: ResizeObserverEntry[], observer: ResizeObserver) => void;

/**
 * The shared test setup installs an auto-emitting ResizeObserver stub. These
 * tests need the real contract: observe the attached node and react to an
 * emission, so the observer is controllable here.
 */
class ControllableResizeObserver {
  static active: ControllableResizeObserver[] = [];
  targets: Element[] = [];
  constructor(private callback: ObserverCallback) {
    ControllableResizeObserver.active.push(this);
  }
  observe(target: Element) { this.targets.push(target); }
  unobserve() {}
  disconnect() { this.targets = []; }
  emit(width: number) {
    this.callback(this.targets.map((target) => ({
      target,
      contentRect: {
        width, height: 600, top: 0, left: 0, bottom: 600, right: width, x: 0, y: 0,
        toJSON: () => ({}),
      },
    })) as unknown as ResizeObserverEntry[], this as unknown as ResizeObserver);
  }
}

beforeEach(() => {
  ControllableResizeObserver.active = [];
  globalThis.ResizeObserver = ControllableResizeObserver as unknown as typeof ResizeObserver;
});

const response = {
  summary: '',
  query: 'jamaica news',
  mode: 'news',
  status: 'success',
  runtimeAnswer: { text: 'A grounded answer.', provider: 'searxng', model: 'synthesis' },
  citations: [{ title: 'Gleaner', url: 'https://jamaica-gleaner.com/a' }],
  sources: [
    { id: 's1', url: 'https://jamaica-gleaner.com/a', title: 'Gleaner', domain: 'jamaica-gleaner.com' },
  ],
  results: [],
  metadata: { provider: 'searxng', degraded: false },
  diagnostics: { mode: 'news', urlsFound: 1, pagesCrawled: 1, chunksProduced: 1, latencyMs: 10 },
} as unknown as IntelligentSearchResponse;

function responseState(): IntelligentSearchState {
  return {
    query: 'jamaica news',
    mode: 'news',
    options: {},
    isLoading: false,
    error: null,
    response,
    completedSearch: { query: 'jamaica news', mode: 'news' },
    isResultsStale: false,
  };
}

function stubMeasuredWidth(width: number) {
  const rect = {
    width, height: 600, top: 0, left: 0,
    right: width, bottom: 600, x: 0, y: 0, toJSON: () => ({}),
  } as DOMRect;
  // jsdom defines the layout method on HTMLElement.prototype, not only Element.
  const impl = function getRect() { return rect; };
  Element.prototype.getBoundingClientRect = impl as typeof Element.prototype.getBoundingClientRect;
  HTMLElement.prototype.getBoundingClientRect = impl as typeof HTMLElement.prototype.getBoundingClientRect;
}

function loadingState(): IntelligentSearchState {
  return { ...responseState(), response: null, completedSearch: null, isLoading: true };
}

afterEach(() => {
  cleanup();
  Element.prototype.getBoundingClientRect = originalElementRect;
  HTMLElement.prototype.getBoundingClientRect = originalHtmlRect;
  globalThis.ResizeObserver = originalResizeObserver;
  Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true, writable: true });
  document.body.style.overflow = '';
});

describe('investigation geometry derives from real requirements', () => {
  it('clamps the inspector instead of letting it vanish mid-resize', () => {
    // 1080 used to render a 288px inspector and leave only 520px of text.
    const at1080 = deriveInvestigationLayout(1080, 288);
    expect(at1080.showInspector).toBe(true);
    expect(at1080.inspectorWidth).toBe(268);
    expect(at1080.readingWidth).toBe(540);

    // The smallest inline inspector appears exactly when 240px still fits.
    const atThreshold = deriveInvestigationLayout(INLINE_INSPECTOR_MIN_WIDTH, 288);
    expect(atThreshold.showInspector).toBe(true);
    expect(atThreshold.inspectorWidth).toBe(240);
    expect(atThreshold.readingWidth).toBe(540);
    expect(deriveInvestigationLayout(INLINE_INSPECTOR_MIN_WIDTH - 1, 288).showInspector).toBe(false);
  });

  it('clamps a requested width to the space the container really has', () => {
    const wide = deriveInvestigationLayout(1136, 360);
    expect(wide.showInspector).toBe(true);
    expect(wide.inspectorWidth).toBe(324);
    expect(wide.readingWidth).toBe(540);

    // Dragging toward the maximum never expels the pane: it stops at the fit.
    const fitMax = deriveInvestigationLayout(1136, 288).maxInspectorWidth;
    expect(fitMax).toBe(324);
    expect(deriveInvestigationLayout(1136, fitMax).showInspector).toBe(true);
    expect(deriveInvestigationLayout(1136, 120).inspectorWidth).toBe(240);
    expect(deriveInvestigationLayout(1600, 360).inspectorWidth).toBe(360);
  });

  it('holds the reading minimum for every arrangement it claims to support', () => {
    for (let width = 0; width <= 2400; width += 7) {
      const layout = deriveInvestigationLayout(width, 288);
      if (layout.showRail && layout.showInspector) {
        expect(layout.readingWidth).toBeGreaterThanOrEqual(540);
      }
    }
  });

  it('measures the results container after it mounts, not the viewport', () => {
    Object.defineProperty(window, 'innerWidth', { value: 1600, configurable: true, writable: true });
    containerWidth = 700;
    stubMeasuredWidth(containerWidth);

    const { rerender } = render(<ResultsWorkspace state={loadingState()} modeConfig={MODE_CONFIG.news} />);
    expect(document.querySelector('[data-region="investigation-rail"]')).toBeNull();

    // Evidence arrives: the container mounts now, long after the first effect.
    rerender(<ResultsWorkspace state={responseState()} modeConfig={MODE_CONFIG.news} />);

    const host = document.querySelector('[data-investigation-container-width]');
    expect(host?.getAttribute('data-investigation-container-width'), 'measured container width').toBe('700');
    expect(document.querySelector('[data-region="investigation-rail"]')).toBeNull();
    expect(document.getElementById('evidence-inspector')).toBeNull();
    expect(screen.getByRole('heading', { name: 'Search evidence' })).toBeTruthy();

    // A later resize is measured through the same observer.
    containerWidth = 1300;
    const observer = ControllableResizeObserver.active[0];
    expect(observer, 'the hook must observe the attached container').toBeTruthy();
    act(() => {
      observer.emit(1300);
    });
    expect(document.querySelector('[data-region="investigation-rail"]')).not.toBeNull();
    expect(document.getElementById('evidence-inspector')).not.toBeNull();
    expect(document.querySelector('[data-region="evidence-inspector"]')).not.toBeNull();
  });

  it('keeps the research lens and scroll context when a citation is inspected', () => {
    Object.defineProperty(window, 'innerWidth', { value: 1600, configurable: true, writable: true });
    containerWidth = 1600;
    stubMeasuredWidth(containerWidth);

    render(<ResultsWorkspace state={responseState()} modeConfig={MODE_CONFIG.news} />);

    const sourcesTab = screen.getByRole('button', { name: /show sources search information/i });
    fireEvent.click(sourcesTab);
    expect(sourcesTab.getAttribute('aria-current')).toBe('page');

    fireEvent.click(screen.getByRole('button', { name: /show cited source: gleaner/i }));

    expect(screen.getByRole('heading', { name: 'Evidence inspector' })).toBeTruthy();
    expect(screen.getByRole('button', { name: /show sources search information/i }).getAttribute('aria-current')).toBe('page');
  });

  it('contains focus and locks page scroll in the narrow dialog, then restores', () => {
    containerWidth = 700;
    stubMeasuredWidth(containerWidth);

    render(<ResultsWorkspace state={responseState()} modeConfig={MODE_CONFIG.news} />);

    const trigger = screen.getByRole('button', { name: /show cited source: gleaner/i });
    trigger.focus();
    fireEvent.click(trigger);

    const dialog = screen.getByRole('dialog', { name: 'Evidence inspector' });
    expect(document.body.style.overflow).toBe('hidden');

    const close = screen.getByRole('button', { name: /close evidence inspector/i });
    const last = screen.getByRole('button', { name: /clear selection/i });
    last.focus();
    fireEvent.keyDown(last, { key: 'Tab' });
    expect(document.activeElement).toBe(close);

    close.focus();
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(last);

    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: 'Evidence inspector' })).toBeNull();
    expect(document.body.style.overflow).toBe('');
    expect(document.activeElement).toBe(trigger);
  });

  it('closes the narrow dialog from the document when focus is outside it', () => {
    containerWidth = 700;
    stubMeasuredWidth(700);
    render(<ResultsWorkspace state={responseState()} modeConfig={MODE_CONFIG.news} />);

    const trigger = screen.getByRole('button', { name: /show cited source: gleaner/i });
    fireEvent.click(trigger);
    expect(screen.getByRole('dialog', { name: 'Evidence inspector' })).toBeTruthy();

    // A viewport change can leave focus on a node that no longer exists; Escape
    // must still close the modal.
    (document.activeElement as HTMLElement | null)?.blur?.();
    fireEvent.keyDown(document, { key: 'Escape' });

    expect(screen.queryByRole('dialog', { name: 'Evidence inspector' })).toBeNull();
    expect(document.body.style.overflow).toBe('');
  });
});
