import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ExpressionRolePreferences from '@/components/settings/ExpressionRolePreferences';
import type { NormalizedRuntimeInventory } from '@/lib/model-runtime-inventory';
import type { ExpressionDefinition, PreferenceReceipt, PreferenceChoice } from '@/lib/expression-preferences';

const mocks = vi.hoisted(() => ({
  get: vi.fn(), put: vi.fn(), current: vi.fn(() => true),
}));
vi.mock('@/lib/api', () => ({
  apiClient: { get: mocks.get, put: mocks.put },
  isCurrentApiPrincipalScope: mocks.current,
  ApiError: class ApiError extends Error { status = 409; },
}));

const endpoint = '/api/settings/model/expression/definitions';
const principalScope = { tenant_id: 'tenant-a', user_id: 'user-a', revision: 2 };
const coding: ExpressionDefinition = {
  scope: 'system', expression_id: 'coding', name: 'Coding', purpose: 'Engineering assistance',
  version: 1, required_capabilities: ['chat.generate'], optional_capabilities: [],
  enabled: true, runtime_authorized: false,
  capability_registration: { state: 'registered', missing_required: [], missing_optional: [] },
};
const conversation = { ...coding, expression_id: 'conversation', name: 'Conversation' };
const personal = { ...coding, scope: 'personal' as const };
const catalog = { schema_version: 1, definitions: [conversation, coding, personal] };
const path = endpoint + '/system/coding/preferences';
const absent = {
  revision: 0, definition_version: null, state: 'absent' as const,
  choice: { mode: 'inherit' as const, provider: null, model: null },
};
const receipt: PreferenceReceipt = {
  definition_scope: 'system', expression_id: 'coding', definition_version: 1,
  personal: absent, workspace: absent, desired: { mode: 'disabled', provider: null, model: null },
  source: 'default', can_manage_personal: true, can_manage_workspace: false, runtime_authorized: false,
};
const model = { id: 'coder:7b', name: 'Coder', is_installed: true, source: 'ollama_native' };
const ollama = { id: 'ollama', display_name: 'Ollama', enabled: true, is_configured: true,
  models: [model, { id: 'missing', name: 'Missing', is_installed: false }] };
const remote = { id: 'remote', display_name: 'Remote', enabled: true, models: [{ id: 'remote-model', name: 'Remote model' }] };
const inventory: NormalizedRuntimeInventory = {
  selected_provider: 'ollama', selected_model: model.id, providers: [ollama, remote],
  selectableProviders: [ollama, remote], builtInProviders: [], localProviders: [ollama],
  thirdPartyProviders: [remote], customProviders: [], systemFallbackProvider: null,
};
const mount = () => render(<ExpressionRolePreferences principalScope={principalScope} inventory={inventory}
  inventoryLoading={false} inventoryError="" onRefreshInventory={vi.fn()} />);
function saved(choice: PreferenceChoice): PreferenceReceipt {
  return { ...receipt, personal: { revision: 1, definition_version: 1, state: 'current', choice },
    desired: choice, source: 'personal' };
}

describe('Expression role preference editor', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mocks.current.mockReturnValue(true);
    mocks.get.mockImplementation((url: string) => Promise.resolve(url === endpoint ? catalog : receipt));
  });

  it('uses the exact role and signed-in scope, never conflates preferences with execution', async () => {
    mount();
    await screen.findByLabelText('Preference mode');
    expect(mocks.get).toHaveBeenCalledWith(endpoint, principalScope);
    expect(mocks.get).toHaveBeenCalledWith(path, principalScope);
    expect(screen.getByRole('option', { name: 'Coding · System' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Coding · Personal' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Conversation · System' })).not.toBeInTheDocument();
    expect(screen.getAllByText('Catalog ready').length).toBeGreaterThan(0);
    expect(screen.getByText('Registration does not verify model qualification or runtime readiness.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'custom' } });
    fireEvent.change(screen.getByLabelText('Shared provider'), { target: { value: 'ollama' } });
    expect(screen.queryByRole('option', { name: /Missing/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: model.id } });
    mocks.put.mockResolvedValue(saved({ mode: 'custom', provider: 'ollama', model: model.id }));
    fireEvent.click(screen.getByRole('button', { name: 'Save preference' }));
    await screen.findByText('Preference saved. Runtime execution is not authorized by this setting.');
    expect(mocks.put).toHaveBeenCalledExactlyOnceWith(path + '/personal', {
      expected_definition_version: 1, expected_revision: 0, mode: 'custom', provider: 'ollama', model: model.id,
    }, { redirect: 'error' }, principalScope);
  });

  it('shows required and optional registry gaps while retaining inert preference editing', async () => {
    const missing: ExpressionDefinition = { ...coding, optional_capabilities: ['text.summarize'],
      capability_registration: { state: 'required_missing', missing_required: ['chat.generate'], missing_optional: ['text.summarize'] } };
    mocks.get.mockImplementation((url: string) => Promise.resolve(url === endpoint
      ? { ...catalog, definitions: [conversation, missing, personal] } : receipt));
    mount();
    await screen.findByLabelText('Preference mode');
    expect(screen.getByText('Required capabilities missing')).toBeInTheDocument();
    expect(screen.getByText('Missing required: chat.generate')).toBeInTheDocument();
    expect(screen.getByText('Missing optional: text.summarize')).toBeInTheDocument();
    expect(screen.queryByText('Capabilities registered')).not.toBeInTheDocument();
    expect(screen.getByText('Registration does not verify model qualification or runtime readiness.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'automatic' } });
    expect(screen.getByRole('button', { name: 'Save preference' })).toBeEnabled();
    expect(mocks.put).not.toHaveBeenCalled();
  });

  it('shows optional-only gaps and preserves disabled definition restrictions', async () => {
    const optional: ExpressionDefinition = { ...coding, optional_capabilities: ['text.summarize'],
      capability_registration: { state: 'optional_missing', missing_required: [], missing_optional: ['text.summarize'] } };
    const disabled: ExpressionDefinition = { ...personal, enabled: false, capability_registration: {
      state: 'definition_disabled', missing_required: ['chat.generate'], missing_optional: [],
    } };
    const disabledReceipt = { ...receipt, definition_scope: 'personal', source: 'definition_disabled',
      workspace: { ...absent, state: 'not_applicable' } };
    mocks.get.mockImplementation((url: string) => Promise.resolve(url === endpoint
      ? { ...catalog, definitions: [conversation, optional, disabled] }
      : url.includes('/personal/coding/') ? disabledReceipt : receipt));
    mount();
    await screen.findByLabelText('Preference mode');
    expect(screen.getByText('Optional capabilities missing')).toBeInTheDocument();
    expect(screen.queryByText(/Missing required:/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Expression'), { target: { value: 'personal:coding' } });
    await screen.findByLabelText('Preference mode');
    expect(screen.getByText('Definition disabled')).toBeInTheDocument();
    expect(screen.getByText('Missing required: chat.generate')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Automatic' })).toBeDisabled();
    expect(mocks.put).not.toHaveBeenCalled();
  });

  it('rejects contradictory registration metadata before loading or editing preferences', async () => {
    mocks.get.mockResolvedValue({ ...catalog, definitions: [conversation, { ...coding,
      capability_registration: { state: 'registered', missing_required: ['chat.generate'], missing_optional: [] } }] });
    mount();
    await screen.findByText('Expression catalog could not be verified. Reload before editing.');
    expect(screen.queryByLabelText('Preference mode')).not.toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledExactlyOnceWith(endpoint, principalScope);
    expect(mocks.put).not.toHaveBeenCalled();
  });

  it('rejects a contradictory desired preference rather than showing or editing it', async () => {
    const contradictory = { ...saved({ mode: 'automatic', provider: null, model: null }),
      workspace: { revision: 1, definition_version: 1, state: 'current',
        choice: { mode: 'disabled', provider: null, model: null } } };
    mocks.get.mockImplementation((url: string) => Promise.resolve(url === endpoint ? catalog : contradictory));
    mount();
    await screen.findByText('Preference state could not be verified. Reload Expressions before editing.');
    expect(screen.queryByLabelText('Preference mode')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save preference' })).not.toBeInTheDocument();
    expect(mocks.put).not.toHaveBeenCalled();
  });

  it('does not confirm a committed revision with a contradictory desired-state receipt', async () => {
    const contradictory = { ...saved({ mode: 'automatic', provider: null, model: null }),
      workspace: { revision: 1, definition_version: 1, state: 'current',
        choice: { mode: 'disabled', provider: null, model: null } } };
    mocks.put.mockResolvedValue(contradictory);
    mount();
    await screen.findByLabelText('Preference mode');
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'automatic' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save preference' }));
    await screen.findByText('Save could not be confirmed. Reload Expressions before trying again.');
    expect(screen.queryByText('Preference saved. Runtime execution is not authorized by this setting.')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save preference' })).not.toBeInTheDocument();
    expect(mocks.put).toHaveBeenCalledTimes(1);
  });

  it('makes workspace read-only based on server permission, not inferred roles', async () => {
    mount();
    await screen.findByLabelText('Edit scope');
    fireEvent.change(screen.getByLabelText('Edit scope'), { target: { value: 'workspace' } });
    expect(screen.getByLabelText('Preference mode')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save preference' })).toBeDisabled();
    expect(mocks.put).not.toHaveBeenCalled();
  });

  it('requires explicit reload after an unconfirmed write without replaying it', async () => {
    mocks.put.mockResolvedValue(receipt);
    mount();
    await screen.findByLabelText('Preference mode');
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'automatic' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save preference' }));
    await screen.findByText('Save could not be confirmed. Reload Expressions before trying again.');
    expect(mocks.put).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Save preference' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reload Expressions' }));
    await screen.findByLabelText('Preference mode');
    expect(mocks.put).toHaveBeenCalledTimes(1);
  });

  it('ignores stale provider discovery after switching the inspected provider', async () => {
    let resolve!: (value: unknown) => void;
    mocks.get.mockImplementation((url: string) => url.endsWith('/providers/ollama/models')
      ? new Promise(done => { resolve = done; }) : Promise.resolve(url === endpoint ? catalog : receipt));
    mount();
    await screen.findByLabelText('Preference mode');
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'custom' } });
    fireEvent.change(screen.getByLabelText('Shared provider'), { target: { value: 'ollama' } });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh model list' }));
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith('/api/settings/model/providers/ollama/models', principalScope));
    fireEvent.change(screen.getByLabelText('Shared provider'), { target: { value: 'remote' } });
    resolve({ provider: 'ollama', models: [{ id: 'stale', name: 'Stale', is_installed: true }] });
    await waitFor(() => expect(screen.getByRole('option', { name: /Remote model/ })).toBeInTheDocument());
    expect(screen.queryByRole('option', { name: /Stale/ })).not.toBeInTheDocument();
  });

  it('discards an old-principal mutation receipt and does not retry', async () => {
    let complete!: (value: unknown) => void;
    mocks.put.mockReturnValue(new Promise(resolve => { complete = resolve; }));
    mount();
    await screen.findByLabelText('Preference mode');
    fireEvent.change(screen.getByLabelText('Preference mode'), { target: { value: 'automatic' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save preference' }));
    await waitFor(() => expect(mocks.put).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    complete(saved({ mode: 'automatic', provider: null, model: null }));
    await screen.findByText('Authentication changed. Reopen Expression settings.');
    expect(screen.queryByText(/Preference saved/)).not.toBeInTheDocument();
    expect(mocks.put).toHaveBeenCalledTimes(1);
  });
  it('renders a discoverable catalog while keeping execution truth explicit', async () => {
    mount();
    const card = await screen.findByRole('button', { name: 'Coding System Expression' });
    expect(card).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getAllByText('Preferences only · specialized execution not authorized').length).toBeGreaterThan(0);
    expect(screen.getByText('Capabilities registered')).toBeInTheDocument();
    expect(screen.getByLabelText('Expression')).toBeInTheDocument();
  });

});
