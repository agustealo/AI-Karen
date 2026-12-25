import { describe, expect, it, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup, within } from '@testing-library/react';
import React from 'react';

import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import type { IntelligentSearchResponse, IntelligentSearchState } from '../src/plugin_repo/intelligent-search/types';

afterEach(() => {
  cleanup();
  setViewport(1024);
});

function setViewport(width: number) {
  Object.defineProperty(window, 'innerWidth', { value: width, configurable: true, writable: true });
}

const response = {
  summary: '',
  query: 'jamaica news',
  mode: 'news',
  status: 'success',
  runtimeAnswer: { text: 'A grounded answer.', provider: 'searxng', model: 'synthesis' },
  citations: [{ title: 'Gleaner', url: 'https://jamaica-gleaner.com/a' }],
  sources: [
    {
      id: 's1',
      url: 'https://jamaica-gleaner.com/a',
      title: 'Gleaner',
      domain: 'jamaica-gleaner.com',
      evidence_level: 'fetched_page',
      publishedDate: '2026-12-20',
      snippet: 'Bounded retrieved preview text.',
    },
  ],
  results: [],
  metadata: { provider: 'searxng', degraded: false },
  diagnostics: { mode: 'news', urlsFound: 1, pagesCrawled: 1, chunksProduced: 1, latencyMs: 10 },
} as unknown as IntelligentSearchResponse;

function stateWith(): IntelligentSearchState {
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

function citationTrigger(): HTMLElement {
  return screen.getByRole('button', { name: /show cited source: gleaner/i });
}

describe('citation opens the unified evidence inspector', () => {
  it('opens the side inspector with the selected source, metadata and focus', () => {
    setViewport(1600);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);

    const trigger = citationTrigger();
    trigger.focus();
    fireEvent.click(trigger);

    const inspector = document.getElementById('evidence-inspector');
    expect(inspector).toBeTruthy();
    const scope = within(inspector as HTMLElement);
    expect(scope.getByText('Selected source')).toBeTruthy();
    expect(scope.getByRole('heading', { name: 'Gleaner' })).toBeTruthy();
    expect(scope.getByText(/Evidence:/)).toBeTruthy();
    expect(scope.getByText(/2026-12-20/)).toBeTruthy();
    expect(scope.getByText('Bounded retrieved preview text.')).toBeTruthy();

    const openLink = scope.getByRole('link', { name: /open source/i });
    expect(openLink.getAttribute('href')).toBe('https://jamaica-gleaner.com/a');
    expect(document.activeElement).toBe(inspector);

    expect(screen.getByText(/Evidence inspector opened for Gleaner/)).toBeTruthy();
  });

  it('closes with Escape and returns focus to the triggering citation', () => {
    setViewport(1600);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);

    const trigger = citationTrigger();
    trigger.focus();
    fireEvent.click(trigger);
    const inspector = document.getElementById('evidence-inspector');
    expect(inspector).toBeTruthy();

    fireEvent.keyDown(inspector as HTMLElement, { key: 'Escape' });

    expect(document.getElementById('evidence-inspector')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('uses the accessible dialog when the inspector column cannot fit', () => {
    setViewport(900);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);

    fireEvent.click(citationTrigger());

    const dialog = screen.getByRole('dialog', { name: /evidence inspector/i });
    expect(within(dialog).getByText('Selected source')).toBeTruthy();
    expect(document.activeElement).toBe(dialog);

    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: /evidence inspector/i })).toBeNull();
  });
});
