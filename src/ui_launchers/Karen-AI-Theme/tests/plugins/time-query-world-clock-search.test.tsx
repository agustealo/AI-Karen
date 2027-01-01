import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { WorldClockSearch } from '../../src/plugin_repo/time-query/components/WorldClockSearch';
import type { TimePayload } from '../../src/plugin_repo/time-query/types';

function makeWorldTimePayload(overrides: Partial<TimePayload> = {}): TimePayload {
  return {
    status: 'success',
    mode: 'world_time',
    source: 'system_clock',
    provider: 'system_clock',
    provider_status: 'ok',
    external_sync: { checked: false, available: false, provider: null, offset_ms: null },
    source_detail: { clock: 'local_os_clock', timezone_source: 'zoneinfo', storage: 'stateless' },
    timestamp: '2026-12-31T23:38:00+02:00',
    timestamp_unix: 1798753080,
    timestamp_utc: '2026-12-31T21:38:00+00:00',
    iso: '2026-12-31T23:38:00+02:00',
    formatted: '2026-12-31 23:38:00 CAT',
    date: '2026-12-31',
    time: '23:38:00',
    weekday: 'Thursday',
    month: 'December',
    year: 2026,
    timezone: 'CAT',
    resolved_timezone: 'Africa/Lusaka',
    utc_offset: '+02:00',
    resolution_meta: {
      query: 'Lusaka',
      resolvedTimezone: 'Africa/Lusaka',
      label: 'Lusaka',
      isAmbiguousDefault: false,
      resolutionType: 'alias',
    },
    ...overrides,
  };
}

describe('WorldClockSearch', () => {
  it('adds clocks using the canonical IANA timezone instead of the short abbreviation', async () => {
    const onSearch = vi.fn().mockResolvedValue(makeWorldTimePayload());
    const onAddClock = vi.fn().mockResolvedValue(undefined);

    render(<WorldClockSearch onSearch={onSearch} onAddClock={onAddClock} />);

    fireEvent.change(screen.getByPlaceholderText(/Tokyo, Lusaka/i), {
      target: { value: 'Lusaka' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Lookup' }));

    await waitFor(() => {
      expect(screen.getByText('Africa/Lusaka (CAT)')).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Add to Clocks' }));

    await waitFor(() => {
      expect(onAddClock).toHaveBeenCalledExactlyOnceWith('Africa/Lusaka');
    });
  });

  it('falls back to resolved_timezone when resolution_meta is absent', async () => {
    const onSearch = vi.fn().mockResolvedValue(
      makeWorldTimePayload({ resolution_meta: undefined }),
    );
    const onAddClock = vi.fn().mockResolvedValue(undefined);

    render(<WorldClockSearch onSearch={onSearch} onAddClock={onAddClock} />);

    fireEvent.change(screen.getByPlaceholderText(/Tokyo, Lusaka/i), {
      target: { value: 'Zambia' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Lookup' }));

    await waitFor(() => {
      expect(screen.getByText('Africa/Lusaka (CAT)')).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Add to Clocks' }));

    await waitFor(() => {
      expect(onAddClock).toHaveBeenCalledExactlyOnceWith('Africa/Lusaka');
    });
  });

  it('displays add-clock errors inline instead of causing an unhandled rejection', async () => {
    const onSearch = vi.fn().mockResolvedValue(makeWorldTimePayload());
    const onAddClock = vi.fn().mockRejectedValue(new Error("Unknown timezone or location 'CAT'"));

    render(<WorldClockSearch onSearch={onSearch} onAddClock={onAddClock} />);

    fireEvent.change(screen.getByPlaceholderText(/Tokyo, Lusaka/i), {
      target: { value: 'Lusaka' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Lookup' }));

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Add to Clocks' })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Add to Clocks' }));

    await waitFor(() => {
      expect(screen.getByText("Unknown timezone or location 'CAT'")).toBeTruthy();
    });
  });
});
