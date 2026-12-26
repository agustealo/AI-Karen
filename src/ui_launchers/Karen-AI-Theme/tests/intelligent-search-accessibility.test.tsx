import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import React from 'react';

const h = vi.hoisted(() => ({ mode: 'discovery' as 'discovery' | 'workspace' }));

vi.mock('../src/plugin_repo/intelligent-search/hooks/useIntelligentSearch', () => ({
  useIntelligentSearch: () => {
    const base = {
      query: 'jamaica news', mode: 'news', options: {}, isLoading: false, error: null,
      completedSearch: { query: 'jamaica news', mode: 'news' }, isResultsStale: false,
    };
    const response = {
      query: 'jamaica news', mode: 'news', status: 'ok',
      sources: [{ id: 's1', url: 'https://example.org/a', title: 'Example', domain: 'example.com' }],
      results: [], citations: [], metadata: { degraded: false },
      diagnostics: { urls: 1, retrieved: 1, chunks: 1 },
    };
    return {
      state: h.mode === 'workspace' ? { ...base, response } : { ...base, response: null },
      modeConfig: { label: 'News', description: 'Recent reporting', resultTabs: ['results', 'sources'] },
      resultModeConfig: { label: 'News', description: 'Recent reporting', resultTabs: ['results', 'sources'] },
      setQuery: () => {}, setMode: () => {}, updateOptions: () => {},
      executeSearch: () => {}, cancelSearch: () => {}, resetSearch: () => {},
      restoreInvestigation: () => {},
    };
  },
}));

vi.mock('../src/plugin_repo/intelligent-search/services/IntelligentSearchApi', () => ({
  IntelligentSearchApi: {
    listInvestigations: vi.fn().mockResolvedValue([]),
    getInvestigation: vi.fn(),
    saveInvestigation: vi.fn(),
  },
}));

import IntelligentSearchPage from '../src/plugin_repo/intelligent-search/IntelligentSearchPage';
import { ResearchLibrary } from '../src/plugin_repo/intelligent-search/components/ResearchLibrary';
import { SearchControlsPanel } from '../src/plugin_repo/intelligent-search/components/SearchControlsPanel';
import { IntelligentSearchApi } from '../src/plugin_repo/intelligent-search/services/IntelligentSearchApi';

const api = vi.mocked(IntelligentSearchApi);
beforeEach(() => { vi.clearAllMocks(); api.listInvestigations.mockResolvedValue([]); });
afterEach(cleanup);

describe('responsive and accessible composition', () => {
  it('discovery is a single main landmark with one h1 and an operable skip link', () => {
    h.mode = 'discovery';
    render(<IntelligentSearchPage />);

    const skip = screen.getByRole('link', { name: /skip to research/i });
    expect(skip.getAttribute('href')).toBe('#intelligent-search-main');

    expect(document.getElementById('intelligent-search-main')).toBeTruthy();
    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0].textContent).toContain('What do you want to explore?');
  });

  it('workspace keeps one h1, the same main target and 44px mobile header actions', () => {
    h.mode = 'workspace';
    render(<IntelligentSearchPage />);

    expect(document.getElementById('intelligent-search-main')).toBeTruthy();
    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0].textContent).toContain('Intelligent Search');

    const library = screen.getByRole('button', { name: 'Library' });
    expect(library.className).toContain('min-h-11');
  });

  it('gives capability pills, the composer submit and Options a 44px mobile target', () => {
    const state = {
      query: '', mode: 'news' as const, options: {}, isLoading: false, error: null, response: null,
    };
    const { container } = render(
      <SearchControlsPanel
        state={state as never}
        modeConfig={{ label: 'News', description: 'Recent reporting', resultTabs: ['results', 'sources'] } as never}
        onQueryChange={() => {}}
        onModeChange={() => {}}
        onOptionsChange={() => {}}
        onSubmit={() => {}}
        onToggleAdvanced={() => {}}
      />,
    );

    const group = screen.getByRole('group', { name: /search capability/i });
    for (const pill of Array.from(group.querySelectorAll('button'))) {
      expect(pill.className).toContain('min-h-11');
    }
    const submit = screen.getByRole('button', { name: /^search$/i });
    expect(submit.className).toContain('min-h-11');
    const options = screen.getByRole('button', { name: /options/i });
    expect(options.className).toContain('min-h-11');
    expect(container.querySelector('[id="search-advanced-controls"]')).toBeNull();
  });

  it('keeps library actions at 44px with explicit labels', async () => {
    api.listInvestigations.mockResolvedValue([
      { id: '11111111-1111-4111-8111-111111111111', title: 'Jamaica briefing', query: 'news', mode: 'news', current_revision: 1, created_at: '', updated_at: '' },
    ] as never);
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);

    const open = await screen.findByRole('button', { name: /open/i });
    expect(open.className).toContain('min-h-11');
    expect(screen.getByRole('button', { name: 'Rename Jamaica briefing' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete Jamaica briefing' }).className).toContain('min-w-11');
  });
});
