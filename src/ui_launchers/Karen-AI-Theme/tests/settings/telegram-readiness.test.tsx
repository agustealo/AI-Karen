import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

import ChannelsSettings from '@/components/settings/ChannelsSettings';
import { apiClient, ApiError } from '@/lib/api';

const auth = {
  isAuthenticated: true,
  isLoading: false,
  user: {
    tenant_id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
    user_id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
    roles: ['admin'] as string[],
  },
};

vi.mock('@/lib/useAuth', () => ({
  useAuth: () => auth,
}));

vi.mock('@/lib/api', () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));

const telegramChannel = {
  connection_id: 'dddddddd-dddd-dddd-dddd-dddddddddddd',
  installation_id: 'telegram-bot',
  provider_id: null,
  active_consent_provider_ids: [] as string[],
  availability: 'unavailable' as const,
  last_observed_phase: null,
  live_connected: false,
  qr_available: false,
  provider_unlinked: false,
};

const readinessPath = '/api/channels/personal/connections/' +
  telegramChannel.connection_id + '/telegram-readiness';

const disconnectedEvidence = {
  host_enabled: true,
  installation_available: true,
  connection_enabled: false,
  connection_revision: 3,
  credential_reference_recorded: true,
  bot_ownership_recorded: false,
  registration_claim_state: 'absent',
  registration_claim_revision_matches: false,
  registration_claim_expired: false,
  ingress_mode: 'none',
  linked_identity_count: 0,
  round_trip_observed: false,
  round_trip_evidence: {
    correlation_id: null,
    inbound_status: null,
    outbound_status: null,
    provider_send_receipt: false,
  },
  connected: false,
  evidence_basis: 'host_persisted_lineage_only',
  provider_live_verified: false,
};

const connectedEvidence = {
  ...disconnectedEvidence,
  connection_enabled: true,
  bot_ownership_recorded: true,
  registration_claim_state: 'verified',
  registration_claim_revision_matches: true,
  ingress_mode: 'webhook',
  linked_identity_count: 1,
  round_trip_observed: true,
  round_trip_evidence: {
    correlation_id: '1b3c5d7e-9f01-4a2b-8c3d-5e6f708a9b0c',
    inbound_status: 'completed',
    outbound_status: 'sent',
    provider_send_receipt: true,
  },
  connected: true,
};

function mockBackend(inventory: unknown, readiness: unknown) {
  vi.mocked(apiClient.get).mockImplementation(async (path) => {
    if (path === '/api/channels/personal/connections') {
      return inventory;
    }
    if (path === readinessPath) {
      return readiness;
    }
    throw new Error('Unexpected backend request');
  });
}

beforeEach(() => {
  auth.isAuthenticated = true;
  auth.isLoading = false;
  auth.user.roles = ['admin'];
  vi.mocked(apiClient.get).mockResolvedValue({ connections: [] });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

async function openReadiness(): Promise<void> {
  render(<ChannelsSettings />);
  const button = await screen.findByRole('button', { name: 'Check Telegram readiness' });
  fireEvent.click(button);
  await waitFor(() => {
    expect(vi.mocked(apiClient.get)).toHaveBeenCalledWith(readinessPath);
  });
}

describe('KTELEGRAM-LOCAL-01 Telegram readiness projection', () => {
  it('projects orthogonal durable evidence with an honest next-step hint', async () => {
    mockBackend({ connections: [telegramChannel] }, disconnectedEvidence);
    await openReadiness();
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Not connected');
    expect(status.textContent).toContain('no live provider check was performed');
    expect(status.textContent).toContain('Connection: Disabled (revision 3)');
    expect(status.textContent).toContain('Webhook registration claim: absent');
    expect(status.textContent).toContain('Ingress mode: None registered');
    expect(status.textContent).toContain('Linked Telegram accounts: 0');
    expect(status.textContent).toContain('Round trip: No completed exchange recorded');
    expect(status.textContent).toContain('Next: activate this connection');
  });

  it('shows connected only with the full durable evidence chain and no next step', async () => {
    mockBackend({ connections: [telegramChannel] }, connectedEvidence);
    await openReadiness();
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Connected (durable evidence)');
    expect(status.textContent).toContain('Ingress mode: webhook');
    expect(status.textContent).toContain('provider send acknowledged');
    expect(status.textContent).not.toContain('Next:');
  });

  it('rejects a connected claim that lacks its evidence chain', async () => {
    mockBackend(
      { connections: [telegramChannel] },
      { ...disconnectedEvidence, connected: true },
    );
    await openReadiness();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Telegram readiness could not be read');
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('rejects a polling ingress claim while polling is unimplemented', async () => {
    mockBackend(
      { connections: [telegramChannel] },
      {
        ...connectedEvidence,
        ingress_mode: 'polling',
      },
    );
    await openReadiness();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Telegram readiness could not be read');
  });

  it('reports authorization failure without any status claim', async () => {
    vi.mocked(apiClient.get).mockImplementation(async (path) => {
      if (path === '/api/channels/personal/connections') {
        return { connections: [telegramChannel] };
      }
      if (path === readinessPath) {
        throw new ApiError(403, 'denied');
      }
      throw new Error('Unexpected backend request');
    });
    await openReadiness();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('not authorized for this account or connection');
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('hides readiness controls for non-admin operators', async () => {
    auth.user.roles = ['member'];
    mockBackend({ connections: [telegramChannel] }, connectedEvidence);
    render(<ChannelsSettings />);
    await screen.findByText(telegramChannel.installation_id);
    expect(screen.queryByRole('button', { name: 'Check Telegram readiness' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Inspect Telegram webhook' })).toBeNull();
    expect(vi.mocked(apiClient.get)).not.toHaveBeenCalledWith(readinessPath);
  });

  it('guides webhook registration after activation', async () => {
    mockBackend(
      { connections: [telegramChannel] },
      {
        ...disconnectedEvidence,
        connection_enabled: true,
        bot_ownership_recorded: true,
      },
    );
    await openReadiness();
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Next: register the webhook');
  });

  it('guides account linking after verified webhook registration', async () => {
    mockBackend(
      { connections: [telegramChannel] },
      {
        ...connectedEvidence,
        linked_identity_count: 0,
        round_trip_observed: false,
        round_trip_evidence: {
          correlation_id: null,
          inbound_status: null,
          outbound_status: null,
          provider_send_receipt: false,
        },
        connected: true,
      },
    );
    await openReadiness();
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Next: send the /link command');
  });

  it('guides a test message after linking but before any round trip', async () => {
    mockBackend(
      { connections: [telegramChannel] },
      {
        ...connectedEvidence,
        round_trip_observed: false,
        round_trip_evidence: {
          correlation_id: null,
          inbound_status: null,
          outbound_status: null,
          provider_send_receipt: false,
        },
        connected: true,
      },
    );
    await openReadiness();
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Next: send a test message');
  });
});
