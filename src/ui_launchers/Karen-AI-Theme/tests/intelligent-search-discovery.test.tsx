import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const { listInvestigations } = vi.hoisted(() => ({ listInvestigations: vi.fn() }));

// These component tests never construct a real transport.
vi.mock('@/lib/api', () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

// The components import `../services/IntelligentSearchApi`; this resolves to
// the same module record, so only the library read is replaced.
vi.mock('../src/plugin_repo/intelligent-search/services/IntelligentSearchApi', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('../src/plugin_repo/intelligent-search/services/IntelligentSearchApi')
  >();
  return {
    ...actual,
    IntelligentSearchApi: { ...actual.IntelligentSearchApi, listInvestigations },
  };
});

import IntelligentSearchPage from '../src/plugin_repo/intelligent-search/IntelligentSearchPage';
import { SearchControlsPanel } from '../src/plugin_repo/intelligent-search/components/SearchControlsPanel';
import { SearchHeader } from '../src/plugin_repo/intelligent-search/components/SearchHeader';
import { ModeSelector } from '../src/plugin_repo/intelligent-search/components/ModeSelector';
import { RecentResearch } from '../src/plugin_repo/intelligent-search/components/RecentResearch';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import type {
  IntelligentSearchResponse,
  IntelligentSearchState,
  SavedInvestigationSummary,
} from '../src/plugin_repo/intelligent-search/types';

function state(overrides: Partial<IntelligentSearchState> = {}): IntelligentSearchState {
  return {
    query: '',
    mode: 'auto',
    options: {},
    isLoading: false,
    error: null,
    response: null,
    completedSearch: null,
    isResultsStale: false,
    ...overrides,
  };
}

function evidence(sourcesCount: number): IntelligentSearchResponse {
  return {
    summary: '',
    query: 'jamaica',
    mode: 'general',
    status: 'ok',
    sources: Array.from({ length: sourcesCount }, (_, index) => ({
      id: `source-${index}`,
      url: `https://example.org/${index}`,
      title: `Source ${index}`,
      snippet: 'Retrieved evidence.',
    })),
    results: [],
  };
}

function savedInvestigation(index: number): SavedInvestigationSummary {
  return {
    id: `investigation-${index}`,
    title: `Saved investigation ${index}`,
    query: `query ${index}`,
    mode: 'news',
    current_revision: index + 1,
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-23T12:30:00Z',
  };
}

const controlsProps = {
  modeConfig: MODE_CONFIG.general,
  onQueryChange: vi.fn(),
  onModeChange: vi.fn(),
  onOptionsChange: vi.fn(),
  onSubmit: vi.fn(),
};

beforeEach(() => {
  listInvestigations.mockReset();
  listInvestigations.mockResolvedValue([]);
});

afterEach(cleanup);

describe('Search capability pills', () => {
  it('renders one pill per configured capability and reports the chosen mode', () => {
    const onModeChange = vi.fn();
    render(<ModeSelector currentMode="auto" onModeChange={onModeChange} />);

    const group = screen.getByRole('group', { name: 'Search capability' });
    const pills = within(group).getAllByRole('button');
    expect(pills).toHaveLength(8);
    expect(pills).toHaveLength(Object.keys(MODE_CONFIG).length);
    for (const config of Object.values(MODE_CONFIG)) {
      expect(within(group).getByRole('button', { name: config.label })).toBeTruthy();
    }

    const selected = within(group).getByRole('button', { name: MODE_CONFIG.auto.label });
    expect(selected.getAttribute('aria-pressed')).toBe('true');
    expect(
      within(group).getByRole('button', { name: MODE_CONFIG.news.label }).getAttribute('aria-pressed'),
    ).toBe('false');

    fireEvent.click(within(group).getByRole('button', { name: MODE_CONFIG.news.label }));
    expect(onModeChange).toHaveBeenCalledTimes(1);
    expect(onModeChange).toHaveBeenCalledWith('news');
  });

  it('keeps every pill inert while a search is running', () => {
    render(<ModeSelector currentMode="general" onModeChange={vi.fn()} disabled />);
    const pills = within(screen.getByRole('group', { name: 'Search capability' })).getAllByRole('button');
    expect(pills.every((pill) => (pill as HTMLButtonElement).disabled)).toBe(true);
  });
});

describe('Search controls panel', () => {
  it('is one composer: no heading block, eyebrow, or duplicate query label', () => {
    render(<SearchControlsPanel {...controlsProps} state={state({ mode: 'general' })} />);
    expect(screen.queryByText('Your search')).toBeNull();
    expect(screen.queryByText('Live query')).toBeNull();
    expect(screen.queryByText('Query')).toBeNull();
    expect(screen.getByRole('group', { name: 'Search capability' })).toBeTruthy();
    expect(screen.getByRole('textbox', { name: 'Search question' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Search' })).toBeTruthy();
  });

  it('discloses advanced settings only through the Options control', () => {
    const onToggleAdvanced = vi.fn();
    const { rerender } = render(
      <SearchControlsPanel
        {...controlsProps}
        state={state({ mode: 'general' })}
        onToggleAdvanced={onToggleAdvanced}
        showAdvanced={false}
      />,
    );

    const options = screen.getByRole('button', { name: /Options/ });
    expect(options.getAttribute('aria-expanded')).toBe('false');
    expect(options.getAttribute('aria-controls')).toBe('search-advanced-controls');
    expect(document.getElementById('search-advanced-controls')).toBeNull();
    expect(screen.queryByLabelText('Max URLs')).toBeNull();

    fireEvent.click(options);
    expect(onToggleAdvanced).toHaveBeenCalledTimes(1);

    rerender(
      <SearchControlsPanel
        {...controlsProps}
        state={state({ mode: 'general' })}
        onToggleAdvanced={onToggleAdvanced}
        showAdvanced
      />,
    );
    expect(document.getElementById('search-advanced-controls')).toBeTruthy();
    expect(screen.getByLabelText('Max URLs')).toBeTruthy();
  });

  it('renders no Options control when disclosure is not wired', () => {
    render(<SearchControlsPanel {...controlsProps} state={state({ mode: 'general' })} />);
    expect(screen.queryByRole('button', { name: /Options/ })).toBeNull();
  });
});

describe('Search header', () => {
  it('claims no status at all before a search runs', () => {
    render(<SearchHeader modeConfig={MODE_CONFIG.auto} state={state()} />);
    expect(screen.getByRole('heading', { name: 'Intelligent Search' })).toBeTruthy();
    expect(screen.queryByText('Ready to search')).toBeNull();
    expect(screen.queryByText('Karen Search')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('reports the retrieved source count once evidence exists', () => {
    render(<SearchHeader modeConfig={MODE_CONFIG.general} state={state({ response: evidence(3) })} />);
    expect(screen.getByRole('status').textContent).toBe('3 sources retrieved');
  });

  it('renders the supplied workspace actions', () => {
    render(
      <SearchHeader
        modeConfig={MODE_CONFIG.general}
        state={state({ response: evidence(1) })}
        actions={<button type="button">Library</button>}
      />,
    );
    expect(screen.getByRole('button', { name: 'Library' })).toBeTruthy();
  });
});

describe('Recent research', () => {
  it('lists only the three most recent investigations and offers the full library', async () => {
    listInvestigations.mockResolvedValue([0, 1, 2, 3].map(savedInvestigation));
    const onViewAll = vi.fn();
    render(<RecentResearch onOpen={vi.fn()} onViewAll={onViewAll} />);

    const section = screen.getByRole('region', { name: 'Recent research' });
    const list = await within(section).findByRole('list');
    const cards = within(list).getAllByRole('button');
    expect(cards).toHaveLength(3);
    expect(within(section).getByText('Saved investigation 0')).toBeTruthy();
    expect(within(section).getByText('Saved investigation 2')).toBeTruthy();
    expect(within(section).queryByText('Saved investigation 3')).toBeNull();
    expect(listInvestigations).toHaveBeenCalledTimes(1);
    expect(listInvestigations).toHaveBeenCalledWith('');

    fireEvent.click(within(section).getByRole('button', { name: 'View all' }));
    expect(onViewAll).toHaveBeenCalledTimes(1);
  });

  it('says plainly that nothing has been saved yet', async () => {
    render(<RecentResearch onOpen={vi.fn()} onViewAll={vi.fn()} />);
    expect(await screen.findByText(
      'Your saved research will appear here after you save a completed investigation.',
    )).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'View all' })).toBeNull();
  });

  it('reports a failed load with an alert and a working retry', async () => {
    listInvestigations.mockRejectedValueOnce(new Error('library unavailable'));
    listInvestigations.mockResolvedValueOnce([savedInvestigation(0)]);
    render(<RecentResearch onOpen={vi.fn()} onViewAll={vi.fn()} />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('library unavailable');

    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Saved investigation 0')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('opens a saved investigation and surfaces a restore failure honestly', async () => {
    listInvestigations.mockResolvedValue([savedInvestigation(0)]);
    const onOpen = vi.fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('The saved investigation could not be restored.'));
    render(<RecentResearch onOpen={onOpen} onViewAll={vi.fn()} />);

    const card = await screen.findByRole('button', { name: /Saved investigation 0/ });
    fireEvent.click(card);
    await waitFor(() => expect(onOpen).toHaveBeenCalledWith('investigation-0'));

    fireEvent.click(card);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('could not be restored');
  });
});

describe('Discovery stage composition', () => {
  it('centers a single composer stage with recent research below it', async () => {
    render(<IntelligentSearchPage />);

    const headline = screen.getByRole('heading', { name: 'What do you want to explore?' });
    expect(headline.className).toContain('text-[32px]');
    expect(headline.className).toContain('font-bold');
    expect(headline.className).toContain('leading-[40px]');
    expect(headline.className).toContain('tracking-tight');

    const stage = headline.closest('div[class*="max-w-3xl"]');
    expect(stage).toBeTruthy();
    expect(stage?.className).toContain('px-4');

    expect(screen.getByRole('group', { name: 'Search capability' })).toBeTruthy();
    expect(screen.getByRole('textbox', { name: 'Search question' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Recent research' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Recent research' })).toBeTruthy();
    expect(await screen.findByText(
      'Your saved research will appear here after you save a completed investigation.',
    )).toBeTruthy();

    // The page-level settings toggle is gone: Options owns the composer.
    expect(screen.queryByRole('button', { name: /Search settings/i })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Intelligent Search' })).toBeNull();
  });
});
