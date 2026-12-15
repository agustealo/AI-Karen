import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PersonalModelCredentials from '@/components/settings/PersonalModelCredentials';

const mocks = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), delete: vi.fn(), current: vi.fn(() => true),
}));
vi.mock('@/lib/api', () => ({
  apiClient: { get: mocks.get, post: mocks.post, delete: mocks.delete },
  captureApiPrincipalScope: (tenant_id: string, user_id: string) => ({ tenant_id, user_id, revision: 1 }),
  isCurrentApiPrincipalScope: mocks.current,
  ApiError: class ApiError extends Error { status = 409; },
}));

const provider = {
  id: 'openai', display_name: 'OpenAI', provider_type: 'external',
  enabled: true, chat_enabled: true, authentication_type: 'api_key' as const, models: [],
};
const row = {
  id: '00000000-0000-4000-8000-000000000003', provider: 'openai',
  status: 'active', masked_hint: '••••1234', runtime_authorized: false,
};
const scope = { tenant_id: 'tenant-a', user_id: 'user-a', revision: 1 };
const list = (credentials: unknown[]) => ({ credentials, offset: 0, limit: 50 });
const mount = () => render(<PersonalModelCredentials tenantId="tenant-a" userId="user-a" provider={provider} />);

describe('personal provider credential storage', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mocks.current.mockReturnValue(true);
    mocks.get.mockResolvedValue(list([]));
  });

  it('saves only the owner credential, never shared configuration, then refreshes', async () => {
    mocks.get.mockResolvedValueOnce(list([])).mockResolvedValueOnce(list([row]));
    mocks.post.mockResolvedValueOnce(row);
    mount();
    await screen.findByText('No personal credentials on this page.');
    fireEvent.change(screen.getByLabelText('Personal OpenAI API key'), { target: { value: 'synthetic-key-1234' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify and save personal key' }));
    await screen.findByText('openai · active · ••••1234');
    expect(mocks.post).toHaveBeenCalledExactlyOnceWith('/api/settings/model/credentials', {
      provider: 'openai', api_key: 'synthetic-key-1234',
    }, { redirect: 'error' }, scope);
    expect(screen.getByLabelText('Personal OpenAI API key')).toHaveValue('');
    expect(screen.getByText('Personal credential saved. Chat execution is not yet available through this connection.')).toBeInTheDocument();
  });

  it('does not report success or expose raw failures after an ambiguous response', async () => {
    mocks.post.mockRejectedValueOnce(new Error('synthetic-secret-must-not-render'));
    mount();
    await screen.findByText('No personal credentials on this page.');
    fireEvent.change(screen.getByLabelText('Personal OpenAI API key'), { target: { value: 'synthetic-secret-must-not-render' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify and save personal key' }));
    await screen.findByRole('alert');
    expect(screen.queryByText(/Personal credential saved/)).not.toBeInTheDocument();
    expect(screen.queryByText(/synthetic-secret-must-not-render/)).not.toBeInTheDocument();
    expect(screen.getByLabelText('Personal OpenAI API key')).toHaveValue('');
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it('requires a matching local revocation receipt and refreshes', async () => {
    mocks.get.mockResolvedValueOnce(list([row])).mockResolvedValueOnce(list([{ ...row, status: 'revoked' }]));
    mocks.post.mockResolvedValueOnce({ locally_revoked: true });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Revoke in Karen' }));
    await screen.findByText('openai · revoked · ••••1234');
    expect(mocks.post).toHaveBeenCalledExactlyOnceWith('/api/settings/model/credentials/' + row.id + '/revoke',
      undefined, { redirect: 'error' }, scope);
  });

  it('requires explicit deletion confirmation and a durable receipt', async () => {
    mocks.get.mockResolvedValueOnce(list([row])).mockResolvedValueOnce(list([]));
    mocks.delete.mockResolvedValueOnce({ locally_deleted: true });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete saved key' }));
    expect(mocks.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm delete' }));
    await screen.findByText('No personal credentials on this page.');
    expect(mocks.delete).toHaveBeenCalledExactlyOnceWith('/api/settings/model/credentials/' + row.id,
      undefined, { redirect: 'error' }, scope);
  });

  it('discards an old session receipt and permits explicit refresh without replay', async () => {
    let complete!: (value: unknown) => void;
    mocks.post.mockReturnValueOnce(new Promise(resolve => { complete = resolve; }));
    mount();
    await screen.findByText('No personal credentials on this page.');
    fireEvent.change(screen.getByLabelText('Personal OpenAI API key'), { target: { value: 'synthetic-key' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify and save personal key' }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    complete(row);
    await screen.findByText('Authentication changed. Refresh personal credentials before making changes.');
    expect(screen.queryByText(/Personal credential saved/)).not.toBeInTheDocument();
    expect(screen.getByLabelText('Personal OpenAI API key')).toHaveValue('');
    mocks.current.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh personal credentials' }));
    await screen.findByText('No personal credentials on this page.');
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it('never exposes a key entry for a disabled provider', async () => {
    render(<PersonalModelCredentials tenantId="tenant-a" userId="user-a" provider={{ ...provider, chat_enabled: false }} />);
    await screen.findByText('No personal credentials on this page.');
    expect(screen.queryByLabelText('Personal OpenAI API key')).not.toBeInTheDocument();
    expect(mocks.post).not.toHaveBeenCalled();
  });
});
