import { describe, expect, it } from 'vitest';

import {
  buildWorkspaceDefaultSavePayload,
  isWorkspacePreferenceReceipt,
  describeProviderAuthentication,
  filterProviderDirectory,
  providerConnectionSummary,
  resolveWorkspaceDefaultPresentation,
} from '@/components/settings/ModelSettings';

describe('D3 ModelSettings workspace default truthfulness', () => {
  it('shows live-verified Ollama saved default instead of Automatic routing after discovery', () => {
    const res = resolveWorkspaceDefaultPresentation({
      savedProvider: 'ollama',
      savedModel: 'qwen2.5-coder:1.5b',
      normalizedSelectedModel: '',
      inspectedProvider: 'ollama',
      verifiedModels: [{ id: 'qwen2.5-coder:1.5b' }, { id: 'tinyllama:latest' }],
      isLoadingModels: false,
      modelDiscoveryError: '',
    });
    expect(res.isVerified).toBe(true);
    expect(res.verifiedDefaultModel).toBe('qwen2.5-coder:1.5b');
    expect(res.label).toBe('ollama / qwen2.5-coder:1.5b');
  });

  it('never claims a missing or unverified Ollama model is ready', () => {
    const res = resolveWorkspaceDefaultPresentation({
      savedProvider: 'ollama',
      savedModel: 'removed-model:latest',
      normalizedSelectedModel: '',
      inspectedProvider: 'ollama',
      verifiedModels: [{ id: 'qwen2.5-coder:1.5b' }],
      isLoadingModels: false,
      modelDiscoveryError: '',
    });
    expect(res.isVerified).toBe(false);
    expect(res.verifiedDefaultModel).toBe('');
    expect(res.label).toContain('saved;');
    expect(res.label).toContain('not verified in live inventory');
  });

  it('shows verifying state while live discovery is still in flight', () => {
    const res = resolveWorkspaceDefaultPresentation({
      savedProvider: 'ollama',
      savedModel: 'qwen2.5-coder:1.5b',
      normalizedSelectedModel: '',
      inspectedProvider: 'ollama',
      verifiedModels: [],
      isLoadingModels: true,
      modelDiscoveryError: '',
    });
    expect(res.isVerified).toBe(false);
    expect(res.label).toContain('Verifying saved default');
  });

  it('shows Automatic routing when saved model is empty or auto', () => {
    for (const savedModel of ['', 'auto', null]) {
      const res = resolveWorkspaceDefaultPresentation({
        savedProvider: 'ollama',
        savedModel,
        normalizedSelectedModel: '',
        inspectedProvider: 'ollama',
        verifiedModels: [{ id: 'qwen2.5-coder:1.5b' }],
        isLoadingModels: false,
      });
      expect(res.isVerified).toBe(false);
      expect(res.label).toBe('Automatic routing (no model preference)');
    }
  });
});


describe('tenant workspace default payload isolation', () => {
  it('submits a model preference without provider infrastructure or credentials', () => {
    const payload = buildWorkspaceDefaultSavePayload({
      provider: 'ollama',
      model: ' qwen2.5-coder:1.5b ',
      chatResponseMode: 'streaming_first', revision: 7,
    });
    expect(payload).toEqual({
      workspace_mode: 'custom', expected_workspace_revision: 7,
      provider: 'ollama',
      model: 'qwen2.5-coder:1.5b',
      chat_response_mode: 'streaming_first',
    });
    expect(payload).not.toHaveProperty('base_url');
    expect(payload).not.toHaveProperty('runtime_source');
    expect(payload).not.toHaveProperty('api_key');
    expect(payload).not.toHaveProperty('custom_headers');
  });
});

describe('provider connection directory truthfulness', () => {
  const keyProvider = { id: 'example', display_name: 'Example cloud', models: [], authentication_type: 'api_key' as const, requires_api_key: true, api_key_configured: false };
  it('does not infer an open provider or functional OAuth flow from missing key requirements', () => {
    expect(describeProviderAuthentication({ requires_api_key: false })).toBe('Authentication details unavailable');
    expect(describeProviderAuthentication({ authentication_type: 'oauth' })).toContain('not available here');
    expect(describeProviderAuthentication({ authentication_type: 'custom' })).toBe('Provider-specific authentication');
    expect(describeProviderAuthentication(keyProvider)).toBe('API key / access token');
  });

  it('searches the registered inventory without exposing emergency fallback', () => {
    const providers = [keyProvider, { id: 'local', display_name: 'Local engine', models: [] }, { id: 'fallback', display_name: 'Emergency', models: [] }];
    expect(filterProviderDirectory(providers, '  CLOUD ')).toEqual([keyProvider]);
    expect(filterProviderDirectory(providers, 'API KEY')).toEqual([keyProvider]);
    expect(filterProviderDirectory(providers, '')).toEqual(providers.slice(0, 2));
    expect(filterProviderDirectory(providers, 'unknown')).toEqual([]);
  });

  it('distinguishes missing credentials, saved configuration and observed health from model readiness', () => {
    expect(providerConnectionSummary(keyProvider)).toBe('Credential required');
    expect(providerConnectionSummary({ ...keyProvider, enabled: false })).toBe('Disabled');
    const configured = { ...keyProvider, api_key_configured: true, is_configured: true };
    expect(providerConnectionSummary(configured)).toContain('health unconfirmed');
    expect(providerConnectionSummary({ ...configured, healthy: true, health_status: 'unknown' })).toContain('health unconfirmed');
    expect(providerConnectionSummary({ ...configured, healthy: true, health_status: 'healthy' })).toBe('Health observed; verify models');
  });
});

describe('workspace preference receipt', () => {
  it('distinguishes stored inheritance from configured application defaults', () => {
    expect(isWorkspacePreferenceReceipt({
      role: 'conversation', mode: 'inherit', revision: 2, runtime_authorized: false,
      model_selection: { provider: null, model: null },
    })).toBe(true);
    expect(isWorkspacePreferenceReceipt({
      role: 'conversation', mode: 'inherit', revision: 2, runtime_authorized: false,
      model_selection: { provider: 'ollama', model: 'model' },
    })).toBe(false);
    expect(isWorkspacePreferenceReceipt(undefined)).toBe(false);
  });
});
