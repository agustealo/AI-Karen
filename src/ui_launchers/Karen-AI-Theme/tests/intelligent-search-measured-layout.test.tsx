import { describe, expect, it, afterEach, beforeEach } from 'vitest';
import { act, cleanup, render, screen, fireEvent } from '@testing-library/react';
import React from 'react';

import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import {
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
  it('never shows the inspector when the reading column would drop below 540px', () => {
    // 1080 was the rejected constant: rail + inspector leaves 520px of text.
    const at1080 = deriveInvestigationLayout(1080, 288);
    expect(at1080.showInspector).toBe(false);
    expect(at1080.readingWidth).toBeGreaterThanOrEqual(540);

    // The default inspector becomes affordable exactly when 540px of text fits.
    const atThreshold = deriveInvestigationLayout(RAIL_MIN_WIDTH + 288, 288);
    expect(atThreshold.showInspector).toBe(true);
    expect(atThreshold.readingWidth).toBe(540);
    expect(deriveInvestigationLayout(RAIL_MIN_WIDTH + 287, 288).showInspector).toBe(false);
  });

  it('responds to the inspector width the user actually chose', () => {
    expect(deriveInvestigationLayout(1136, 288).showInspector).toBe(true);
    expect(deriveInvestigationLayout(1136, 360).showInspector).toBe(false);
    expect(deriveInvestigationLayout(1136, 360).readingWidth).toBeGreaterThanOrEqual(540);
    expect(deriveInvestigationLayout(1136, 120).inspectorWidth).toBe(240);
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
});
