import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { normalizeRuntimeProviderCatalogResponse } from '@/lib/model-runtime-inventory';
import { useModelSettings } from '@/components/chat/const/modelSettings';

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(), put: vi.fn(), capture: vi.fn(), isCurrent: vi.fn(),
}));
const scope = { tenant_id: 'tenant-a', user_id: 'user-a', revision: 2 };
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  apiClient: apiMocks,
  captureApiPrincipalScope: apiMocks.capture,
  isCurrentApiPrincipalScope: apiMocks.isCurrent,
}));
vi.mock('@/lib/auth', () => ({
  authService: { getCurrentUser: () => ({ tenant_id: 'tenant-a', user_id: 'user-a' }) },
}));

const inventory = normalizeRuntimeProviderCatalogResponse({
  default_provider: 'ollama',
  default_model: 'installed:latest',
  providers: [{
    id: 'ollama',
    label: 'Ollama',
    category: 'local',
    enabled: true,
    configured: true,
    healthy: true,
    selected_model: 'installed:latest',
    models: [{ id: 'installed:latest', label: 'Installed model', available: true }],
  }],
});

describe('personal chat model preference', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    apiMocks.capture.mockReturnValue(scope);
    apiMocks.isCurrent.mockReturnValue(true);
    apiMocks.get.mockResolvedValue({
      role: 'conversation', revision: 4, runtime_authorized: false,
      model_selection: { provider: null, model: null },
    });
  });

  it('refuses an unavailable model without attempting to save global or personal settings', async () => {
    const { result } = renderHook(() => useModelSettings());
    const setProvider = vi.fn();
    const setModel = vi.fn();
    const setLoading = vi.fn();
    const toast = vi.fn();

    await act(async () => {
      await result.current.applyModelSelection(
        'ollama', 'removed:latest', inventory, vi.fn(), setProvider, setModel, setLoading, toast,
      );
    });

    expect(apiMocks.get).not.toHaveBeenCalled();
    expect(apiMocks.put).not.toHaveBeenCalled();
    expect(setProvider).not.toHaveBeenCalled();
    expect(setModel).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Model unavailable', variant: 'destructive',
    }));
  });

  it('saves an authorized model only to the personal model-selection endpoint', async () => {
    apiMocks.put.mockResolvedValueOnce({
      status: 'success', role: 'conversation', revision: 5, runtime_authorized: false,
      model_selection: { provider: 'ollama', model: 'installed:latest' },
    });
    const { result } = renderHook(() => useModelSettings());
    const setProvider = vi.fn();
    const setModel = vi.fn();
    const setLoading = vi.fn();
    const toast = vi.fn();

    await act(async () => {
      await result.current.applyModelSelection(
        'ollama', 'installed:latest', inventory, vi.fn(), setProvider, setModel, setLoading, toast,
      );
    });

    expect(apiMocks.get).toHaveBeenCalledWith('/api/settings/model-selection', scope);
    expect(apiMocks.put).toHaveBeenCalledTimes(1);
    expect(apiMocks.put).toHaveBeenCalledWith('/api/settings/model-selection', {
      provider: 'ollama',
      model: 'installed:latest',
      expected_revision: 4,
    }, {}, scope);
    expect(setProvider).toHaveBeenCalledWith('ollama');
    expect(setModel).toHaveBeenCalledWith('installed:latest');
  });

  it('does not apply a false persistence receipt', async () => {
    apiMocks.put.mockResolvedValueOnce({
      status: 'success', role: 'conversation', revision: 4, runtime_authorized: false,
      model_selection: { provider: 'ollama', model: 'installed:latest' },
    });
    const { result } = renderHook(() => useModelSettings());
    const setProvider = vi.fn();
    const setModel = vi.fn();
    const toast = vi.fn();
    await act(async () => {
      await result.current.applyModelSelection(
        'ollama', 'installed:latest', inventory, vi.fn(), setProvider, setModel, vi.fn(), toast,
      );
    });
    expect(setProvider).not.toHaveBeenCalled();
    expect(setModel).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ variant: 'destructive' }));
  });

  it('does not submit a save after the authenticated account changes', async () => {
    apiMocks.isCurrent.mockReturnValue(false);
    const { result } = renderHook(() => useModelSettings());
    const setProvider = vi.fn();
    const setModel = vi.fn();
    await act(async () => {
      await result.current.applyModelSelection(
        'ollama', 'installed:latest', inventory, vi.fn(), setProvider, setModel, vi.fn(), vi.fn(),
      );
    });
    expect(apiMocks.put).not.toHaveBeenCalled();
    expect(setProvider).not.toHaveBeenCalled();
    expect(setModel).not.toHaveBeenCalled();
  });
});
