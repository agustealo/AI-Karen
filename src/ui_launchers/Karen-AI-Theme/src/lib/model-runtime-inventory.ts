import { apiClient } from '@/lib/api';
import { getRuntimeDisplayName, getRuntimeGroupLabel, isBuiltInRuntimeProvider, normalizeProviderName } from '@/lib/chat-response';

export interface RuntimeProviderModel {
  id: string;
  name: string;
  is_installed?: boolean;
  family?: string;
  source?: string;
  size_bytes?: number | null;
  capabilities?: string[];
  preferred_runtime?: string | null;
  compatible_runtimes?: string[];
  default?: boolean;
}

export interface RuntimeProviderDetails {
  id: string;
  display_name: string;
  description?: string;
  provider_type?: string;
  type?: string;
  selectable?: boolean;
  requires_api_key?: boolean;
  authentication_type?: 'none' | 'api_key' | 'oauth' | 'custom' | null;
  doc_url?: string | null;
  api_key_configured?: boolean;
  api_key_status?: string;
  api_key_env_var?: string | null;
  is_configured?: boolean;
  healthy?: boolean;
  /** Settings projects canonical runtime health as a scalar; chat has health.status. */
  health_status?: string | null;
  /** Observed state is not interchangeable with an absent health probe. */
  health?: { status?: string; last_checked_at?: string | null } | null;
  user_selectable?: boolean;
  enabled?: boolean;
  chat_enabled?: boolean;
  chat_model_visibility?: Record<string, boolean>;
  policy_allowed?: boolean;
  policy_rejection_reason?: string | null;
  api_key_masked?: string | null;
  api_key_header?: string;
  api_key_prefix?: string;
  custom_headers?: Record<string, string>;
  docs_url?: string | null;
  base_url?: string | null;
  default_base_url?: string | null;
  default_model?: string | null;
  selected_model?: string | null;
  supports_base_url_override?: boolean;
  supports_model_discovery?: boolean;
  supports_model_pull?: boolean;
  supports_custom_auth?: boolean;
  supports_manual_model_entry?: boolean;
  runtime_source?: 'host' | 'container' | null;
  runtime_engine?: string;
  supports_streaming?: boolean;
  supports_tools?: boolean;
  degraded_reason?: string | null;
  required_config_fields?: string[];
  safe_diagnostic_metadata?: Record<string, unknown>;
  transport?: string;
  runtime_display_name?: string;
  runtime_group_label?: string;
  runtime_options?: Array<{
    source: 'host' | 'container';
    label: string;
    base_url: string;
    available: boolean;
    active?: boolean;
    status: string;
    message: string;
    setup_required?: boolean;
    setup_command?: string | null;
    install_supported?: boolean;
  }>;
  models: RuntimeProviderModel[];
}

export interface RuntimeSettingsResponse {
  selected_provider: string;
  selected_model: string;
  providers: RuntimeProviderDetails[];
  default_provider?: string;
  default_model?: string;
  active_provider?: string;
  active_model?: string;
  timeout_seconds?: number;
  auto_download?: boolean;
  fallback_hierarchy?: string[];
}

export interface RuntimeProviderCatalogModel {
  id: string;
  label: string;
  source?: string;
  available?: boolean;
  chat_enabled?: boolean;
  default?: boolean;
  capabilities?: string[];
}

export interface RuntimeProviderCatalogProvider {
  id: string;
  label: string;
  category?: string;
  enabled?: boolean;
  chat_enabled?: boolean;
  configured?: boolean;
  healthy?: boolean;
  /** Observed provider status. Unknown is not an unhealthy probe result. */
  health?: { status: string; last_checked_at?: string | null };
  runtime_engine?: string;
  transport?: string;
  compatibility_profile?: string | null;
  api_key_env_var?: string | null;
  api_key_header?: string | null;
  api_key_prefix?: string | null;
  default_base_url?: string | null;
  base_url?: string | null;
  docs_url?: string | null;
  required_config_fields?: string[];
  safe_diagnostic_metadata?: Record<string, unknown>;
  default_model?: string | null;
  selected_model?: string | null;
  models?: RuntimeProviderCatalogModel[];
  degradation_reason?: string | null;
  allowed_for_current_user?: boolean;
  requires_api_key?: boolean;
  requires_base_url?: boolean;
}

/**
 * Display/selection eligibility only. RuntimePolicy remains the execution
 * authority. Verified degraded providers may still have usable models;
 * unknown or unobserved unhealthy providers may not.
 */
export function isRuntimeProviderOperational(
  provider: Pick<RuntimeProviderDetails, 'healthy' | 'health'>,
): boolean {
  // Neither a degraded probe nor an unknown health result proves that a
  // configured endpoint can accept a new conversation.
  return provider.healthy === true &&
    (provider.health == null || provider.health.status === 'healthy');
}

export interface RuntimeProviderCatalogResponse {
  providers: RuntimeProviderCatalogProvider[];
  default_provider?: string;
  default_model?: string;
  fallback_order?: string[];
  catalog_version?: string;
}

export interface NormalizedRuntimeProvider extends RuntimeProviderDetails {
  runtime_display_name?: string;
  runtime_group_label?: string;
  models: RuntimeProviderModel[];
  compatibility_profile?: string | null;
  degradation_reason?: string | null;
  requires_base_url?: boolean;
  execution_family?: string | null;
  adapter_class?: string | null;
  adapter_module?: string | null;
  execution_notes?: string | null;
}

export interface NormalizedRuntimeInventory {
  selected_provider: string;
  selected_model: string;
  providers: NormalizedRuntimeProvider[];
  selectableProviders: NormalizedRuntimeProvider[];
  builtInProviders: NormalizedRuntimeProvider[];
  localProviders: NormalizedRuntimeProvider[];
  thirdPartyProviders: NormalizedRuntimeProvider[];
  customProviders: NormalizedRuntimeProvider[];
  systemFallbackProvider: NormalizedRuntimeProvider | null;
  timeout_seconds?: number;
  auto_download?: boolean;
  fallback_hierarchy?: string[];
}

export type RuntimeProviderBucket = 'builtIn' | 'local' | 'thirdParty' | 'custom';

export const isVllmCompatibleModel = (model: RuntimeProviderModel | Record<string, unknown>): boolean => {
  const preferredRuntime = String(model.preferred_runtime || '').toLowerCase();

  if (preferredRuntime === 'vllm' || preferredRuntime === 'builtin_vllm') {
    return true;
  }

  const compatibleRuntimes = Array.isArray(model.compatible_runtimes)
    ? model.compatible_runtimes.map((runtime) => String(runtime).toLowerCase())
    : [];

  return (
    compatibleRuntimes.includes('vllm') ||
    compatibleRuntimes.includes('builtin_vllm')
  );
};

export const sortProviderModels = <T extends RuntimeProviderModel>(
  models: T[],
): T[] => {
  return [...models].sort((left, right) => {
    const leftVllm = isVllmCompatibleModel(left) ? 0 : 1;
    const rightVllm = isVllmCompatibleModel(right) ? 0 : 1;

    if (leftVllm !== rightVllm) {
      return leftVllm - rightVllm;
    }

    const leftRuntime = String(
      (left as { preferred_runtime?: unknown; model_format?: unknown }).preferred_runtime ||
      (left as { preferred_runtime?: unknown; model_format?: unknown }).model_format ||
      '',
    ).toLowerCase();
    const rightRuntime = String(
      (right as { preferred_runtime?: unknown; model_format?: unknown }).preferred_runtime ||
      (right as { preferred_runtime?: unknown; model_format?: unknown }).model_format ||
      '',
    ).toLowerCase();

    if (leftRuntime !== rightRuntime) {
      return leftRuntime.localeCompare(rightRuntime);
    }

    const leftName = String(
      (left as { display_name?: unknown }).display_name || left.name || left.id || '',
    ).toLowerCase();
    const rightName = String(
      (right as { display_name?: unknown }).display_name || right.name || right.id || '',
    ).toLowerCase();

    return leftName.localeCompare(rightName);
  });
};

/**
 * The selected Ollama daemon is authoritative for its installed models.
 * Configured defaults and stale saved IDs are not installed inventory.
 */
export function normalizeDiscoveredProviderModels<T extends RuntimeProviderModel>(
  providerId: string,
  models: T[],
): T[] {
  const candidates = providerId === 'ollama'
    ? models.filter((model) => model.is_installed === true)
    : models;
  return sortProviderModels(candidates);
}

export function reconcileDiscoveredModelSelection<T extends RuntimeProviderModel>(
  previouslySelected: string,
  models: T[],
): string {
  return models.some((model) => model.id === previouslySelected)
    ? previouslySelected
    : (models[0]?.id ?? '');
}

/**
 * Managed providers can only save a model returned by the active discovery
 * inventory. Custom providers may explicitly enter a model ID.
 */
/**
 * Distinguish a configured provider catalog from live model enumeration.
 * Catalog IDs are usable configuration choices, but not proof that a remote
 * endpoint currently exposes those models.
 */
export function getProviderModelDiscoveryNotice(result: {
  discovery_status?: 'ready' | 'catalog_only' | 'empty';
  inventory_source?: 'configured_catalog' | 'local_runtime' | 'provider_live' | 'ollama_native' | 'mixed' | 'none';
}): string {
  if (result.discovery_status === 'catalog_only') {
    return 'Showing configured catalog models. Live provider availability is not verified.';
  }
  if (result.inventory_source === 'mixed') {
    return 'Some models come from the configured catalog and are not verified by live discovery.';
  }
  return '';
}

export function canSaveProviderModelSelection(
  selectedModel: string,
  models: RuntimeProviderModel[],
  options: { isLoading: boolean; manualEntryAllowed: boolean },
): boolean {
  const modelId = selectedModel.trim();
  if (!modelId || options.isLoading) return false;
  return options.manualEntryAllowed ||
    models.some((model) => model.id === modelId);
}

export const getRuntimeProviderBucket = (
  provider: RuntimeProviderDetails,
): RuntimeProviderBucket => {
  const providerType = String(provider.provider_type || '').toLowerCase();

  if (isBuiltInRuntimeProvider(provider.id)) return 'builtIn';
  if (provider.id === 'custom' || providerType === 'custom') return 'custom';
  if (providerType === 'local' || (provider.id === 'ollama' && providerType === 'hybrid')) return 'local';
  return 'thirdParty';
};

const sortRank = (provider: RuntimeProviderDetails): number => {
  switch (getRuntimeProviderBucket(provider)) {
    case 'builtIn':
      return 0;
    case 'local':
      return 1;
    case 'thirdParty':
      return 2;
    case 'custom':
      return 3;
  }
};

const normalizeModels = (
  provider: RuntimeProviderDetails,
  selectedProvider: string,
  selectedModel: string,
): RuntimeProviderModel[] => {
  const seen = new Set<string>();
  const models = (provider.models || []).filter((model) => {
    if (!model.id) return false;
    if (seen.has(model.id)) return false;
    seen.add(model.id);
    return true;
  });
  const fallbackModelId =
    provider.selected_model ||
    provider.default_model ||
    (selectedProvider === provider.id ? selectedModel : null) ||
    '';

  // Managed providers must report only models supplied by the runtime or
  // provider registry. A saved selection does not prove model availability.
  if (models.length > 0 || getRuntimeProviderBucket(provider) !== 'custom') {
    return models;
  }
  return fallbackModelId
    ? [{ id: fallbackModelId, name: fallbackModelId, source: 'saved' }]
    : [];
};

/**
 * Dynamically load models from the transformers directory
 * This scans the backend /api/local/transformers/models endpoint
 * which returns all downloaded models.
 */
export async function loadDynamicTransformersModels(): Promise<RuntimeProviderModel[]> {
  try {
    const response = await apiClient.get<{ models: string[] }>(
      '/api/local/transformers/models'
    );

    return response.models.map((modelName: string) => ({
      id: modelName,
      name: modelName,
      family: 'transformers',
      source: 'runtime',
    }));
  } catch (error) {
    console.error('Failed to load transformers models:', error);
    return [];
  }
}

/**
 * Determine if a provider should be selectable in UI.
 * Previously we blocked Transformers, but now we allow it as a valid local option.
 * We only show providers that are enabled AND configured (e.g. have API keys or local services detected).
 */
const isProviderSelectable = (provider: RuntimeProviderDetails): boolean => {
  return (
    provider.enabled !== false &&
    provider.chat_enabled !== false &&
    provider.selectable !== false &&
    provider.user_selectable !== false &&
    provider.policy_allowed !== false &&
    provider.is_configured !== false
  );
};

export function normalizeModelSettingsResponse(response: RuntimeSettingsResponse): NormalizedRuntimeInventory {
  const providerMap = new Map<string, RuntimeProviderDetails>();
  (response.providers || []).forEach((provider) => {
    providerMap.set(provider.id, provider);
  });
  const providers = Array.from(providerMap.values())
    .sort((a, b) => sortRank(a) - sortRank(b) || getRuntimeDisplayName(a.id, a.display_name).localeCompare(getRuntimeDisplayName(b.id, b.display_name)))
    .map((provider) => {
      // Use standard model normalization for all providers.
      // The backend provides discovered models in the provider.models array.
      const normalizedModels = normalizeModels(provider, response.selected_provider, response.selected_model);
      const providerType = String((provider as { provider_type?: string; type?: string }).provider_type || provider.type || '').toLowerCase();
      const diagnostic = provider.safe_diagnostic_metadata || {};
      return {
        ...provider,
        docs_url: provider.doc_url || provider.docs_url || null,
        provider_type: providerType || provider.provider_type,
        requires_api_key: provider.requires_api_key ?? provider.api_key_status === 'missing',
        api_key_configured: provider.api_key_configured ?? provider.api_key_status === 'configured',
        selectable: provider.user_selectable,
        runtime_display_name: getRuntimeDisplayName(provider.id, provider.display_name) || '',
        runtime_group_label: getRuntimeGroupLabel(provider.id) || 'Custom',
        runtime_engine: String(diagnostic['runtime_engine'] || provider.runtime_engine || provider.id.replace('builtin_', '')),
        execution_family: String(diagnostic['execution_family'] || ''),
        adapter_class: String(diagnostic['adapter_class'] || ''),
        adapter_module: String(diagnostic['adapter_module'] || ''),
        execution_notes: String(diagnostic['execution_notes'] || ''),
        models: normalizedModels,
      };
    });

  const selectableProviders = providers.filter((provider) => isProviderSelectable(provider));
  const builtInProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'builtIn');
  const localProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'local');
  const customProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'custom');
  const thirdPartyProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'thirdParty');

  const systemFallbackProvider: NormalizedRuntimeProvider | null = null;

  const selectedProvider =
    providers.find((provider) => provider.id === response.selected_provider)?.id ||
    providers[0]?.id ||
    '';
  const selectedProviderDetails = providers.find((provider) => provider.id === selectedProvider);
  // Report only the actual saved application preference. "auto", an absent
  // model and an obsolete catalog ID must not create an unsaved local edit.
  const savedModel = response.selected_model && response.selected_model !== 'auto'
    ? response.selected_model
    : '';
  const selectedModel = selectedProviderDetails?.models.find(
    (model) => model.id === savedModel,
  )?.id || '';

  return {
    selected_provider: selectedProvider,
    selected_model: selectedModel,
    providers,
    selectableProviders,
    builtInProviders,
    localProviders,
    thirdPartyProviders,
    customProviders,
    systemFallbackProvider,
    timeout_seconds: response.timeout_seconds,
    auto_download: response.auto_download,
    fallback_hierarchy: response.fallback_hierarchy,
  };
}

export function normalizeRuntimeProviderCatalogResponse(
  response: RuntimeProviderCatalogResponse,
): NormalizedRuntimeInventory {
  const providers = (response.providers || [])
    .map((provider) => {
      const normalizedModels = sortProviderModels(
        (provider.models || [])
          .filter((model) => model.available === true && model.chat_enabled !== false)
          .map((model) => ({
          id: model.id,
          name: model.label || model.id,
          family: provider.category || 'runtime',
          source: model.source || 'configured_catalog',
          capabilities: model.capabilities || [],
          preferred_runtime: provider.runtime_engine || provider.category || undefined,
        })),
      );
      // The backend alone owns manually configured model entries. Never
      // reconstruct a model from default_model when inventory is empty.
      const diagnostic = provider.safe_diagnostic_metadata || {};
      const resolvedModels: RuntimeProviderModel[] = normalizedModels;

      const normalizedProvider: NormalizedRuntimeProvider = {
        id: provider.id,
        display_name: provider.label || provider.id,
        description: provider.degradation_reason || undefined,
        provider_type: provider.category || 'external',
        selectable: provider.enabled !== false && provider.chat_enabled !== false && provider.allowed_for_current_user !== false,
        requires_api_key: Boolean(provider.requires_api_key),
        api_key_env_var: provider.api_key_env_var || null,
        api_key_configured: provider.configured !== false,
        is_configured: provider.configured !== false,
        healthy: provider.healthy === true,
        health: provider.health,
        user_selectable: provider.allowed_for_current_user !== false,
        enabled: provider.enabled !== false,
        chat_enabled: provider.chat_enabled !== false,
        policy_allowed: provider.allowed_for_current_user !== false,
        policy_rejection_reason: provider.allowed_for_current_user === false ? 'not_allowed_for_current_user' : null,
        runtime_engine:
          String(diagnostic['runtime_engine'] || provider.runtime_engine || provider.id.replace('builtin_', '')),
        transport: provider.transport,
        compatibility_profile: provider.compatibility_profile || undefined,
        degradation_reason: provider.degradation_reason || null,
        requires_base_url: Boolean(provider.requires_base_url),
        execution_family: String(diagnostic['execution_family'] || ''),
        adapter_class: String(diagnostic['adapter_class'] || ''),
        adapter_module: String(diagnostic['adapter_module'] || ''),
        execution_notes: String(diagnostic['execution_notes'] || ''),
        api_key_header: provider.api_key_header || undefined,
        api_key_prefix: provider.api_key_prefix || undefined,
        default_base_url: provider.default_base_url || undefined,
        base_url: provider.base_url || undefined,
        docs_url: provider.docs_url || undefined,
        required_config_fields: provider.required_config_fields || [],
        safe_diagnostic_metadata: provider.safe_diagnostic_metadata || {},
        models: resolvedModels,
        default_model: provider.default_model || resolvedModels.find((model) => model.default)?.id || resolvedModels[0]?.id || response.default_model || null,
        selected_model: provider.selected_model || resolvedModels.find((model) => model.default)?.id || resolvedModels[0]?.id || response.default_model || null,
        runtime_display_name: getRuntimeDisplayName(provider.id, provider.label) || '',
        runtime_group_label: getRuntimeGroupLabel(provider.id) || 'Custom',
      };

      return normalizedProvider;
    })
    .sort((a, b) =>
      sortRank(a) - sortRank(b) ||
      getRuntimeDisplayName(a.id, a.display_name).localeCompare(getRuntimeDisplayName(b.id, b.display_name))
    );

  // Runtime discovery is not execution authority. In particular, configured
  // model IDs must not become selectable while the canonical health monitor
  // reports unknown, unavailable, degraded or unhealthy.
  const selectableProviders = providers.filter((provider) =>
    isProviderSelectable(provider) &&
    isRuntimeProviderOperational(provider) &&
    provider.models.length > 0
  );
  const builtInProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'builtIn');
  const localProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'local');
  const customProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'custom');
  const thirdPartyProviders = providers.filter((provider) => getRuntimeProviderBucket(provider) === 'thirdParty');

  const selectedProvider =
    selectableProviders.find((provider) => provider.id === response.default_provider)?.id ||
    selectableProviders[0]?.id ||
    '';
  const selectedProviderDetails = selectableProviders.find((provider) => provider.id === selectedProvider);
  const preferredModel = selectedProviderDetails?.selected_model || response.default_model || '';
  const selectedModel =
    selectedProviderDetails?.models.find((model) => model.id === preferredModel)?.id ||
    selectedProviderDetails?.models[0]?.id ||
    '';

  return {
    selected_provider: selectedProvider,
    selected_model: selectedModel,
    providers,
    selectableProviders,
    builtInProviders,
    localProviders,
    thirdPartyProviders,
    customProviders,
    systemFallbackProvider: providers.find((provider) => provider.id === "builtin_transformers") || null,
    timeout_seconds: undefined,
    auto_download: undefined,
    fallback_hierarchy: response.fallback_order,
  };
}


/** Reconcile account model preferences against backend-reported chat inventory. */
export function resolveChatProviderModelSelection(
  inventory: NormalizedRuntimeInventory,
  preferredProviderId: string,
  preferredModelId: string,
): { provider: string; model: string; preferenceUnavailable: boolean } {
  const selectable = inventory.selectableProviders;
  const selected = selectable.find((item) =>
    item.id === preferredProviderId ||
    (preferredProviderId && normalizeProviderName(item.id) === normalizeProviderName(preferredProviderId))
  );
  const fallback = selectable.find((item) => item.id === inventory.selected_provider) || selectable[0];
  const provider = selected || fallback;
  if (!provider) {
    return { provider: '', model: '', preferenceUnavailable: Boolean(preferredProviderId) };
  }
  const candidates = provider.models;
  const preferenceModel = selected ? preferredModelId : '';
  const configuredModel = provider.selected_model || provider.default_model || '';
  const model = candidates.find((item) => item.id === preferenceModel)?.id ||
    candidates.find((item) => item.id === configuredModel)?.id ||
    candidates[0]?.id ||
    '';
  return {
    provider: provider.id,
    model,
    preferenceUnavailable: Boolean(preferredProviderId && !selected),
  };
}
