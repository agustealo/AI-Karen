import { describe, expect, it, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import React from 'react';

import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { SearchControlsPanel } from '../src/plugin_repo/intelligent-search/components/SearchControlsPanel';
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
    { id: 's1', url: 'https://jamaica-gleaner.com/a', title: 'Gleaner', domain: 'jamaica-gleaner.com' },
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

describe('investigation three-region layout', () => {
  it('renders left navigation, a bounded reading column and the inspector at wide widths', () => {
    setViewport(1600);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);

    expect(screen.getByRole('navigation', { name: /investigation sections/i })).toBeTruthy();

    const inspector = document.getElementById('evidence-inspector');
    expect(inspector).toBeTruthy();
    expect(inspector?.getAttribute('style') ?? '').toContain('288px');

    const answerHeading = screen.getByRole('heading', { name: 'Answer' });
    expect(answerHeading.className).toContain('text-2xl');
    const answerBody = screen.getByText('A grounded answer.');
    expect(answerBody.className).toContain('text-base');

    expect(screen.queryByRole('button', { name: /research tools/i })).toBeNull();
  });

  it('keeps sections reachable without the inspector at narrow widths', () => {
    setViewport(900);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);

    expect(document.getElementById('evidence-inspector')).toBeNull();
    expect(screen.getByRole('navigation', { name: /investigation sections/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /show sources search information/i })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /hide details/i })).toBeNull();
  });

  it('renders the three-region inspector at 1136px (1440px desktop minus shell sidebar)', () => {
    setViewport(1136);
    render(<ResultsWorkspace state={stateWith()} modeConfig={MODE_CONFIG.news} />);
    expect(screen.getByRole('navigation', { name: /investigation sections/i })).toBeTruthy();
    expect(document.getElementById('evidence-inspector')).toBeTruthy();
  });

  it('compacts SearchControlsPanel into a single-row contextual query bar during investigation', () => {
    render(
      <SearchControlsPanel
        state={stateWith()}
        modeConfig={MODE_CONFIG.news}
        onQueryChange={() => {}}
        onModeChange={() => {}}
        onOptionsChange={() => {}}
        onSubmit={() => {}}
        onToggleAdvanced={() => {}}
        compact
      />
    );
    const input = screen.getByLabelText('Search question');
    expect(input.getAttribute('rows')).toBe('1');
    expect(screen.getByRole('button', { name: 'Options' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Search' })).toBeTruthy();
  });
});
