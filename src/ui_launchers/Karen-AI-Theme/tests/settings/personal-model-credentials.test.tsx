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
    expect(screen.getByText('Personal credential saved. Save model consent, then check Personal connections in chat for eligibility.')).toBeInTheDocument();
    expect(screen.getByText(/Consent does not authorize execution/)).toBeInTheDocument();
    expect(screen.queryByText(/personal-key chat execution is not yet available/i)).not.toBeInTheDocument();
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

  it('uses only the newly saved key listing and requires explicit consent', async () => {
    const consented = { ...row, chat_consent_enabled: true, chat_consent_model_id: 'owner-model' };
    mocks.get.mockResolvedValueOnce(list([])).mockResolvedValueOnce(list([row])).mockResolvedValueOnce(list([consented]));
    mocks.post.mockResolvedValueOnce({ ...row, discovered_model_ids: ['owner-model'] })
      .mockResolvedValueOnce({ credential_id: row.id, consent_enabled: true, model_id: 'owner-model', runtime_authorized: false });
    mount();
    await screen.findByText('No personal credentials on this page.');
    fireEvent.change(screen.getByLabelText('Personal OpenAI API key'), { target: { value: 'synthetic-key-1234' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify and save personal key' }));
    const choice = await screen.findByLabelText('Model reported during key verification');
    expect(screen.getByRole('button', { name: 'Save model consent' })).toBeDisabled();
    expect(mocks.post).toHaveBeenCalledTimes(1);
    fireEvent.change(choice, { target: { value: 'owner-model' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save model consent' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Save model consent' }));
    await screen.findByText('Saved model consent: owner-model');
    expect(mocks.post).toHaveBeenNthCalledWith(2, '/api/settings/model/credentials/' + row.id + '/chat-consent',
      { enabled: true, model_id: 'owner-model' }, { redirect: 'error' }, scope);
    expect(screen.getByText('Model consent saved. This is not proof of available chat execution.')).toBeInTheDocument();
  });

  it('reads back and keeps a new credential outside the first page reachable for consent', async () => {
    const older = Array.from({ length: 50 }, (_, i) => ({
      ...row, id: '00000000-0000-4000-8000-' + String(i + 100).padStart(12, '0'),
    }));
    const consented = { ...row, chat_consent_enabled: true, chat_consent_model_id: 'owner-model' };
    mocks.get.mockResolvedValueOnce(list(older)).mockResolvedValueOnce(list(older)).mockResolvedValueOnce(row)
      .mockResolvedValueOnce({ credentials: [row], offset: 50, limit: 50 })
      .mockResolvedValueOnce({ credentials: [consented], offset: 50, limit: 50 });
    mocks.post.mockResolvedValueOnce({ ...row, discovered_model_ids: ['owner-model'] })
      .mockResolvedValueOnce({ credential_id: row.id, consent_enabled: true, model_id: 'owner-model', runtime_authorized: false });
    mount();
    const save = screen.getByRole('button', { name: 'Verify and save personal key' });
    await waitFor(() => expect(screen.getByLabelText('Personal OpenAI API key')).toBeEnabled());
    fireEvent.change(screen.getByLabelText('Personal OpenAI API key'), { target: { value: 'synthetic-key-1234' } });
    fireEvent.click(save);
    await screen.findByText('Newly saved credential (outside this page)');
    expect(mocks.get).toHaveBeenCalledWith('/api/settings/model/credentials/' + row.id, scope);
    const choice = await screen.findByLabelText('Model reported during key verification');
    fireEvent.change(choice, { target: { value: 'owner-model' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(screen.queryByText('Newly saved credential (outside this page)')).not.toBeInTheDocument());
    expect(screen.getByLabelText('Model reported during key verification')).toHaveValue('owner-model');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save model consent' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Save model consent' }));
    await screen.findByText('Saved model consent: owner-model');
    expect(mocks.post).toHaveBeenNthCalledWith(2, '/api/settings/model/credentials/' + row.id + '/chat-consent',
      { enabled: true, model_id: 'owner-model' }, { redirect: 'error' }, scope);
  });

  it('withdraws saved consent even when the provider is disabled', async () => {
    mocks.get.mockResolvedValueOnce(list([{ ...row, chat_consent_enabled: true, chat_consent_model_id: 'owner-model' }]))
      .mockResolvedValueOnce(list([{ ...row, chat_consent_enabled: false, chat_consent_model_id: null }]));
    mocks.post.mockResolvedValueOnce({ credential_id: row.id, consent_enabled: false, model_id: null, runtime_authorized: false });
    render(<PersonalModelCredentials tenantId="tenant-a" userId="user-a" provider={{ ...provider, chat_enabled: false }} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Withdraw chat consent' }));
    await screen.findByText('No personal chat consent saved.');
    expect(mocks.post).toHaveBeenCalledExactlyOnceWith('/api/settings/model/credentials/' + row.id + '/chat-consent',
      { enabled: false, model_id: null }, { redirect: 'error' }, scope);
  });

  it('does not reuse a stored listing or infer consent from the shared model catalog', async () => {
    mocks.get.mockResolvedValueOnce(list([row]));
    mount();
    await screen.findByText('No current personal model listing. Discovery for saved keys is not yet available.');
    expect(screen.queryByRole('button', { name: 'Save model consent' })).not.toBeInTheDocument();
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it('never exposes a key entry for a disabled provider', async () => {
    render(<PersonalModelCredentials tenantId="tenant-a" userId="user-a" provider={{ ...provider, chat_enabled: false }} />);
    await screen.findByText('No personal credentials on this page.');
    expect(screen.queryByLabelText('Personal OpenAI API key')).not.toBeInTheDocument();
    expect(mocks.post).not.toHaveBeenCalled();
  });
});
