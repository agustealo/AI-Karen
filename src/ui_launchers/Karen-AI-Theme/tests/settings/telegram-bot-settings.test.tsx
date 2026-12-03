import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

import TelegramBotSettings from '@/components/settings/TelegramBotSettings';
import { apiClient, ApiError } from '@/lib/api';

const { auth } = vi.hoisted(() => ({
  auth: {
    isAuthenticated: true,
    isLoading: false,
    user: {
      tenant_id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
      user_id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
    },
  },
}));

vi.mock('@/lib/useAuth', () => ({ useAuth: () => auth }));
vi.mock('@/lib/api', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));

const ENDPOINT = '/api/channels/personal/operator/telegram/connections';
const CONN_ID = 'cccccccc-cccc-cccc-cccc-cccccccccccc';
const VAULT_HANDLE = 'vault://11111111-1111-1111-1111-111111111111';
const disabledConn = { connection_id: CONN_ID, connection_revision: 1, enabled: false };
const enabledConn = { connection_id: CONN_ID, connection_revision: 2, enabled: true };

beforeEach(() => {
  auth.isAuthenticated = true;
  auth.isLoading = false;
  auth.user.tenant_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
  auth.user.user_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';
  vi.mocked(apiClient.get).mockResolvedValue({ connections: [] });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe('governed Telegram Bot operator settings', () => {
  it('loads persisted tenant inventory without claiming live connectivity', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ connections: [disabledConn] });
    render(<TelegramBotSettings />);
    expect(await screen.findByText(CONN_ID)).toBeTruthy();
    expect(screen.getByText('Disabled locally')).toBeTruthy();
    expect(apiClient.get).toHaveBeenCalledWith(ENDPOINT);
    expect(apiClient.post).not.toHaveBeenCalled();
  });

  it('rejects raw bot tokens and colon account IDs client-side and provisions disabled connection via Vault handle', async () => {
    vi.mocked(apiClient.post).mockResolvedValue({
      connection_id: CONN_ID,
      installation_id: 'telegram-bot',
      enabled: false,
      revision: 1,
      operational: false,
    });
    render(<TelegramBotSettings />);
    expect(await screen.findByText(/No Telegram Bot connections found/)).toBeTruthy();

    const accountInput = screen.getByLabelText('Telegram Bot Account ID');
    const vaultInput = screen.getByLabelText('Identity Vault Credential Reference');
    const provisionBtn = screen.getByRole('button', {
      name: 'Provision disabled bot',
    }) as HTMLButtonElement;

    fireEvent.change(accountInput, { target: { value: '123456:ABC-raw-token' } });
    fireEvent.change(vaultInput, { target: { value: VAULT_HANDLE } });
    expect(provisionBtn.disabled).toBe(true);
    expect(apiClient.post).not.toHaveBeenCalled();

    fireEvent.change(accountInput, { target: { value: '123456789' } });
    fireEvent.change(vaultInput, { target: { value: '123456:ABC-raw-token' } });
    expect(provisionBtn.disabled).toBe(true);

    fireEvent.change(vaultInput, { target: { value: VAULT_HANDLE } });
    expect(provisionBtn.disabled).toBe(false);
    fireEvent.click(provisionBtn);

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(ENDPOINT, {
      provider_account_id: '123456789',
      credential_handle: VAULT_HANDLE,
    }));
    expect(await screen.findByText(/Provisioned disabled connection/)).toBeTruthy();
    expect((vaultInput as HTMLInputElement).value).toBe('');
  });

  it('activates, registers webhook, inspects webhook/reconciliation, verifies claim, recovers inbox, and deactivates', async () => {
    vi.mocked(apiClient.get)
      .mockResolvedValueOnce({ connections: [disabledConn] })
      .mockResolvedValueOnce({ connections: [enabledConn] })
      .mockResolvedValueOnce({
        registered: true,
        path_matches: true,
        pending_update_count: 2,
        provider_reported_error: false,
        endpoint_origin_verified: false,
      })
      .mockResolvedValueOnce({
        claim_state: 'uncertain',
        claim_revision_matches: true,
        claim_expired: true,
        bot_identity_owner_verified: true,
        provider_url_matches: true,
        provider_webhook_registered: true,
        live_connected: false,
        claim_released: false,
        reconciliation_authorized: false,
      })
      .mockResolvedValueOnce({
        connections: [{ connection_id: CONN_ID, connection_revision: 3, enabled: false }],
      });

    vi.mocked(apiClient.post)
      .mockResolvedValueOnce({
        connection_id: CONN_ID,
        installation_id: 'telegram-bot',
        enabled: true,
        revision: 2,
        provider_identity_verified_at_activation: true,
        webhook_registration_verified: false,
        live_connected: false,
      })
      .mockResolvedValueOnce({
        provider_registration_verified: true,
        live_connected: false,
      })
      .mockResolvedValueOnce({
        claim_verified: true,
        claim_released: false,
        bot_ownership_released: false,
        live_connected: false,
      })
      .mockResolvedValueOnce({
        scheduled_count: 3,
        execution_verified: false,
        provider_delivery_verified: false,
        live_connected: false,
      })
      .mockResolvedValueOnce({
        connection_id: CONN_ID,
        installation_id: 'telegram-bot',
        enabled: false,
        revision: 3,
        provider_unlink_verified: false,
        credential_erasure_verified: false,
        live_connected: false,
      });

    render(<TelegramBotSettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Activate connection' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      `${ENDPOINT}/${CONN_ID}/activate`,
      { expected_revision: 1 },
    ));
    expect(await screen.findByText(/Enabled locally/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Register webhook' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      `${ENDPOINT}/${CONN_ID}/webhook`,
      { expected_revision: 2 },
    ));

    fireEvent.click(screen.getByRole('button', { name: 'Inspect webhook' }));
    expect(await screen.findByText(/Pending updates: 2/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Inspect reconciliation' }));
    expect(await screen.findByText(/Claim state:/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Verify / quarantine claim' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      `${ENDPOINT}/${CONN_ID}/reconciliation/verify`,
      { expected_revision: 2 },
    ));

    fireEvent.click(screen.getByRole('button', { name: 'Recover inbox' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      `${ENDPOINT}/${CONN_ID}/inbox/recover`,
      { expected_revision: 2, limit: 100 },
    ));
    expect(await screen.findByText(/Scheduled 3 durable inbound item/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Deactivate connection' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith(
      `${ENDPOINT}/${CONN_ID}/deactivate`,
      { expected_revision: 2 },
    ));
    expect(await screen.findByText('Disabled locally')).toBeTruthy();
  });

  it('shows unavailable alert on 503 and resets state on principal change', async () => {
    vi.mocked(apiClient.get)
      .mockRejectedValueOnce(new ApiError(503, 'Host off'))
      .mockResolvedValueOnce({ connections: [] });
    const view = render(<TelegramBotSettings />);
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Telegram host service is unavailable',
    );
    expect(screen.queryByText(/No Telegram Bot connections found/)).toBeNull();

    auth.user.tenant_id = 'dddddddd-dddd-dddd-dddd-dddddddddddd';
    view.rerender(<TelegramBotSettings />);
    expect(await screen.findByText(/No Telegram Bot connections found/)).toBeTruthy();
    expect(apiClient.get).toHaveBeenCalledTimes(2);
  });
});
