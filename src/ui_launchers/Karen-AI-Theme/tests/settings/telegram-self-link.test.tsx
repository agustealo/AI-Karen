import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

import TelegramSelfLink from '@/components/settings/TelegramSelfLink';
import { apiClient, ApiError } from '@/lib/api';

vi.mock('@/lib/api', () => ({
  apiClient: { post: vi.fn(), get: vi.fn() },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));

const CONN_ID = 'cccccccc-cccc-cccc-cccc-cccccccccccc';
const OTHER_ID = 'dddddddd-dddd-dddd-dddd-dddddddddddd';
const TOKEN = 'b'.repeat(43);
const COMMAND = '/link ' + TOKEN;
const INVENTORY_ENDPOINT = '/api/channels/identity/telegram/connections';
const CHALLENGE_ENDPOINT = `/api/channels/identity/telegram/connections/${CONN_ID}/challenge`;
const challenge = {
  challenge_id: 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee',
  command: COMMAND,
  expires_in_seconds: 600,
};
const STATUS_ENDPOINT = `/api/channels/identity/telegram/connections/${CONN_ID}/challenges/${challenge.challenge_id}/status`;

function enterConnection(value = CONN_ID) {
  fireEvent.change(screen.getByLabelText('Telegram connection UUID'), {
    target: { value },
  });
}

beforeEach(() => {
  vi.mocked(apiClient.post).mockResolvedValue(challenge);
  vi.mocked(apiClient.get).mockResolvedValue({
    challenge_id: challenge.challenge_id,
    status: 'pending',
    evidence_basis: 'host_link_challenge_ledger',
    current_binding_verified: false,
    delivery_verified: false,
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.resetAllMocks();
});

describe('Telegram Bot single-use consumer self-link', () => {
  it('does not auto-fetch on mount and loads enabled bots only on explicit click', async () => {
    render(<TelegramSelfLink />);
    expect(apiClient.get).not.toHaveBeenCalled();
    expect(apiClient.post).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('Available Telegram connections')).toBeNull();

    vi.mocked(apiClient.get).mockResolvedValueOnce({
      connections: [{ connection_id: CONN_ID, connection_revision: 2 }],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Load enabled Telegram bots' }));
    await waitFor(() => expect(apiClient.get).toHaveBeenCalledWith(INVENTORY_ENDPOINT));

    const picker = await screen.findByLabelText('Available Telegram connections');
    fireEvent.change(picker, { target: { value: CONN_ID } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time link command' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(CHALLENGE_ENDPOINT, {}));
    expect(await screen.findByLabelText('One-time Telegram link command')).toBeTruthy();
    expect(screen.getByText(COMMAND)).toBeTruthy();
  });

  it('handles clipboard copy and clipboard denial gracefully', async () => {
    const copyOk = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: copyOk },
    });
    render(<TelegramSelfLink />);
    enterConnection();
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time link command' }));
    expect(await screen.findByText(COMMAND)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Copy link command' }));
    await waitFor(() => expect(copyOk).toHaveBeenCalledWith(COMMAND));
    expect(await screen.findByText(/Clear your clipboard/)).toBeTruthy();

    const copyDenied = vi.fn().mockRejectedValue(new Error('denied'));
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: copyDenied },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Copy link command' }));
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Clipboard permission was denied',
    );
  });

  it('checks challenge status and clears the one-time command when non-pending', async () => {
    render(<TelegramSelfLink />);
    enterConnection();
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time link command' }));
    expect(await screen.findByText(COMMAND)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Check link status' }));
    await waitFor(() => expect(apiClient.get).toHaveBeenCalledWith(STATUS_ENDPOINT));
    expect(screen.getByText(COMMAND)).toBeTruthy();

    vi.mocked(apiClient.get).mockResolvedValueOnce({
      challenge_id: challenge.challenge_id,
      status: 'consumed',
      evidence_basis: 'host_link_challenge_ledger',
      current_binding_verified: false,
      delivery_verified: false,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check link status' }));
    expect(await screen.findByText(/historical ledger evidence/)).toBeTruthy();
    expect(screen.queryByText(COMMAND)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy link command' })).toBeNull();
  });

  it('expires the command after TTL and redacts API error payloads', async () => {
    const timer = vi.spyOn(window, 'setTimeout');
    render(<TelegramSelfLink />);
    enterConnection();
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time link command' }));
    expect(await screen.findByText(COMMAND)).toBeTruthy();

    const expiry = timer.mock.calls.find((args) => args[1] === 600_000);
    expect(expiry).toBeDefined();
    await act(async () => {
      const cb = expiry?.[0];
      if (typeof cb === 'function') cb();
    });
    expect(screen.queryByText(COMMAND)).toBeNull();
    timer.mockRestore();

    enterConnection(OTHER_ID);
    vi.mocked(apiClient.post).mockRejectedValueOnce(new ApiError(403, 'vault://secret'));
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time link command' }));
    expect((await screen.findByRole('alert')).textContent).toContain(
      'not authorized for linking',
    );
    expect(screen.queryByText(/vault:\/\/secret/)).toBeNull();
  });
});
