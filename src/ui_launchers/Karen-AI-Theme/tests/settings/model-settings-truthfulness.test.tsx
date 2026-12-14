import { describe, expect, it } from 'vitest';

import {
  buildWorkspaceDefaultSavePayload,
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
    expect(res.label).toContain('Automatic routing');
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
      chatResponseMode: 'streaming_first',
    });
    expect(payload).toEqual({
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
