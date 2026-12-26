import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import React from 'react';

vi.mock('../src/plugin_repo/intelligent-search/services/IntelligentSearchApi', () => ({
  IntelligentSearchApi: {
    listInvestigations: vi.fn(),
    renameInvestigation: vi.fn(),
    deleteInvestigation: vi.fn(),
  },
}));

import { ResearchLibrary } from '../src/plugin_repo/intelligent-search/components/ResearchLibrary';
import { IntelligentSearchApi } from '../src/plugin_repo/intelligent-search/services/IntelligentSearchApi';
import type { SavedInvestigationSummary } from '../src/plugin_repo/intelligent-search/types';

const api = vi.mocked(IntelligentSearchApi);

function summary(overrides: Partial<SavedInvestigationSummary> = {}): SavedInvestigationSummary {
  return {
    id: '11111111-1111-4111-8111-111111111111',
    title: 'Jamaica briefing',
    query: 'latest Jamaica news',
    mode: 'news',
    current_revision: 2,
    created_at: '2026-12-24T10:00:00Z',
    updated_at: '2026-12-24T11:00:00Z',
    ...overrides,
  } as SavedInvestigationSummary;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listInvestigations.mockResolvedValue([]);
});

afterEach(cleanup);

describe('research library presentation', () => {
  it('presents saved investigations as a responsive card grid with a truthful count', async () => {
    api.listInvestigations.mockResolvedValue([
      summary(),
      summary({ id: '22222222-2222-4222-8222-222222222222', title: 'Kingston weather', query: 'weather in Kingston', mode: 'weather', current_revision: 1 }),
    ]);
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);

    expect(await screen.findByText('2 saved investigations')).toBeTruthy();
    expect(screen.getByText('Jamaica briefing')).toBeTruthy();
    expect(screen.getByText('Kingston weather')).toBeTruthy();
    expect(screen.getByText(/news · revision 2/)).toBeTruthy();

    const list = screen.getByRole('list');
    expect(list.className).toContain('xl:grid-cols-3');
  });

  it('states honestly when the library is empty', async () => {
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);
    expect(await screen.findByText('No saved investigations yet.')).toBeTruthy();
  });

  it('surfaces a load failure and retries the same search', async () => {
    api.listInvestigations
      .mockRejectedValueOnce(new Error('library unavailable'))
      .mockResolvedValueOnce([summary()]);
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);

    expect(await screen.findByText('library unavailable')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));

    expect(await screen.findByText('1 saved investigation')).toBeTruthy();
    expect(api.listInvestigations).toHaveBeenCalledTimes(2);
  });

  it('renames through the canonical API and reflects the authoritative result', async () => {
    api.listInvestigations.mockResolvedValue([summary()]);
    api.renameInvestigation.mockResolvedValue(summary({ title: 'Updated briefing', current_revision: 3 }) as never);
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Rename Jamaica briefing' }));
    const input = screen.getByLabelText('Investigation title');
    fireEvent.change(input, { target: { value: 'Updated briefing' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.renameInvestigation).toHaveBeenCalledWith('11111111-1111-4111-8111-111111111111', 'Updated briefing', '2026-12-24T11:00:00Z');
    expect(await screen.findByText('Updated briefing')).toBeTruthy();
  });

  it('never deletes before explicit confirmation', async () => {
    api.listInvestigations.mockResolvedValue([summary()]);
    api.deleteInvestigation.mockResolvedValue(true);
    render(<ResearchLibrary onClose={() => {}} onOpen={async () => {}} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Delete Jamaica briefing' }));
    expect(api.deleteInvestigation).not.toHaveBeenCalled();
    expect(screen.getByText('Delete this investigation permanently?')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /confirm delete/i }));
    await waitFor(() => expect(api.deleteInvestigation).toHaveBeenCalledWith('11111111-1111-4111-8111-111111111111'));
    await waitFor(() => expect(screen.queryByText('Jamaica briefing')).toBeNull());
  });

  it('opens an investigation through the restore callback', async () => {
    api.listInvestigations.mockResolvedValue([summary()]);
    const onOpen = vi.fn(async () => {});
    render(<ResearchLibrary onClose={() => {}} onOpen={onOpen} />);

    fireEvent.click(await screen.findByRole('button', { name: /open/i }));
    await waitFor(() => expect(onOpen).toHaveBeenCalledWith('11111111-1111-4111-8111-111111111111'));
  });
});
