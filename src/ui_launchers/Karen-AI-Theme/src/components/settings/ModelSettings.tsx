"use client";

import { useEffect, useMemo, useRef, useState, useCallback } from 'react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Bot,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Loader2,
  RefreshCw,
  Save,
  Server,
  HardDrive,
  XCircle,
  PlusCircle,
  ShieldCheck,
  Settings2,
  Info,
  InfoIcon,
  Sparkles,
  Square,
} from 'lucide-react';
import { Alert, AlertDescription } from '../ui/alert';
import { Label } from '../ui/label';
import { Input } from '../ui/input';
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue, SelectSeparator } from '../ui/select';
import { Button } from '../ui/button';
import { Checkbox } from '../ui/checkbox';
import { Badge } from '../ui/badge';
import { Separator } from '../ui/separator';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { useToast } from '@/hooks/use-toast';
import { useAuth } from '@/lib/useAuth';
import PersonalModelCredentials from './PersonalModelCredentials';
import { ApiError, apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from '@/lib/api';
import { authService } from '@/lib/auth';
import { useIsMobile } from '@/hooks/use-mobile';
import { cn } from '@/lib/utils';
import {
  getRuntimeDisplayName,
} from '@/lib/chat-response';
import { publishSavedModelRequestChange } from '@/components/chat/usePersistentModelRequest';
import {
  normalizeModelSettingsResponse,
  type RuntimeSettingsResponse,
  type RuntimeProviderDetails,
  normalizeDiscoveredProviderModels,
  getProviderModelDiscoveryNotice,
} from '@/lib/model-runtime-inventory';

interface ProviderModel {
  id: string;
  name: string;
  is_installed?: boolean;
  family?: string;
  source?: string;
  compatible_runtimes?: string[];
  preferred_runtime?: string | null;
  compatibility_confidence?: string | null;
  model_format?: string | null;
  artifact_kind?: string | null;
}

interface WorkspacePreferenceReceipt {
  role: 'conversation';
  revision: number;
  mode: 'custom' | 'inherit' | 'invalid';
  model_selection: { provider: string | null; model: string | null };
  runtime_authorized: false;
}

interface UserModelSelectionReceipt {
  role?: 'conversation';
  revision: number;
  state?: 'saved' | 'automatic' | 'invalid';
  mode: 'custom' | 'inherit' | 'invalid';
  model_selection: { provider: string | null; model: string | null };
  runtime_authorized?: false;
}

type ModelSettingsResponse = RuntimeSettingsResponse & {
  chat_response_mode?: unknown;
  workspace_preference?: WorkspacePreferenceReceipt;
  allow_user_model_switching?: boolean;
};

export function isWorkspacePreferenceReceipt(value: WorkspacePreferenceReceipt | undefined): value is WorkspacePreferenceReceipt {
  if (!value || value.role !== 'conversation' || value.runtime_authorized !== false ||
      !Number.isSafeInteger(value.revision) || value.revision < 0 ||
      !value.model_selection) return false;
  const { provider, model } = value.model_selection;
  return value.mode === 'custom'
    ? typeof provider === 'string' && provider.trim().length > 0 && typeof model === 'string' && model.trim().length > 0 && model.toLowerCase() !== 'auto'
    : (value.mode === 'inherit' || value.mode === 'invalid') && provider === null && model === null;
}

type ChatResponseMode = 'streaming_first' | 'auto' | 'non_streaming';

const CHAT_RESPONSE_MODES: ChatResponseMode[] = [
  'streaming_first',
  'auto',
  'non_streaming',
];

/** Failure codes the connection check can report, in operator language. */
const CONNECTION_ERROR_MESSAGES: Record<string, string> = {
  deployment_target_not_approved: 'The configured proxy address is not an approved local target.',
  credential_missing: 'No proxy token is stored yet.',
  endpoint_unreachable: 'The API container cannot reach the proxy at that address.',
  authentication_rejected: 'The proxy rejected the stored token.',
  inventory_invalid: 'The proxy returned an inventory Karen cannot publish.',
  connection_not_configured: 'The proxy connection is not configured.',
};

interface ProviderModelsResponse {
  provider: string;
  base_url?: string | null;
  models: ProviderModel[];
  discovery_status?: 'ready' | 'catalog_only' | 'empty';
  inventory_source?: 'configured_catalog' | 'local_runtime' | 'provider_live' | 'ollama_native' | 'mixed' | 'none';
  live_discovery_failed?: boolean;
  workspace_inventory_verified?: boolean;
}

/** Deployment-owned connection facts for the shared Hermes proxy. */
interface ProviderConnectionDiagnostics {
  provider: string;
  display_name: string;
  ready: boolean;
  deployment: {
    env_var: string;
    target: string | null;
    approved: boolean;
    env_managed: boolean;
    editable: boolean;
    restart_required: boolean;
    compose_hint: string;
  };
  credential: {
    env_var: string;
    present: boolean;
    source: 'environment' | 'managed' | 'missing';
    editable: boolean;
    detail: string;
  };
  runtime: { enabled: boolean; chat_enabled: boolean; configured_model_count: number };
  probe: {
    supported: boolean;
    ran: boolean;
    reachable: boolean;
    authenticated: boolean | null;
    model_count: number | null;
    latency_ms: number | null;
    error_code: string | null;
  };
  blockers: string[];
  next_actions: { code: string; message: string }[];
}

function ConnectionStatusRow({ label, ok, value }: { label: string; ok: boolean | null; value: string }) {
  return (
    <div className="flex items-start justify-between gap-3 text-sm">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="flex min-w-0 items-start justify-end gap-2 text-right">
        {ok === null ? (
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        ) : ok ? (
          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />
        ) : (
          <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
        )}
        <span className="break-words">{value}</span>
      </span>
    </div>
  );
}

export interface ConnectionDiagnosticsPresentation {
  rows: { key: string; label: string; ok: boolean | null; value: string }[];
  requiresOperatorSetup: boolean;
  setupHint: string;
  actions: string[];
  ready: boolean;
}

/**
 * Project the deployment-owned connection facts into operator-facing rows.
 *
 * Nothing here is inferred: an unavailable destination never renders as ready,
 * and the address the token is sent to is only ever shown from the deployment.
 */
export function resolveHermesConnectionPresentation(
  diagnostics: ProviderConnectionDiagnostics | null,
): ConnectionDiagnosticsPresentation {
  if (!diagnostics) {
    return { rows: [], requiresOperatorSetup: false, setupHint: '', actions: [], ready: false };
  }
  const { deployment, credential, runtime, probe } = diagnostics;
  const rows = [
    {
      key: 'deployment',
      label: 'Deployment target',
      ok: deployment.approved,
      value:
        deployment.target ?? `Not an approved target for ${deployment.env_var}`,
    },
    {
      key: 'credential',
      label: 'Proxy token',
      ok: credential.present,
      value:
        credential.source === 'environment'
          ? 'Supplied by deployment'
          : credential.source === 'managed'
            ? 'Stored encrypted'
            : 'Not stored yet',
    },
    {
      key: 'runtime',
      label: 'Runtime',
      ok: runtime.enabled,
      value: runtime.enabled ? 'Enabled' : 'Disabled',
    },
    {
      key: 'chat',
      label: 'Chat publication',
      ok: runtime.chat_enabled,
      value: runtime.chat_enabled ? 'Offered in chat' : 'Not offered in chat',
    },
    {
      key: 'inventory',
      label: 'Live inventory',
      ok: probe.ran ? (probe.model_count ?? 0) > 0 : null,
      value: probe.ran
        ? `${probe.model_count ?? 0} models${
            probe.latency_ms !== null ? ` · ${probe.latency_ms} ms` : ''
          }`
        : 'Run a check to verify',
    },
  ];
  return {
    rows,
    requiresOperatorSetup: !deployment.approved,
    setupHint: deployment.compose_hint,
    actions: diagnostics.next_actions.map((action) => action.message),
    ready: diagnostics.ready,
  };
}

function formatErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

/** Report configured authentication without inventing a working sign-in flow. */
export function describeProviderAuthentication(
  provider: Pick<RuntimeProviderDetails, 'authentication_type' | 'requires_api_key'>,
): string {
  switch (provider.authentication_type) {
    case 'api_key': return 'API key / access token';
    case 'none': return 'No credential required by configuration';
    case 'oauth': return 'OAuth configured; online authorization not available here';
    case 'custom': return 'Provider-specific authentication';
    default: return provider.requires_api_key === true
      ? 'API key / access token'
      : 'Authentication details unavailable';
  }
}

export function filterProviderDirectory(
  providers: RuntimeProviderDetails[], query: string,
): RuntimeProviderDetails[] {
  const term = query.trim().toLowerCase();
  return providers.filter((provider) => provider.id !== 'fallback' && (
    !term || [provider.id, provider.display_name, provider.description, provider.provider_type,
      describeProviderAuthentication(provider)].some((value) => value?.toLowerCase().includes(term))
  ));
}

export function providerConnectionSummary(provider: RuntimeProviderDetails): string {
  if (provider.enabled === false) return 'Disabled';
  if (provider.requires_api_key && provider.api_key_configured === false) return 'Credential required';
  if (provider.is_configured !== true) return 'Setup required';
  if (provider.healthy !== true || provider.health_status !== 'healthy') return 'Configured; health unconfirmed';
  return 'Health observed; verify models';
}

function formatExecutionFamilyLabel(value: string): string {
  switch (value) {
    case 'builtin_runtime':
      return 'Built-in runtime';
    case 'first_class_adapter':
      return 'First-class adapter';
    case 'openai_compatible':
    case 'openai_compatible_unknown':
      return 'OpenAI-compatible shared adapter';
    case 'emergency_adapter':
      return 'Emergency fallback adapter';
    default:
      return value.replace(/_/g, ' ');
  }
}

function formatProviderCredentialMessage(providerName: string, message: string): string {
  const trimmed = message.trim();
  const lowered = trimmed.toLowerCase();

  if (lowered.includes('token expired') || lowered.includes('expired') || lowered.includes('incorrect') || lowered.includes('401') || lowered.includes('unauthorized')) {
    return `${providerName} rejected the saved credential. Replace the stored API key/token and try again.`;
  }

  if (lowered.includes('api key') || lowered.includes('credential') || lowered.includes('forbidden')) {
    return `${providerName} credential validation failed: ${trimmed}`;
  }

  return `${providerName} validation failed: ${trimmed}`;
}

function normalizeChatResponseMode(value: unknown): ChatResponseMode {
  return CHAT_RESPONSE_MODES.includes(value as ChatResponseMode)
    ? (value as ChatResponseMode)
    : 'streaming_first';
}

/** Tenant-scoped default choice. Never include shared provider infrastructure here. */
export function buildWorkspaceDefaultSavePayload(params: {
  provider: string;
  model: string;
  chatResponseMode: ChatResponseMode;
  revision: number;
}) {
  return {
    workspace_mode: 'custom' as const,
    expected_workspace_revision: params.revision,
    provider: params.provider,
    model: params.model.trim(),
    chat_response_mode: params.chatResponseMode,
  };
}

function normalizeDisplayBaseUrl(address?: string | null): string {
  return (address || '').trim().replace(/\/api\/?$/, '').replace(/\/$/, '');
}

const PROVIDER_TYPE_LABELS: Record<string, string> = {
  'local': 'Local',
  'remote': 'Remote',
  'hybrid': 'Local (Hybrid)',
  'builtin': 'Built-in',
  'custom': 'Custom',
};

export interface WorkspaceDefaultPresentation {
  verifiedDefaultModel: string;
  label: string;
  isVerified: boolean;
}

export function resolveWorkspaceDefaultPresentation(params: {
  savedProvider?: string | null;
  savedModel?: string | null;
  normalizedSelectedModel?: string | null;
  inspectedProvider?: string | null;
  verifiedModels: ReadonlyArray<{ id: string }>;
  isLoadingModels: boolean;
  modelDiscoveryError?: string;
}): WorkspaceDefaultPresentation {
  const savedProvider = String(params.savedProvider || '').trim();
  const normalizedModel = String(params.normalizedSelectedModel || '').trim();
  if (savedProvider && normalizedModel) {
    return {
      verifiedDefaultModel: normalizedModel,
      label: `${savedProvider} / ${normalizedModel}`,
      isVerified: true,
    };
  }

  const rawSavedModel = String(params.savedModel || '').trim();
  if (!savedProvider || !rawSavedModel || rawSavedModel.toLowerCase() === 'auto') {
    return {
      verifiedDefaultModel: '',
      label: 'Automatic routing (no model preference)',
      isVerified: false,
    };
  }

  if (params.inspectedProvider === savedProvider) {
    const liveVerified = !params.modelDiscoveryError &&
      params.verifiedModels.some((model) => model.id === rawSavedModel);
    if (liveVerified) {
      return {
        verifiedDefaultModel: rawSavedModel,
        label: `${savedProvider} / ${rawSavedModel}`,
        isVerified: true,
      };
    }
    if (params.isLoadingModels) {
      return {
        verifiedDefaultModel: '',
        label: `Verifying saved default (${savedProvider} / ${rawSavedModel})...`,
        isVerified: false,
      };
    }
    return {
      verifiedDefaultModel: '',
      label: `${savedProvider} / ${rawSavedModel} (saved; not verified in live inventory)`,
      isVerified: false,
    };
  }

  return {
    verifiedDefaultModel: '',
    label: `${savedProvider} / ${rawSavedModel} (saved; select provider to verify live inventory)`,
    isVerified: false,
  };
}

export default function ModelSettings() {
  const isMobile = useIsMobile();
  const [settings, setSettings] = useState<ModelSettingsResponse | null>(null);
  const [selectedProvider, setSelectedProvider] = useState('builtin_vllm');
  const [providerSearch, setProviderSearch] = useState('');
  const [selectedModel, setSelectedModel] = useState('');
  const [runtimeSource, setRuntimeSource] = useState<'host' | 'container' | ''>('');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [isEditingApiKey, setIsEditingApiKey] = useState(false);
  const [apiKeyHeader, setApiKeyHeader] = useState('Authorization');
  const [apiKeyPrefix, setApiKeyPrefix] = useState('Bearer');
  const [availableModels, setAvailableModels] = useState<ProviderModel[]>([]);
  const [modelDiscoveryError, setModelDiscoveryError] = useState('');
  const [modelDiscoveryNotice, setModelDiscoveryNotice] = useState('');
  const [hermesInventoryReceipt, setHermesInventoryReceipt] = useState<{ provider: string; baseUrl: string; settings: ModelSettingsResponse | null } | null>(null);
  const [connectionDiagnostics, setConnectionDiagnostics] = useState<ProviderConnectionDiagnostics | null>(null);
  const [diagnosticsError, setDiagnosticsError] = useState('');
  const [isCheckingConnection, setIsCheckingConnection] = useState(false);
  const modelDiscoveryRequestId = useRef(0);
  const [isLoading, setIsLoading] = useState(true);
  const [settingsLoadError, setSettingsLoadError] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [isLoadingModels, setIsLoadingModels] = useState(false);
  const [isClearingKey, setIsClearingKey] = useState(false);
  const [isUpdatingChatAccess, setIsUpdatingChatAccess] = useState(false);
  const [isUpdatingUserSwitchPolicy, setIsUpdatingUserSwitchPolicy] = useState(false);
  const [userModelSelection, setUserModelSelection] = useState<UserModelSelectionReceipt | null>(null);
  const [isSavingUserModel, setIsSavingUserModel] = useState(false);
  const [chatResponseMode, setChatResponseMode] = useState<ChatResponseMode>('streaming_first');

  // Custom Provider State
  const [isCustomDialogOpen, setIsCustomDialogOpen] = useState(false);
  const [isAddingCustom, setIsAddingCustom] = useState(false);
  const [customProviderForm, setCustomProviderForm] = useState({
    name: '',
    displayName: '',
    description: '',
    baseUrl: '',
    model: '',
    authHeader: 'Authorization',
    authPrefix: 'Bearer',
  });

  const [apiKeyValidationState, setApiKeyValidationState] = useState<'idle' | 'validating' | 'valid' | 'invalid'>('idle');
  const [apiKeyValidationMessage, setApiKeyValidationMessage] = useState('');
  const validationRequestId = useRef(0);
  const { toast } = useToast();
  const { user } = useAuth();
  const settingsScopeRef = useRef<ApiPrincipalScope | null>(null);
  const currentSettingsRef = useRef<ModelSettingsResponse | null>(null);
  const rawWorkspaceReceipt = settings?.workspace_preference;
  const workspaceReceipt = isWorkspacePreferenceReceipt(rawWorkspaceReceipt)
    ? rawWorkspaceReceipt : null;
  const canManageRuntime = Boolean(user?.roles?.some((role) => role === 'admin' || role === 'super_admin'));
  const allowUserModelSwitching = settings?.allow_user_model_switching !== false;
  const canUsePersonalModelSwitch = allowUserModelSwitching || canManageRuntime;

  const normalizedSettings = useMemo(
    () => (settings ? normalizeModelSettingsResponse(settings) : null),
    [settings],
  );

  // Settings is a configuration and diagnostic surface. Browsing a disabled
  // or unconfigured registered provider never grants chat execution.
  const canSelectProvider = useCallback((provider?: { id: string } | null) => Boolean(provider?.id), []);

  const directoryProviders = useMemo(
    () => filterProviderDirectory(normalizedSettings?.providers || [], providerSearch),
    [normalizedSettings?.providers, providerSearch],
  );

  const selectedProviderDetails = useMemo(() => {
    return normalizedSettings?.providers.find((p) => p.id === selectedProvider) ?? null;
  }, [normalizedSettings, selectedProvider]);

  const selectableCloudProviders = useMemo(
    () => (normalizedSettings?.thirdPartyProviders || []).filter((provider) => canSelectProvider(provider)),
    [normalizedSettings?.thirdPartyProviders, canSelectProvider],
  );

  const verifiedModels = useMemo(() => availableModels.filter((model) =>
    selectedProviderDetails?.chat_model_visibility?.[model.id] !== false && (
      model.source === 'provider_live' ||
      (model.is_installed === true && (model.source === 'ollama_native' || model.source === 'local_runtime'))
    ),
  ), [availableModels, selectedProviderDetails?.chat_model_visibility]);

  const workspaceDefault = useMemo<WorkspaceDefaultPresentation>(() => {
    if (!workspaceReceipt) return {
      label: 'Saved workspace preference unavailable', isVerified: false, verifiedDefaultModel: '',
    };
    if (workspaceReceipt.mode === 'inherit') return {
      label: 'Inherit application defaults', isVerified: false, verifiedDefaultModel: '',
    };
    if (workspaceReceipt.mode === 'invalid') return {
      label: 'Invalid saved preference — select a model or inherit application defaults',
      isVerified: false, verifiedDefaultModel: '',
    };
    const pair = workspaceReceipt.model_selection;
    return resolveWorkspaceDefaultPresentation({
      savedProvider: pair.provider,
      savedModel: pair.model,
      normalizedSelectedModel: normalizedSettings?.selected_provider === pair.provider &&
        normalizedSettings?.selected_model === pair.model ? normalizedSettings.selected_model : '',
      inspectedProvider: selectedProvider,
      verifiedModels,
      isLoadingModels,
      modelDiscoveryError,
    });
  }, [workspaceReceipt, normalizedSettings, selectedProvider, verifiedModels, isLoadingModels, modelDiscoveryError]);

  const hasUnsavedSelection = Boolean(normalizedSettings && selectedModel && (
    selectedProvider !== (workspaceReceipt?.model_selection.provider ?? normalizedSettings.selected_provider) ||
    selectedModel !== (workspaceReceipt?.model_selection.model ?? normalizedSettings.selected_model)
  ));

  const canSaveProviderConnection = Boolean(
    selectedProviderDetails?.supports_base_url_override ||
    (selectedProviderDetails?.runtime_options?.length && runtimeSource) ||
    selectedProviderDetails?.supports_custom_auth ||
    isEditingApiKey
  );

  // The proxy has no shared health probe: an authenticated inventory read tied
  // to the saved settings is the only evidence that its connection works.
  const hermesProxyInventoryVerified =
    selectedProviderDetails?.id === 'hermes_proxy' &&
    hermesInventoryReceipt?.provider === selectedProviderDetails.id &&
    hermesInventoryReceipt?.baseUrl === (selectedProviderDetails.base_url || selectedProviderDetails.default_base_url) &&
    hermesInventoryReceipt?.settings === settings &&
    verifiedModels.length > 0;

  const providerReadyForChat = Boolean(
    selectedProviderDetails?.enabled === true &&
    selectedProviderDetails?.chat_enabled !== false &&
    selectedProviderDetails?.is_configured === true &&
    (selectedProviderDetails.id === 'hermes_proxy'
      ? hermesProxyInventoryVerified
      : selectedProviderDetails.healthy === true && selectedProviderDetails.health_status === 'healthy') &&
    verifiedModels.length > 0 &&
    !isLoadingModels &&
    !modelDiscoveryError,
  );
  const configuredEndpoint = normalizeDisplayBaseUrl(
    selectedProviderDetails?.base_url || selectedProviderDetails?.default_base_url,
  );
  const connectionPresentation = useMemo(
    () => resolveHermesConnectionPresentation(connectionDiagnostics),
    [connectionDiagnostics],
  );
  const canSetWorkspaceDefault = providerReadyForChat &&
    !isEditingApiKey &&
    (!selectedProviderDetails?.supports_base_url_override ||
      normalizeDisplayBaseUrl(baseUrl) === configuredEndpoint) &&
    verifiedModels.some((model) => model.id === selectedModel);

  const selectedProviderLabel = useMemo(() => {
    if (!selectedProviderDetails) return '';
    return getRuntimeDisplayName(selectedProviderDetails.id, selectedProviderDetails.display_name);
  }, [selectedProviderDetails]);

  const connectionTarget = useMemo(() => {
    const value = selectedProviderDetails?.safe_diagnostic_metadata?.connection_target;
    return typeof value === 'string' ? value : '';
  }, [selectedProviderDetails]);

  const usesRuntimeOptions = Boolean(selectedProviderDetails?.runtime_options?.length);

  const selectedRuntimeOption = useMemo(() => {
    if (!usesRuntimeOptions) return null;
    return selectedProviderDetails?.runtime_options?.find((option) => option.source === runtimeSource) ?? null;
  }, [selectedProviderDetails, runtimeSource, usesRuntimeOptions]);

  const requiresLiveModelInventory = selectedProvider === 'ollama';
  const canEnterModelManually = selectedProviderDetails?.provider_type === 'custom'
    || selectedProviderDetails?.supports_manual_model_entry === true;

  const fallbackProviderModels = useMemo(
    () =>
      (selectedProviderDetails?.models ?? []).map((model) => ({
        id: model.id,
        name: model.name,
        source: model.source ?? 'runtime',
      })),
    [selectedProviderDetails],
  );

  const applyNormalizedSettings = useCallback((response: ModelSettingsResponse) => {
    const normalized = normalizeModelSettingsResponse(response);
    currentSettingsRef.current = response;
    setHermesInventoryReceipt(null);
    setSettings(response);
    setSelectedProvider(normalized.selected_provider);
    setSelectedModel(normalized.selected_model);
    setChatResponseMode(normalizeChatResponseMode(response.chat_response_mode));
    setApiKey('');
    setIsEditingApiKey(false);
    setApiKeyValidationState('idle');
    setApiKeyValidationMessage('');
    return normalized;
  }, []);

  const loadSettings = useCallback(async () => {
    setIsLoading(true);
    setSettingsLoadError('');
    settingsScopeRef.current = null;
    currentSettingsRef.current = null;
    setHermesInventoryReceipt(null);
    modelDiscoveryRequestId.current += 1;
    setIsLoadingModels(false);
    try {
      const actor = authService.getCurrentUser();
      const scope = actor && captureApiPrincipalScope(actor.tenant_id, actor.user_id);
      if (!scope) throw new Error('Sign in to load model settings.');
      const response = await apiClient.get<ModelSettingsResponse>('/api/settings/model', scope);
      if (!isCurrentApiPrincipalScope(scope)) return;
      settingsScopeRef.current = scope;
      applyNormalizedSettings(response);
      try {
        const selectionResponse = await apiClient.get<UserModelSelectionReceipt>('/api/settings/model-selection', scope);
        if (isCurrentApiPrincipalScope(scope) && selectionResponse && typeof selectionResponse.revision === 'number') {
          setUserModelSelection(selectionResponse);
        }
      } catch {
        // Personal model-selection endpoint is optional in isolated test environments.
      }
    } catch (error) {
      const message = formatErrorMessage(error, 'Karen could not load the saved model configuration.');
      setSettingsLoadError(message);
      toast({
        title: 'Unable to load model settings',
        description: message,
        variant: 'destructive',
      });
    } finally {
      setIsLoading(false);
    }
  }, [applyNormalizedSettings, toast]);

  const loadProviderModels = useCallback(async (
    providerId: string,
    providerBaseUrl?: string,
  ) => {
    const scope = settingsScopeRef.current;
    if (!providerId || !scope || !isCurrentApiPrincipalScope(scope)) return;
    const requestId = ++modelDiscoveryRequestId.current;
    const settingsSnapshot = currentSettingsRef.current;
    setHermesInventoryReceipt(null);
    setModelDiscoveryError('');
    setModelDiscoveryNotice('');
    setIsLoadingModels(true);
    try {
      const query = providerBaseUrl?.trim() ? `?base_url=${encodeURIComponent(providerBaseUrl.trim())}` : '';
      const response = await apiClient.get<ProviderModelsResponse>(`/api/settings/model/providers/${encodeURIComponent(providerId)}/models${query}`, scope);
      if (requestId !== modelDiscoveryRequestId.current || !isCurrentApiPrincipalScope(scope)) return;
      if (providerId === 'hermes_proxy' && (
        response.provider !== providerId || response.base_url !== providerBaseUrl ||
        response.workspace_inventory_verified !== true || response.live_discovery_failed === true ||
        currentSettingsRef.current !== settingsSnapshot
      )) throw new Error('Hermes proxy authenticated inventory could not be verified.');
      if (providerId === 'hermes_proxy' && response.base_url) {
        setHermesInventoryReceipt({ provider: providerId, baseUrl: response.base_url, settings: settingsSnapshot });
      }
      const discovered = normalizeDiscoveredProviderModels(providerId, response.models || []);
      setModelDiscoveryNotice(getProviderModelDiscoveryNotice(response));
      setAvailableModels(discovered);
      // Discovery refresh is read-only. It must not silently select a new
      // workspace default or turn an unavailable saved model into a draft.
    } catch (error) {
      if (requestId !== modelDiscoveryRequestId.current || !isCurrentApiPrincipalScope(scope)) return;
      const message = formatErrorMessage(error, `Karen could not refresh models for ${providerId}.`);
      setModelDiscoveryError(message);
      // A failed endpoint is never evidence that a managed model is
      // available, regardless of its saved or catalog-selected ID.
      setAvailableModels([]);
      // Preserve the user's draft and report the discovery error. It must
      // never silently become a different model.
      toast({
        title: 'Model discovery failed',
        description: message,
        variant: 'destructive',
      });
    } finally {
      if (requestId === modelDiscoveryRequestId.current) {
        setIsLoadingModels(false);
      }
    }
  }, [toast]);

  useEffect(() => { void loadSettings(); }, [loadSettings, user?.tenant_id, user?.user_id]);

  useEffect(() => {
    if (!selectedProviderDetails) return;
    // No provider-model combination is chosen merely by opening Settings.
    const selectedSource = selectedProviderDetails.runtime_source === 'container'
      ? 'container' : selectedProviderDetails.runtime_source === 'host' ? 'host' : '';
    // Preserve the committed connection even when neither runtime label
    // describes it. Selecting a different runtime requires explicit input.
    const providerBaseUrl = normalizeDisplayBaseUrl(
      selectedProviderDetails.base_url || selectedProviderDetails.default_base_url || '',
    );
    setRuntimeSource(usesRuntimeOptions ? selectedSource : '');
    setBaseUrl(providerBaseUrl);
    setApiKey('');
    setIsEditingApiKey(false);
    setApiKeyValidationState('idle');
    setApiKeyValidationMessage('');
    setApiKeyHeader(selectedProviderDetails.api_key_header || 'Authorization');
    setApiKeyPrefix(selectedProviderDetails.api_key_prefix ?? 'Bearer');
    setAvailableModels(requiresLiveModelInventory ? [] : fallbackProviderModels);
    setSelectedModel(
      selectedProviderDetails.id === normalizedSettings?.selected_provider
        ? normalizedSettings.selected_model
        : '',
    );
    if (selectedProviderDetails.enabled === true) {
      void loadProviderModels(selectedProviderDetails.id, providerBaseUrl);
    } else {
      setModelDiscoveryError('');
      setModelDiscoveryNotice('Provider disabled. Enable it in Admin settings before checking live models.');
    }
  }, [canEnterModelManually, fallbackProviderModels, loadProviderModels, normalizedSettings?.selected_model, normalizedSettings?.selected_provider, requiresLiveModelInventory, selectedProviderDetails, usesRuntimeOptions]);

  useEffect(() => {
    // Once live discovery confirms the backend-persisted default model is
    // genuinely installed/available for the inspected provider, reflect it in
    // the selector if the user has not drafted a different choice.
    if (
      !selectedModel &&
      workspaceDefault.isVerified &&
      workspaceDefault.verifiedDefaultModel &&
      selectedProvider === normalizedSettings?.selected_provider
    ) {
      setSelectedModel(workspaceDefault.verifiedDefaultModel);
    }
  }, [
    normalizedSettings?.selected_provider,
    selectedModel,
    selectedProvider,
    workspaceDefault.isVerified,
    workspaceDefault.verifiedDefaultModel,
  ]);

  useEffect(() => {
    if (!selectedProviderDetails?.requires_api_key || !isEditingApiKey) {
      setApiKeyValidationState('idle');
      setApiKeyValidationMessage(
        selectedProviderDetails?.api_key_configured
          ? `${selectedProviderLabel || selectedProviderDetails?.display_name} key is stored, but has not been verified in this session.`
          : '',
      );
      return;
    }
    const candidateKey = apiKey.trim();
    if (!candidateKey) {
      setApiKeyValidationState('idle');
      setApiKeyValidationMessage('');
      return;
    }
    const currentRequestId = ++validationRequestId.current;
    setApiKeyValidationState('validating');
    setApiKeyValidationMessage(`Validating ${selectedProviderLabel || selectedProviderDetails.display_name} key...`);

    const timeoutId = window.setTimeout(async () => {
      try {
        const response = await apiClient.post<{ valid: boolean; status: string; message: string; }>('/api/settings/model/validate', {
          provider: selectedProviderDetails.id,
          model: selectedModel,
          api_key: candidateKey,
          base_url: selectedProviderDetails.supports_base_url_override ? baseUrl.trim() || undefined : undefined,
        });
        if (validationRequestId.current !== currentRequestId) return;
        setApiKeyValidationState(response.valid === true && response.status === 'verified' ? 'valid' : 'invalid');
        setApiKeyValidationMessage(
          response.valid === true && response.status === 'verified'
            ? response.message
            : formatProviderCredentialMessage(selectedProviderLabel || selectedProviderDetails.display_name, response.message),
        );
      } catch (error) {
        if (validationRequestId.current !== currentRequestId) return;
        setApiKeyValidationState('invalid');
        setApiKeyValidationMessage(
          formatProviderCredentialMessage(
            selectedProviderLabel || selectedProviderDetails.display_name,
            formatErrorMessage(error, `Unable to validate ${selectedProviderLabel || selectedProviderDetails.display_name} key.`),
          ),
        );
      }
    }, 450);
    return () => { window.clearTimeout(timeoutId); };
  }, [apiKey, baseUrl, isEditingApiKey, selectedModel, selectedProviderDetails, selectedProviderLabel]);

  const validateProviderCredentialsBeforeSave = async (): Promise<boolean> => {
    if (!selectedProviderDetails?.requires_api_key) return true;

    if (apiKeyValidationState === 'validating') {
      const message = `Validation for ${selectedProviderLabel || selectedProviderDetails.display_name} is still in progress. Wait for it to finish before saving.`;
      setApiKeyValidationState('invalid');
      setApiKeyValidationMessage(message);
      toast({ title: 'Credential check still running', description: message, variant: 'destructive' });
      return false;
    }

    try {
      const response = await apiClient.post<{ valid: boolean; status: string; message: string; }>('/api/settings/model/validate', {
        provider: selectedProviderDetails.id,
        model: selectedModel.trim(),
        api_key: apiKey.trim() || undefined,
        base_url: selectedProviderDetails.supports_base_url_override ? baseUrl.trim() || undefined : undefined,
      });

      if (response.valid !== true || response.status !== 'verified') {
        const message = formatProviderCredentialMessage(selectedProviderLabel || selectedProviderDetails.display_name, response.message);
        setApiKeyValidationState('invalid');
        setApiKeyValidationMessage(message);
        setIsEditingApiKey(true);
        toast({
          title: `${selectedProviderLabel || selectedProviderDetails.display_name} credential rejected`,
          description: message,
          variant: 'destructive',
        });
        return false;
      }

      setApiKeyValidationState('valid');
      setApiKeyValidationMessage(response.message);
      return true;
    } catch (error) {
      const message = formatProviderCredentialMessage(
        selectedProviderLabel || selectedProviderDetails.display_name,
        formatErrorMessage(error, `Unable to validate ${selectedProviderLabel || selectedProviderDetails.display_name} key.`),
      );
      setApiKeyValidationState('invalid');
      setApiKeyValidationMessage(message);
      setIsEditingApiKey(true);
      toast({
        title: `${selectedProviderLabel || selectedProviderDetails.display_name} credential rejected`,
        description: message,
        variant: 'destructive',
      });
      return false;
    }
  };

  const handleSave = async (setWorkspaceDefault: boolean) => {
    if (!canManageRuntime || !selectedProviderDetails) return;
    if (setWorkspaceDefault && !canSetWorkspaceDefault) {
      toast({
        title: 'Model is not ready for chat',
        description: 'Verify the connection and choose a live, healthy model before setting the workspace default.',
        variant: 'destructive',
      });
      return;
    }

    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) {
      toast({ title: 'Reload model settings', description: 'Authenticated settings scope changed.', variant: 'destructive' });
      return;
    }
    setIsSaving(true);
    try {
      const submittedApiKey = isEditingApiKey ? apiKey.trim() : '';
      if (!setWorkspaceDefault && isEditingApiKey && !submittedApiKey) {
        toast({
          title: 'API key required',
          description: 'Enter the new key, or cancel editing to keep the currently stored credential.',
          variant: 'destructive',
        });
        return;
      }
      if (setWorkspaceDefault && selectedProviderDetails.requires_api_key) {
        // A default cannot be promoted while an unsaved credential is being
        // edited. Keep the auth guard as defense in depth for a missing key.
        const needsNewKey = isEditingApiKey || !selectedProviderDetails.api_key_configured;
        if (needsNewKey && !await validateProviderCredentialsBeforeSave()) return;
      }
      // Connection-only saves may store an unverified candidate. It remains
      // ineligible for chat until backend health and live inventory confirm it.

      if (!isCurrentApiPrincipalScope(scope)) throw new Error('Authenticated settings scope changed. Reload settings.');
      if (setWorkspaceDefault && (!workspaceReceipt || workspaceReceipt.revision >= Number.MAX_SAFE_INTEGER)) {
        throw new Error('Workspace preference revision unavailable. Reload settings.');
      }
      // Connection edits never send workspace settings or model choices.
      const response = await apiClient.put<ModelSettingsResponse>(
        '/api/settings/model',
        setWorkspaceDefault
          ? buildWorkspaceDefaultSavePayload({
              provider: selectedProvider,
              model: selectedModel,
              chatResponseMode,
              revision: workspaceReceipt!.revision,
            })
          : {
              // Infrastructure edits are a separate super-admin-gated action
              // in multi-tenant deployments. Do not attach these fields to
              // a tenant-local workspace-default update.
              provider: selectedProvider,
              base_url: selectedProviderDetails.supports_base_url_override ? baseUrl.trim() : undefined,
              runtime_source: usesRuntimeOptions && runtimeSource ? runtimeSource : undefined,
              api_key: submittedApiKey || undefined,
              api_key_header: selectedProviderDetails.supports_custom_auth ? apiKeyHeader.trim() : undefined,
              api_key_prefix: selectedProviderDetails.supports_custom_auth ? apiKeyPrefix : undefined,
            },
        {},
        scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return;
      if (setWorkspaceDefault) {
        const confirmed = response.workspace_preference;
        if (!isWorkspacePreferenceReceipt(confirmed) ||
            confirmed.revision !== workspaceReceipt!.revision + 1 || confirmed.mode !== 'custom' ||
            confirmed.model_selection.provider !== selectedProvider ||
            confirmed.model_selection.model !== selectedModel.trim() ||
            response.chat_response_mode !== chatResponseMode) {
          throw new Error('Workspace preference save could not be confirmed. Refresh settings.');
        }
        applyNormalizedSettings(response);
      } else {
        currentSettingsRef.current = response;
        setHermesInventoryReceipt(null);
        setSettings(response);
        setApiKey('');
        setIsEditingApiKey(false);
        setApiKeyValidationState('idle');
        setApiKeyValidationMessage('');
        void loadProviderModels(selectedProvider, baseUrl);
      }
      toast({
        title: setWorkspaceDefault ? 'Workspace default updated' : 'Provider connection settings saved',
        description: setWorkspaceDefault
          ? 'The backend confirmed the saved default. Karen will still report the actual model for each response.'
          : 'Connection details were stored. Credentials and live model access remain unverified until Karen confirms them.',
      });
    } catch (error) {
      const message = formatProviderCredentialMessage(
        selectedProviderLabel || selectedProviderDetails.display_name,
        formatErrorMessage(error, 'Karen could not save configuration.'),
      );
      setApiKeyValidationState('invalid');
      setApiKeyValidationMessage(message);
      setIsEditingApiKey(true);
      toast({ title: 'Save not confirmed', description: message, variant: 'destructive' });
      // A failed multi-store request may have committed some changes. Read
      // the backend again instead of claiming either success or rollback.
      await loadSettings();
    } finally {
      setIsSaving(false);
    }
  };

  const handleWorkspacePreference = async (inherit: boolean) => {
    const scope = settingsScopeRef.current;
    if (!canManageRuntime || !workspaceReceipt || isSaving) return;
    if (!scope || !isCurrentApiPrincipalScope(scope) || workspaceReceipt.revision >= Number.MAX_SAFE_INTEGER) {
      toast({ title: 'Reload model settings', description: 'Workspace preference or authenticated scope changed.', variant: 'destructive' });
      return;
    }
    setIsSaving(true);
    try {
      const response = await apiClient.put<ModelSettingsResponse>('/api/settings/model', {
        expected_workspace_revision: workspaceReceipt.revision,
        ...(inherit ? { workspace_mode: 'inherit' } : { chat_response_mode: chatResponseMode }),
      }, {}, scope);
      if (!isCurrentApiPrincipalScope(scope)) return;
      const receipt = response.workspace_preference;
      if (!isWorkspacePreferenceReceipt(receipt) || receipt.revision !== workspaceReceipt.revision + 1 ||
          (inherit ? receipt.mode !== 'inherit' :
            receipt.mode !== workspaceReceipt.mode ||
            receipt.model_selection.provider !== workspaceReceipt.model_selection.provider ||
            receipt.model_selection.model !== workspaceReceipt.model_selection.model ||
            response.chat_response_mode !== chatResponseMode)) {
        throw new Error('Workspace preference save could not be confirmed. Refresh settings.');
      }
      applyNormalizedSettings(response);
      toast({ title: inherit ? 'Workspace now inherits application defaults' : 'Response mode saved' });
    } catch (error) {
      toast({ title: 'Save not confirmed', description: formatErrorMessage(error, 'Refresh settings and try again.'), variant: 'destructive' });
      await loadSettings();
    } finally {
      setIsSaving(false);
    }
  };

  const handleClearApiKey = async () => {
    if (!canManageRuntime) return;
    if (!selectedProviderDetails?.api_key_configured) return;
    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    setIsClearingKey(true);
    try {
      const response = await apiClient.put<ModelSettingsResponse>('/api/settings/model', {
        provider: selectedProvider,
        clear_api_key: true,
      }, {}, scope);
      if (!isCurrentApiPrincipalScope(scope)) return;
      applyNormalizedSettings(response);
      setApiKey('');
      toast({ title: 'API key removed', description: `${selectedProviderLabel || selectedProviderDetails.display_name} credentials cleared.` });
    } catch (error) {
      toast({ title: 'Credential removal not confirmed', description: formatErrorMessage(error, 'Failed to clear credential.'), variant: 'destructive' });
      await loadSettings();
    } finally { setIsClearingKey(false); }
  };

  const handleAdminChatAccessChange = async (change: {
    provider_enabled?: boolean;
    chat_enabled?: boolean;
    model_id?: string;
    model_enabled?: boolean;
  }) => {
    if (!canManageRuntime || !selectedProviderDetails || isUpdatingChatAccess) return;
    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    setIsUpdatingChatAccess(true);
    try {
      const confirmed = await apiClient.patch<ModelSettingsResponse>(
        `/api/settings/model/providers/${encodeURIComponent(selectedProviderDetails.id)}/chat-access`,
        change, {}, scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return;
      // The server is the only source of persisted configuration truth.
      // Do not silently change the workspace's selected provider or model.
      currentSettingsRef.current = confirmed;
      setHermesInventoryReceipt(null);
      setSettings(confirmed);
      toast({
        title: 'Chat access updated',
        description: 'Saved provider and model chat options. Live readiness still determines availability.',
      });
    } catch (error) {
      toast({
        title: 'Chat access update not confirmed',
        description: formatErrorMessage(error, 'Karen could not save chat availability.'),
        variant: 'destructive',
      });
      await loadSettings();
    } finally {
      setIsUpdatingChatAccess(false);
    }
  };

  const loadConnectionDiagnostics = useCallback(async (providerId: string, probe: boolean) => {
    const scope = settingsScopeRef.current;
    if (!providerId || !scope || !isCurrentApiPrincipalScope(scope)) return null;
    try {
      const result = await apiClient.get<ProviderConnectionDiagnostics>(
        `/api/settings/model/providers/${encodeURIComponent(providerId)}/connection-diagnostics?probe=${probe ? 'true' : 'false'}`,
        scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return null;
      setConnectionDiagnostics(result);
      setDiagnosticsError('');
      return result;
    } catch (error) {
      if (!isCurrentApiPrincipalScope(scope)) return null;
      setDiagnosticsError(
        formatErrorMessage(error, 'Karen could not read the Hermes proxy connection state.'),
      );
      return null;
    }
  }, []);

  // Configuration-only facts on selection; the network probe stays explicit.
  useEffect(() => {
    if (!canManageRuntime || selectedProvider !== 'hermes_proxy') {
      setConnectionDiagnostics(null);
      setDiagnosticsError('');
      return;
    }
    void loadConnectionDiagnostics('hermes_proxy', false);
  }, [canManageRuntime, selectedProvider, loadConnectionDiagnostics]);

  const copySetupSnippet = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast({ title: 'Setup snippet copied' });
    } catch {
      toast({
        title: 'Copy unavailable',
        description: 'Select the snippet and copy it manually.',
        variant: 'destructive',
      });
    }
  };

  const handleCheckConnection = async () => {
    if (!canManageRuntime || !selectedProviderDetails || isCheckingConnection) return;
    setIsCheckingConnection(true);
    try {
      const result = await loadConnectionDiagnostics(selectedProviderDetails.id, true);
      if (!result) return;
      if (result.probe.error_code) {
        toast({
          title: 'Connection check failed',
          description: CONNECTION_ERROR_MESSAGES[result.probe.error_code]
            ?? 'The proxy could not be verified.',
          variant: 'destructive',
        });
        return;
      }
      toast({
        title: 'Connection verified',
        description: `${result.probe.model_count ?? 0} models returned by the proxy.`,
      });
      // Discovery refresh is read-only and never silently changes the selection.
      await loadProviderModels(selectedProviderDetails.id, configuredEndpoint || undefined);
    } finally {
      setIsCheckingConnection(false);
    }
  };

  const handleSaveUserModelSelection = async (clear = false) => {
    if (!canUsePersonalModelSwitch || isSavingUserModel) return;
    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    const expectedRevision = userModelSelection?.revision ?? 0;
    if (!clear && (!selectedProvider || !selectedModel.trim())) {
      toast({
        title: 'Choose a provider and model',
        description: 'Select an enabled provider and model before saving your active selection.',
        variant: 'destructive',
      });
      return;
    }
    setIsSavingUserModel(true);
    try {
      const confirmed = await apiClient.put<UserModelSelectionReceipt>(
        '/api/settings/model-selection',
        clear
          ? { provider: null, model: null, expected_revision: expectedRevision }
          : { provider: selectedProvider, model: selectedModel.trim(), expected_revision: expectedRevision },
        {},
        scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return;
      setUserModelSelection(confirmed);
      publishSavedModelRequestChange(
        scope,
        confirmed.mode === 'custom' &&
          confirmed.model_selection.provider &&
          confirmed.model_selection.model
          ? {
              provider: confirmed.model_selection.provider,
              model: confirmed.model_selection.model,
            }
          : null,
      );
      toast({
        title: clear ? 'Reset to workspace default' : 'Active model updated',
        description: clear
          ? 'Your chats will now follow the workspace default model.'
          : `Your active model is now ${selectedProviderLabel || selectedProvider} / ${selectedModel.trim()}.`,
      });
    } catch (error) {
      toast({
        title: 'Could not update active model',
        description: formatErrorMessage(error, 'Karen could not save your model selection.'),
        variant: 'destructive',
      });
      await loadSettings();
    } finally {
      setIsSavingUserModel(false);
    }
  };

  const handleGlobalUserModelSwitchingChange = async (enabled: boolean) => {
    if (!canManageRuntime || isUpdatingUserSwitchPolicy) return;
    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    setIsUpdatingUserSwitchPolicy(true);
    try {
      const confirmed = await apiClient.put<ModelSettingsResponse>(
        '/api/settings/model',
        { allow_user_model_switching: enabled },
        {},
        scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return;
      currentSettingsRef.current = confirmed;
      setSettings(confirmed);
      toast({
        title: enabled ? 'User model switching enabled' : 'User model switching disabled',
        description: enabled
          ? 'Signed-in users can switch between authorized providers and models.'
          : 'Non-admin users are locked to the workspace default model.',
      });
    } catch (error) {
      toast({
        title: 'Policy update not confirmed',
        description: formatErrorMessage(error, 'Karen could not update user model switching policy.'),
        variant: 'destructive',
      });
      await loadSettings();
    } finally {
      setIsUpdatingUserSwitchPolicy(false);
    }
  };

  const handleCreateCustomProvider = async () => {
    if (!canManageRuntime) return;
    if (!customProviderForm.name.trim() || !customProviderForm.displayName.trim() || !customProviderForm.baseUrl.trim() || !customProviderForm.model.trim()) {
      toast({ title: 'Missing details', description: 'All fields except description are required.', variant: 'destructive' });
      return;
    }
    const scope = settingsScopeRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    setIsAddingCustom(true);
    try {
      const response = await apiClient.post<ModelSettingsResponse>('/api/settings/model/providers/custom', {
        name: customProviderForm.name.trim(),
        display_name: customProviderForm.displayName.trim(),
        description: customProviderForm.description.trim() || undefined,
        base_url: customProviderForm.baseUrl.trim(),
        model: customProviderForm.model.trim(),
        api_key_header: customProviderForm.authHeader.trim() || undefined,
        api_key_prefix: customProviderForm.authPrefix,
      }, {}, scope);
      if (!isCurrentApiPrincipalScope(scope)) return;
      applyNormalizedSettings(response);
      setIsCustomDialogOpen(false);
      setCustomProviderForm({ name: '', displayName: '', description: '', baseUrl: '', model: '', authHeader: 'Authorization', authPrefix: 'Bearer' });
      toast({ title: 'Custom provider registered', description: `${customProviderForm.displayName} must be verified before it is available in chat.` });
    } catch (error) {
      toast({ title: 'Provider registration not confirmed', description: formatErrorMessage(error, 'Could not create provider.'), variant: 'destructive' });
      await loadSettings();
    } finally { setIsAddingCustom(false); }
  };

  if (isLoading) {
    return (
      <Card className="border-none bg-transparent shadow-none">
        <CardContent className="flex h-64 items-center justify-center">
          <div className="flex flex-col items-center gap-2">
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
            <p className="text-sm text-muted-foreground">Initializing Model Intelligence...</p>
          </div>
        </CardContent>
      </Card>
    );
  }

  if (!settings || settingsLoadError) {
    return (
      <Alert variant="destructive" role="alert" className="space-y-3">
        <AlertDescription>
          <p className="font-semibold">Model settings are unavailable</p>
          <p className="mt-1">{settingsLoadError || 'Karen did not return a usable model configuration.'}</p>
          <p className="mt-2">The current saved provider and model selection could not be confirmed.</p>
          <Button type="button" variant="outline" className="mt-3" onClick={() => void loadSettings()}>
            <RefreshCw className="mr-2 h-4 w-4" aria-hidden="true" /> Retry loading settings
          </Button>
        </AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      {user?.tenant_id && user.user_id && (
        <PersonalModelCredentials
          key={user.tenant_id + ':' + user.user_id + ':' + selectedProvider}
          tenantId={user.tenant_id} userId={user.user_id}
          provider={selectedProviderDetails}
        />
      )}
      {!canManageRuntime && (
        <Alert role="status" className="border-border/60">
          <ShieldCheck className="h-4 w-4" aria-hidden="true" />
          <AlertDescription className="text-sm">
            Shared provider connections and shared API credentials are administered by your workspace.{' '}
            {allowUserModelSwitching
              ? 'You can choose any enabled provider and model below as your active model, or add your own personal API key above.'
              : 'Model switching is currently disabled by your administrator. Your chats use the workspace default model.'}
          </AlertDescription>
        </Alert>
      )}
      {canUsePersonalModelSwitch && (
        <div role="status" className="rounded-xl border border-primary/30 bg-primary/5 px-4 py-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-semibold">
              My active model:{' '}
              {userModelSelection?.mode === 'custom' && userModelSelection.model_selection.provider && userModelSelection.model_selection.model
                ? `${getRuntimeDisplayName(userModelSelection.model_selection.provider)} / ${userModelSelection.model_selection.model}`
                : `Inheriting workspace default (${workspaceDefault.label})`}
            </p>
            {userModelSelection?.mode === 'custom' && (
              <Button
                size="sm"
                variant="outline"
                disabled={isSavingUserModel}
                onClick={() => void handleSaveUserModelSelection(true)}
              >
                Reset to workspace default
              </Button>
            )}
          </div>
          <p className="mt-1 text-muted-foreground">
            Pick any enabled provider and model below, then click <span className="font-medium text-foreground">Use as my active model</span>.
          </p>
        </div>
      )}
      <div role="status" className="rounded-xl border border-border/60 bg-muted/20 px-4 py-3 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="font-semibold">Workspace default: {workspaceDefault.label}</p>
          {canManageRuntime && workspaceReceipt && workspaceReceipt.mode !== 'inherit' && (
            <Button size="sm" variant="outline" disabled={isSaving}
              onClick={() => void handleWorkspacePreference(true)}>
              Inherit application defaults
            </Button>
          )}
        </div>
        <p className="mt-1 text-muted-foreground">
          {hasUnsavedSelection
            ? 'New default chosen but not saved. Use Set as workspace default after this model becomes ready.'
            : 'Browsing a provider below does not change the workspace default. Only live-ready models are offered for chat.'}
        </p>
        {canManageRuntime && (
          <label htmlFor="admin-allow-user-model-switching" className="mt-3 flex items-center gap-3 border-t border-border/40 pt-3 text-sm">
            <Checkbox
              id="admin-allow-user-model-switching"
              checked={allowUserModelSwitching}
              disabled={isUpdatingUserSwitchPolicy}
              onCheckedChange={(checked) => void handleGlobalUserModelSwitchingChange(checked === true)}
            />
            <span>Allow users to switch providers and models globally</span>
          </label>
        )}
      </div>
      <div className={cn("grid gap-8 pb-32", !isMobile && "grid-cols-12")}>
        {/* Main Configuration Card */}
        <div className={cn("space-y-6", !isMobile ? "col-span-12 xl:col-span-8" : "w-full")}>
          <Card className="border-border/40 shadow-sm transition-all hover:shadow-md">
            <CardHeader className="border-b bg-muted/20 pb-4">
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl font-bold flex items-center gap-2">
                    <Bot className="h-5 w-5 text-primary" /> Provider connections
                  </CardTitle>
                  <CardDescription>Find a local runtime or cloud service, configure its connection, and verify models before choosing a workspace default.</CardDescription>
                </div>
                <TooltipProvider>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button variant="outline" size="icon" className="rounded-full">
                        <InfoIcon className="h-4 w-4" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs">
                      Provider behavior depends on backend runtime availability, credential status, and configured fallback policy.
                    </TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              </div>
            </CardHeader>
            <CardContent className="pt-6 space-y-8">
              {selectedProviderDetails && (
                <div role="status" className="rounded-xl border border-border/60 px-4 py-3 text-sm">
                  <p className="font-semibold">
                    {selectedProviderLabel}: {providerReadyForChat ? 'Ready for chat' : selectedProviderDetails.chat_enabled === false ? 'Hidden from chat by administrator' : 'Setup or verification required'}
                  </p>
                  <p className="mt-1 text-muted-foreground">
                    {selectedProviderDetails.enabled !== true
                      ? 'This provider is disabled.'
                      : selectedProviderDetails.is_configured !== true
                        ? 'Connection is not configured. Add credentials or a reachable runtime, then save the connection.'
                        : selectedProviderDetails.id === 'hermes_proxy'
                          ? (hermesProxyInventoryVerified
                              ? 'Proxy inventory verified for this connection. Select a verified model to set the workspace default.'
                              : 'Run the connection check to verify the proxy and load its live model inventory.')
                          : selectedProviderDetails.health_status !== 'healthy'
                            ? 'Connection is saved, but runtime health is not confirmed. Check the provider and refresh its inventory.'
                            : verifiedModels.length === 0
                              ? 'No live-verified models yet. Refresh model discovery; catalog entries are not chat-ready.'
                              : 'Live model inventory is available. Select a verified model to set the workspace default.'}
                  </p>
                </div>
              )}

              {/* Provider Selection */}
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <Label htmlFor="ai-provider" className="text-sm font-semibold uppercase tracking-wider text-muted-foreground/80">Provider to inspect or configure</Label>
                  {canManageRuntime && <Dialog open={isCustomDialogOpen} onOpenChange={setIsCustomDialogOpen}>
                    <DialogTrigger asChild>
                      <Button variant="ghost" size="sm" className="h-8 text-primary hover:text-primary hover:bg-primary/5">
                        <PlusCircle className="mr-2 h-4 w-4" /> Add Custom
                      </Button>
                    </DialogTrigger>
                    <DialogContent className="sm:max-w-[500px]">
                      <DialogHeader>
                        <DialogTitle>Add Custom AI Provider</DialogTitle>
                        <DialogDescription>Add any OpenAI-compatible endpoint that Karen should communicate with.</DialogDescription>
                      </DialogHeader>
                      <div className="grid gap-4 py-4">
                        <div className="grid grid-cols-2 gap-4">
                          <div className="space-y-2">
                            <Label htmlFor="c-p-id">Unique ID</Label>
                            <Input id="c-p-id" value={customProviderForm.name} onChange={(e) => setCustomProviderForm({...customProviderForm, name: e.target.value})} placeholder="e.g. together-ai" />
                          </div>
                          <div className="space-y-2">
                            <Label htmlFor="c-p-display">Display Name</Label>
                            <Input id="c-p-display" value={customProviderForm.displayName} onChange={(e) => setCustomProviderForm({...customProviderForm, displayName: e.target.value})} placeholder="Together AI" />
                          </div>
                        </div>
                        <div className="space-y-2">
                          <Label htmlFor="c-p-url">Base URL</Label>
                          <Input id="c-p-url" value={customProviderForm.baseUrl} onChange={(e) => setCustomProviderForm({...customProviderForm, baseUrl: e.target.value})} placeholder="https://api.together.xyz/v1" />
                        </div>
                        <div className="grid grid-cols-2 gap-4">
                          <div className="space-y-2">
                            <Label htmlFor="c-p-model">Default Model</Label>
                            <Input id="c-p-model" value={customProviderForm.model} onChange={(e) => setCustomProviderForm({...customProviderForm, model: e.target.value})} placeholder="mistralai/Mixtral-8x7B" />
                          </div>
                          <div className="space-y-2">
                            <Label htmlFor="c-p-header">Auth Header</Label>
                            <Input id="c-p-header" value={customProviderForm.authHeader} onChange={(e) => setCustomProviderForm({...customProviderForm, authHeader: e.target.value})} />
                          </div>
                        </div>
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="c-p-description">Description (optional)</Label>
                        <Input id="c-p-description" value={customProviderForm.description} onChange={(e) => setCustomProviderForm({...customProviderForm, description: e.target.value})} />
                        <Label htmlFor="c-p-prefix">Authentication prefix</Label>
                        <Input id="c-p-prefix" value={customProviderForm.authPrefix} onChange={(e) => setCustomProviderForm({...customProviderForm, authPrefix: e.target.value})} />
                        <p className="text-xs text-muted-foreground">Use the provider&apos;s documented prefix, or leave empty for a raw key header.</p>
                      </div>
                      <DialogFooter>
                        <Button variant="outline" onClick={() => setIsCustomDialogOpen(false)}>Cancel</Button>
                        <Button onClick={handleCreateCustomProvider} disabled={!canManageRuntime || isAddingCustom}>
                          {isAddingCustom ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />} Create Provider
                        </Button>
                      </DialogFooter>
                    </DialogContent>
                  </Dialog>}
                </div>

                <div className="space-y-3" aria-label="Provider directory">
                  <Label htmlFor="provider-search">Search providers</Label>
                  <Input id="provider-search" type="search" value={providerSearch}
                    onChange={(event) => setProviderSearch(event.target.value)}
                    placeholder="Search provider name, type or authentication" />
                  <div className="grid max-h-80 gap-2 overflow-y-auto pr-1 sm:grid-cols-2">
                    {directoryProviders.map((provider) => (
                      <button key={provider.id} type="button"
                        aria-pressed={selectedProvider === provider.id}
                        disabled={isSaving || isClearingKey || isUpdatingChatAccess}
                        onClick={() => setSelectedProvider(provider.id)}
                        className={cn("rounded-xl border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
                          selectedProvider === provider.id ? "border-primary bg-primary/5" : "border-border hover:bg-muted/50")}>
                        <span className="block break-words text-sm font-semibold">{getRuntimeDisplayName(provider.id, provider.display_name)}</span>
                        <span className="mt-1 block break-words text-xs text-muted-foreground">{describeProviderAuthentication(provider)}</span>
                        <span className="mt-2 block text-xs font-medium">{providerConnectionSummary(provider)}</span>
                      </button>
                    ))}
                  </div>
                  {directoryProviders.length === 0 && <p role="status" className="text-sm text-muted-foreground">No providers match your search.</p>}
                </div>

                {!selectableCloudProviders.length ? (
                  <Alert className="border-border/60 bg-muted/20 text-muted-foreground">
                    <Info className="h-4 w-4" />
                    <AlertDescription>
                      No cloud providers are registered. Add a provider or configure a local runtime.
                    </AlertDescription>
                  </Alert>
                ) : null}
                
                <Select
                  value={selectedProvider}
                  disabled={isSaving || isClearingKey || isUpdatingChatAccess}
                  onValueChange={(providerId) => {
                    const provider = normalizedSettings?.providers.find((item) => item.id === providerId);

                    if (!canSelectProvider(provider)) {
                      toast({
                        title: 'Provider unavailable',
                        description: 'This provider is currently unavailable.',
                        variant: 'destructive',
                      });
                      return;
                    }

                    setSelectedProvider(providerId);
                  }}
                >
                  <SelectTrigger id="ai-provider" className="h-12 border-border/60 bg-background text-base font-medium transition-all hover:border-primary/40 focus:ring-primary/20">
                    <SelectValue placeholder="Identify your AI runtime..." />
                  </SelectTrigger>
                  <SelectContent className="max-h-[min(80vh,500px)]">
                    <SelectGroup>
                      <SelectLabel className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-muted-foreground"><Server className="h-3 w-3" /> Built-in Runtime</SelectLabel>
                      {normalizedSettings?.builtInProviders.map((p) => (
                        <SelectItem
                          key={p.id}
                          value={p.id}
                          disabled={!canSelectProvider(p)}
                          className="cursor-pointer py-3 text-foreground hover:bg-primary/5 data-[disabled]:cursor-not-allowed data-[disabled]:opacity-45"
                        >
                          <div className="flex items-center gap-3">
                            <span className="font-semibold">{getRuntimeDisplayName(p.id, p.display_name)}</span>
                            <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-primary/70">Core</Badge>
                            {p.selectable === false && !p.requires_api_key ? (
                              <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-muted-foreground/70">
                                Locked
                              </Badge>
                            ) : p.requires_api_key && !p.api_key_configured ? (
                              <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-amber-600/70">
                                Needs Key
                              </Badge>
                            ) : null}
                          </div>
                        </SelectItem>
                      ))}
                    </SelectGroup>
                    <SelectSeparator className="my-2" />
                    <SelectGroup>
                      <SelectLabel className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-muted-foreground"><HardDrive className="h-3 w-3" /> Local Providers</SelectLabel>
                      {normalizedSettings?.localProviders.map((p) => (
                        <SelectItem
                          key={p.id}
                          value={p.id}
                          disabled={!canSelectProvider(p)}
                          className="cursor-pointer py-3 text-foreground hover:bg-primary/5 data-[disabled]:cursor-not-allowed data-[disabled]:opacity-45"
                        >
                          <div className="flex items-center gap-3">
                            <span className="font-semibold">{getRuntimeDisplayName(p.id, p.display_name)}</span>
                            <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-emerald-600/70">Local</Badge>
                            {p.selectable === false && !p.requires_api_key ? (
                              <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-muted-foreground/70">
                                Locked
                              </Badge>
                            ) : p.requires_api_key && !p.api_key_configured ? (
                              <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-amber-600/70">
                                Needs Key
                              </Badge>
                            ) : null}
                          </div>
                        </SelectItem>
                      ))}
                    </SelectGroup>
                    <SelectSeparator className="my-2" />
                    <SelectGroup>
                      <SelectLabel className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-muted-foreground"><HardDrive className="h-3 w-3" /> Cloud Providers</SelectLabel>
                      {normalizedSettings?.thirdPartyProviders.length ? (
                        normalizedSettings.thirdPartyProviders.map((p) => (
                          <SelectItem
                            key={p.id}
                            value={p.id}
                            disabled={!canSelectProvider(p)}
                            className="cursor-pointer py-3 text-foreground hover:bg-primary/5 data-[disabled]:cursor-not-allowed data-[disabled]:opacity-45"
                          >
                            <div className="flex items-center gap-3">
                              <span className="font-semibold">{getRuntimeDisplayName(p.id, p.display_name)}</span>
                              <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-emerald-600/70">Third-Party</Badge>
                              {p.selectable === false && !p.requires_api_key ? (
                                <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-muted-foreground/70">
                                  Locked
                                </Badge>
                              ) : p.requires_api_key && !p.api_key_configured ? (
                                <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-amber-600/70">
                                  Needs Key
                                </Badge>
                              ) : null}
                            </div>
                          </SelectItem>
                        ))
                      ) : (
                        <div className="rounded-xl border border-dashed border-border/50 bg-muted/5 px-3 py-2 text-xs text-muted-foreground">
                          No cloud providers are registered. Add a provider or configure a local runtime.
                        </div>
                      )}
                    </SelectGroup>
                    {normalizedSettings?.customProviders.length ? (
                      <>
                        <SelectSeparator className="my-2" />
                        <SelectGroup>
                          <SelectLabel className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-muted-foreground"><Settings2 className="h-3 w-3" /> Custom Integrations</SelectLabel>
                          {normalizedSettings?.customProviders.map((p) => (
                            <SelectItem
                              key={p.id}
                              value={p.id}
                              disabled={!canSelectProvider(p)}
                              className="cursor-pointer py-3 text-foreground hover:bg-primary/5 data-[disabled]:cursor-not-allowed data-[disabled]:opacity-45"
                            >
                              <div className="flex items-center gap-3">
                                <span className="font-semibold">{getRuntimeDisplayName(p.id, p.display_name)}</span>
                                <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-purple-600/70">API</Badge>
                                {p.selectable === false && !p.requires_api_key ? (
                                  <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-muted-foreground/70">
                                    Locked
                                  </Badge>
                                ) : p.requires_api_key && !p.api_key_configured ? (
                                  <Badge variant="outline" className="h-5 text-[9px] font-bold uppercase tracking-widest text-amber-600/70">
                                    Needs Key
                                  </Badge>
                                ) : null}
                              </div>
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      </>
                    ) : null}
                  </SelectContent>
                </Select>
              </div>

              {(selectedProvider === 'nous' || selectedProvider === 'hermes_proxy') && (
                <div
                  role="region"
                  aria-label="Hermes connection mode"
                  className="rounded-xl border border-primary/25 bg-primary/5 p-4 space-y-3"
                >
                  <div className="flex flex-col gap-1">
                    <p className="text-sm font-semibold">Hermes connection mode</p>
                    <p className="text-xs text-muted-foreground">
                      Choose whether to call Nous Portal directly with an API key or route through your locally installed Hermes CLI (already signed into Nous Portal).
                    </p>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <Button
                      type="button"
                      variant={selectedProvider === 'nous' ? 'default' : 'outline'}
                      className="h-auto flex-col items-start gap-1 py-3 px-4 text-left"
                      onClick={() => setSelectedProvider('nous')}
                    >
                      <span className="font-semibold text-sm">Nous Portal (API Key)</span>
                      <span className="text-[11px] font-normal opacity-80 whitespace-normal">
                        Direct cloud API using your personal or workspace NOUS_API_KEY.
                      </span>
                    </Button>
                    <Button
                      type="button"
                      variant={selectedProvider === 'hermes_proxy' ? 'default' : 'outline'}
                      className="h-auto flex-col items-start gap-1 py-3 px-4 text-left"
                      onClick={() => setSelectedProvider('hermes_proxy')}
                    >
                      <span className="font-semibold text-sm">Local Hermes Proxy</span>
                      <span className="text-[11px] font-normal opacity-80 whitespace-normal">
                        Use locally installed Hermes (hermes proxy start) signed into Nous Portal.
                      </span>
                    </Button>
                  </div>
                </div>
              )}

              {canManageRuntime && selectedProvider === 'hermes_proxy' && (
                <div
                  role="region"
                  aria-label="Hermes proxy connection"
                  className="rounded-xl border border-border/60 bg-muted/10 p-4 space-y-3"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <p className="text-sm font-semibold">Connection check</p>
                      <p className="text-xs text-muted-foreground">
                        The proxy address is a deployment setting: it is the destination your proxy token is
                        sent to, so this page can never retype it. Everything else here is configured in place.
                      </p>
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={isCheckingConnection}
                      onClick={() => void handleCheckConnection()}
                    >
                      {isCheckingConnection ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <RefreshCw className="h-3.5 w-3.5" />
                      )}
                      <span className="ml-2">Check connection</span>
                    </Button>
                  </div>

                  {diagnosticsError && (
                    <Alert variant="destructive">
                      <AlertDescription>{diagnosticsError}</AlertDescription>
                    </Alert>
                  )}

                  {connectionDiagnostics && (
                    <>
                      <div className="space-y-2">
                        {connectionPresentation.rows.map((row) => (
                          <ConnectionStatusRow
                            key={row.key}
                            label={row.label}
                            ok={row.ok}
                            value={row.value}
                          />
                        ))}
                      </div>

                      {connectionPresentation.requiresOperatorSetup && (
                        <div className="space-y-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3">
                          <p className="text-xs font-semibold">Operator step required</p>
                          <pre className="overflow-x-auto whitespace-pre-wrap rounded bg-background/70 p-2 text-[11px] leading-relaxed">
                            {connectionPresentation.setupHint}
                          </pre>
                          <button
                            type="button"
                            className="text-xs font-medium text-primary hover:underline"
                            onClick={() =>
                              void copySetupSnippet(
                                connectionPresentation.setupHint,
                              )
                            }
                          >
                            Copy setup snippet
                          </button>
                        </div>
                      )}

                      {connectionDiagnostics.next_actions.length > 0 && (
                        <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
                          {connectionDiagnostics.next_actions.map((action) => (
                            <li key={action.code}>{action.message}</li>
                          ))}
                        </ul>
                      )}
                    </>
                  )}
                </div>
              )}

              {canManageRuntime && selectedProviderDetails &&
                selectedProviderDetails.provider_type !== 'builtin' &&
                selectedProviderDetails.id !== 'fallback' && (
                <div className="rounded-xl border border-border/60 bg-muted/10 p-4 space-y-4" aria-label="Administrative chat availability">
                  <p className="font-semibold text-sm">Chat availability</p>
                  <p className="text-xs text-muted-foreground">
                    Configure and enable the connection first. These controls publish approved options
                    to the conversation picker only after backend health and model verification.
                  </p>
                  <label htmlFor="admin-provider-enabled" className="flex items-center gap-3 text-sm">
                    <Checkbox
                      id="admin-provider-enabled"
                      checked={selectedProviderDetails.enabled === true}
                      disabled={isUpdatingChatAccess}
                      onCheckedChange={(checked) => void handleAdminChatAccessChange({ provider_enabled: checked === true })}
                    />
                    Enable provider runtime
                  </label>
                  <label htmlFor="admin-provider-chat-enabled" className="flex items-center gap-3 text-sm">
                    <Checkbox
                      id="admin-provider-chat-enabled"
                      checked={selectedProviderDetails.chat_enabled !== false}
                      disabled={isUpdatingChatAccess}
                      onCheckedChange={(checked) => void handleAdminChatAccessChange({ chat_enabled: checked === true })}
                    />
                    Offer verified provider models in chat
                  </label>
                  {availableModels.length > 0 && (
                    <div className="space-y-3 border-t border-border/40 pt-3">
                      <p className="text-xs font-semibold">Individual models</p>
                      {availableModels.map((model) => (
                        <label key={model.id} className="flex items-center gap-3 text-sm">
                          <Checkbox
                            aria-label={`Offer ${model.name} in chat`}
                            checked={selectedProviderDetails.chat_model_visibility?.[model.id] !== false}
                            disabled={isUpdatingChatAccess || selectedProviderDetails.enabled !== true}
                            onCheckedChange={(checked) => void handleAdminChatAccessChange({
                              model_id: model.id,
                              model_enabled: checked === true,
                            })}
                          />
                          <span className="min-w-0 truncate">{model.name}</span>
                          <span className="text-xs text-muted-foreground">
                            {verifiedModels.some((item) => item.id === model.id) ? 'Live verified' : 'Verification required'}
                          </span>
                        </label>
                      ))}
                    </div>
                  )}
                  <p className="text-xs text-muted-foreground">
                    A saved API key is not verification. Disabled or unverified models remain unavailable to chat.
                  </p>
                </div>
              )}

              {/* Chat Response Mode Selection */}
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <Label htmlFor="chat-response-mode" className="text-sm font-semibold uppercase tracking-wider text-muted-foreground/80">Chat Response Mode</Label>
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button variant="ghost" size="icon" className="rounded-full h-6 w-6">
                          <InfoIcon className="h-3.5 w-3.5" />
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent className="max-w-xs">
                        Save the workspace response-mode preference. Actual delivery depends on the runtime and chat client.
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                </div>
                <Select
                  value={chatResponseMode}
                  onValueChange={(value) => setChatResponseMode(normalizeChatResponseMode(value))}
                >
                  <SelectTrigger id="chat-response-mode" className="h-11 border-border/60 bg-muted/10 text-base font-medium transition-all hover:border-primary/40 focus:ring-primary/20">
                    <SelectValue placeholder="Select response mode..." />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="streaming_first">
                      <div className="flex items-center gap-2">
                        <Sparkles className="h-4 w-4 text-primary" />
                        <div>
                          <div className="font-semibold">Streaming First</div>
                          <div className="text-xs text-muted-foreground">Real-time token delivery</div>
                        </div>
                      </div>
                    </SelectItem>
                    <SelectItem value="auto">
                      <div className="flex items-center gap-2">
                        <RefreshCw className="h-4 w-4 text-primary" />
                        <div>
                          <div className="font-semibold">Auto</div>
                          <div className="text-xs text-muted-foreground">Based on provider capabilities</div>
                        </div>
                      </div>
                    </SelectItem>
                    <SelectItem value="non_streaming">
                      <div className="flex items-center gap-2">
                        <Square className="h-4 w-4 text-primary" />
                        <div>
                          <div className="font-semibold">Non-Streaming</div>
                          <div className="text-xs text-muted-foreground">Wait for complete response</div>
                        </div>
                      </div>
                    </SelectItem>
                  </SelectContent>
                </Select>
                {canManageRuntime && (
                  <Button size="sm" variant="outline"
                    disabled={isSaving || !workspaceReceipt || chatResponseMode === normalizeChatResponseMode(settings?.chat_response_mode)}
                    onClick={() => void handleWorkspacePreference(false)}>
                    Save response mode
                  </Button>
                )}
              </div>

              <Separator className="bg-border/30" />

              {/* Dynamic Contextual Configuration */}
              {selectedProviderDetails && (
                <div className="animate-in fade-in slide-in-from-top-4 duration-500 space-y-8">
                  <section aria-label="Connection authentication" className="space-y-3 rounded-xl border border-border/60 p-4">
                    <h3 className="text-base font-semibold">{selectedProviderLabel} connection</h3>
                    <p className="text-sm">{describeProviderAuthentication(selectedProviderDetails)}</p>
                    <p className="text-xs text-muted-foreground">Shared connection (not your personal key). A configured credential does not establish verified model access.</p>
                    {selectedProviderDetails.authentication_type === 'oauth' && (
                      <p role="status" className="text-sm text-muted-foreground">Karen does not offer an online authorization flow for this connection in this panel. Review the provider&apos;s official setup instructions.</p>
                    )}
                    {selectedProviderDetails.docs_url && (
                      <a href={selectedProviderDetails.docs_url} target="_blank" rel="noopener noreferrer"
                        className="inline-flex items-center gap-2 text-sm font-medium text-primary underline underline-offset-4">
                        Provider setup and API documentation <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                    )}
                    {!usesRuntimeOptions && !selectedProviderDetails.supports_base_url_override && configuredEndpoint && (
                      <div className="space-y-1">
                        <Label htmlFor="fixed-provider-endpoint">Configured API endpoint (read-only)</Label>
                        <Input id="fixed-provider-endpoint" readOnly value={configuredEndpoint} className="font-mono text-xs" />
                      </div>
                    )}
                  </section>
                  <div className="grid gap-8">
                    {/* Endpoint & Discovery Row */}
                      <div className="grid items-start gap-6 md:grid-cols-[65fr_35fr]">
                        {usesRuntimeOptions ? (
                          <div className="space-y-3 md:col-span-2 md:self-start">
                            <Label htmlFor="runtime-source" className="flex items-center gap-2 font-semibold">
                              <Server className="h-4 w-4 text-primary" /> Runtime Source
                            </Label>
                            <Select
                              value={runtimeSource}
                              onValueChange={(value: 'host' | 'container') => {
                                setRuntimeSource(value);
                                setAvailableModels([]);
                                setSelectedModel('');
                                const nextOption = selectedProviderDetails.runtime_options?.find((option) => option.source === value);
                                if (nextOption) {
                                  const nextBaseUrl = normalizeDisplayBaseUrl(nextOption.base_url);
                                  setBaseUrl(nextBaseUrl);
                                  void loadProviderModels(
                                    selectedProviderDetails.id,
                                    nextBaseUrl,
                                  );
                                }
                              }}
                            >
                              <SelectTrigger id="runtime-source" className="h-11 bg-muted/20">
                                <SelectValue placeholder="Choose runtime source" />
                              </SelectTrigger>
                              <SelectContent>
                                {(selectedProviderDetails.runtime_options ?? []).map((option) => (
                                  <SelectItem key={option.source} value={option.source} disabled={!option.available}>
                                    {option.label}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>

                            <div className="grid gap-3 lg:grid-cols-2">
                              {(selectedProviderDetails.runtime_options ?? []).map((option) => (
                                <div
                                  key={option.source}
                                  className={cn(
                                    "rounded-2xl border p-4 transition-all",
                                    option.source === runtimeSource ? "border-primary/40 bg-primary/5" : "border-border/40 bg-muted/10",
                                  )}
                                >
                                  <div className="flex items-center justify-between gap-3">
                                    <div className="space-y-1">
                                      <p className="text-sm font-semibold">{option.label}</p>
                                      <p className="text-[10px] uppercase tracking-widest text-muted-foreground">{option.status}</p>
                                    </div>
                                    <Badge variant="outline" className={cn("text-[10px] uppercase", option.available ? "text-emerald-600" : "text-amber-600")}>
                                      {option.available ? "Detected" : "Setup required"}
                                    </Badge>
                                  </div>
                                  <p className="mt-3 text-xs leading-relaxed text-muted-foreground">{option.message}</p>
                                  <div className="mt-3 rounded-lg border border-border/40 bg-background/60 px-3 py-2 font-mono text-[11px] text-muted-foreground">
                                    {option.base_url}
                                  </div>
                                  {option.setup_command && (
                                    <Button
                                      variant="outline"
                                      size="sm"
                                      className="mt-3 h-8 text-[10px] uppercase tracking-widest"
                                      onClick={async () => {
                                        try {
                                          await navigator.clipboard.writeText(option.setup_command || '');
                                          toast({ title: 'Setup command copied' });
                                        } catch {
                                          toast({ title: 'Unable to copy setup command', description: 'Clipboard access was denied. Review the runtime setup instructions.', variant: 'destructive' });
                                        }
                                      }}
                                    >
                                      Copy Setup Command
                                    </Button>
                                  )}
                                </div>
                              ))}
                            </div>

                            <div className="space-y-3">
                              <Label htmlFor="base-url" className="flex items-center gap-2 font-semibold">
                                <Server className="h-4 w-4 text-primary" /> Derived API Endpoint
                              </Label>
                              <Input id="base-url" value={baseUrl} readOnly className="h-11 bg-muted/20 font-mono" />
                            </div>
                          </div>
                        ) : selectedProviderDetails.supports_base_url_override && (
                          <div className="space-y-3 md:self-start">
                            <Label htmlFor="base-url" className="flex items-center gap-2 font-semibold">
                              <Server className="h-4 w-4 text-primary" /> API Endpoint
                            </Label>
                            <Input id="base-url" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder={selectedProviderDetails.default_base_url || "https://..."} className="h-11 bg-muted/20" />
                          </div>
                        )}
                        
                        <div className="space-y-3 md:self-start">
                          <div className="flex items-center justify-between">
                            <Label htmlFor="model-picker" className="font-semibold">{canEnterModelManually ? "Model Identification" : "Available Models"}</Label>
                            {selectedProviderDetails.supports_model_discovery && (
                              <Button
                                variant="outline"
                                size="icon"
                                onClick={() => loadProviderModels(selectedProvider, baseUrl)}
                                disabled={isLoadingModels || selectedProviderDetails.enabled !== true}
                                className="h-7 w-7"
                                title="Refresh model discovery"
                                 aria-label="Refresh model discovery"
                              >
                                {isLoadingModels ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                              </Button>
                            )}
                          </div>
                          {availableModels.length > 0 ? (
                            <Select value={selectedModel} onValueChange={setSelectedModel}>
                              <SelectTrigger id="model-picker" className="h-11 bg-muted/20">
                                <SelectValue placeholder={isLoadingModels ? "Checking live models..." : "Choose a verified model"} />
                              </SelectTrigger>
                              <SelectContent>
                                {availableModels.map((model) => {
                                  const ready = verifiedModels.some((item) => item.id === model.id);
                                  return (
                                    <SelectItem key={model.id} value={model.id} disabled={!ready}>
                                      {model.name}{ready ? '' : ' (not verified for chat)'}
                                    </SelectItem>
                                  );
                                })}
                              </SelectContent>
                            </Select>
                          ) : canEnterModelManually ? (
                            <Input id="model-picker" value={selectedModel} onChange={(e) => setSelectedModel(e.target.value)} placeholder="Enter your custom provider's model ID" className="h-11 bg-muted/20 font-mono" />
                          ) : (
                            <div role="status" className="rounded-lg border border-border/40 bg-muted/20 p-3 text-sm text-muted-foreground">
                              {isLoadingModels ? 'Discovering provider models…'
                                : modelDiscoveryError ? 'Model discovery failed. Refresh to retry; saved model availability has not been verified.'
                                  : 'No models were reported by this provider.'}
                            </div>
                          )}
                          {modelDiscoveryNotice && (
                            <p role="status" className="text-xs text-amber-600">{modelDiscoveryNotice}</p>
                          )}
                          {modelDiscoveryError && (
                            <p role="alert" className="text-xs text-destructive">{modelDiscoveryError}</p>
                          )}
                        </div>
                      </div>

                      {/* API Key Section */}
                      {selectedProviderDetails.requires_api_key && (
                        <div className="rounded-2xl border border-border/50 bg-muted/5 p-6 space-y-4 md:col-span-2 mt-2 border-t pt-6">
                          <div className="space-y-1">
                            <Label htmlFor="api-key" className="flex items-center gap-2 font-semibold">
                              <KeyRound className="h-4 w-4 text-primary" /> Credentials
                            </Label>
                            <p className="text-[10px] text-muted-foreground uppercase tracking-wider font-bold">Encrypted Backend Storage</p>
                            {selectedProviderDetails.id === 'hermes_proxy' && (
                              <p className="text-xs text-muted-foreground">
                                Use the Hermes proxy token, not a Nous or other upstream API key. Inference is remote.
                              </p>
                            )}
                          </div>

                          {canManageRuntime && selectedProviderDetails.api_key_configured && (
                            <div className="flex justify-end">
                              <Button variant="outline" size="sm" onClick={handleClearApiKey} disabled={!canManageRuntime || isClearingKey} className="h-7 text-[10px] font-bold border-destructive/40 bg-destructive/5 text-destructive hover:bg-destructive/10">
                                Clear Secret
                              </Button>
                            </div>
                          )}

                          <div className="relative">
                            <Input
                              id="api-key"
                              type={isEditingApiKey ? "password" : "text"}
                              autoComplete="new-password"
                              spellCheck={false}
                              value={!canManageRuntime
                                ? (selectedProviderDetails.api_key_configured ? 'Configured by administrator' : '')
                                : (isEditingApiKey ? apiKey : (selectedProviderDetails.api_key_masked || ''))}
                              disabled={!canManageRuntime}
                              readOnly={!canManageRuntime || (!isEditingApiKey && selectedProviderDetails.api_key_configured)}
                              onFocus={() => {
                                if (!canManageRuntime) return;
                                setIsEditingApiKey(true);
                                setApiKey('');
                              }}
                              onChange={(e) => setApiKey(e.target.value)}
                              placeholder={canManageRuntime
                                ? `Enter ${selectedProviderLabel || selectedProviderDetails.display_name} API Secret...`
                                : 'Administrator-managed credential'}
                              className="h-12 border-border/60 bg-background/50 pr-10 font-mono text-sm leading-relaxed tracking-widest transition-all focus:border-primary/40 focus:ring-primary/10"
                            />
                            <div className="absolute inset-y-0 right-0 flex items-center pr-3 pointer-events-none">
                              {apiKeyValidationState === 'validating' && <Loader2 className="h-4 w-4 animate-spin text-primary" />}
                              {apiKeyValidationState === 'valid' && <CheckCircle2 className="h-4 w-4 text-emerald-500 shadow-sm" />}
                              {apiKeyValidationState === 'invalid' && <XCircle className="h-4 w-4 text-destructive" />}
                            </div>
                          </div>

                          {canManageRuntime && isEditingApiKey && (
                            <Button type="button" variant="outline" size="sm" onClick={() => {
                              setApiKey('');
                              setIsEditingApiKey(false);
                            }}>Cancel credential edit</Button>
                          )}
                          <p className="break-words text-xs text-muted-foreground">
                            Auth header: {selectedProviderDetails.api_key_header || 'Authorization'} · Prefix: {selectedProviderDetails.api_key_prefix === '' ? 'None (raw key)' : selectedProviderDetails.api_key_prefix || 'Bearer'}
                          </p>
                          {apiKeyValidationMessage && (
                            <div className={cn("flex items-center gap-2 text-xs font-medium px-2 py-1.5 rounded-lg border",
                              apiKeyValidationState === 'valid' ? "bg-emerald-50/10 border-emerald-500/20 text-emerald-600" : apiKeyValidationState === 'invalid' ? "bg-destructive/5 border-destructive/20 text-destructive" : "bg-muted/20 border-border text-muted-foreground")}>
                              <Info className="h-3 w-3 shrink-0" /> {apiKeyValidationMessage}
                            </div>
                          )}
                        </div>
                      )}
                      {normalizedSettings?.systemFallbackProvider && (
                        <div className="rounded-2xl border border-dashed border-border/50 bg-muted/5 p-4 text-xs text-muted-foreground md:col-span-2">
                          Automatic fallback runtime: <span className="font-semibold text-foreground">{normalizedSettings.systemFallbackProvider.runtime_display_name}</span>
                        </div>
                      )}

                      {selectedProviderDetails.selectable === false && (
                        <Alert className="border-amber-500/30 bg-amber-500/10 md:col-span-2">
                          <InfoIcon className="h-4 w-4 !text-amber-600" aria-hidden="true" />
                          <AlertDescription className="text-xs">
                            This provider is visible for status but is not currently selectable. Backend provider registry controls availability.
                          </AlertDescription>
                        </Alert>
                      )}
                    </div>

                  <div className="flex flex-wrap justify-end gap-3 pt-4">
                    {canUsePersonalModelSwitch && (
                      <Button
                        type="button"
                        variant={canManageRuntime ? 'secondary' : 'default'}
                        onClick={() => void handleSaveUserModelSelection(false)}
                        disabled={
                          isSavingUserModel ||
                          !selectedProvider ||
                          !selectedModel.trim() ||
                          selectedProviderDetails.enabled === false ||
                          selectedProviderDetails.chat_enabled === false
                        }
                        className="h-11 w-full sm:w-auto px-6 font-semibold"
                      >
                        {isSavingUserModel ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <CheckCircle2 className="mr-2 h-4 w-4" />}
                        Use as my active model
                      </Button>
                    )}
                    {canManageRuntime && (
                      <>
                        <Button
                          variant="outline"
                          onClick={() => void handleSave(false)}
                          disabled={isSaving || !canSaveProviderConnection}
                          className="h-11 w-full sm:w-auto"
                        >
                          {isSaving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
                          Save provider connection
                        </Button>
                        <Button
                          onClick={() => void handleSave(true)}
                          disabled={isSaving || !canSetWorkspaceDefault || !workspaceReceipt}
                          className="h-11 w-full sm:w-auto px-6 font-semibold"
                        >
                          Set as workspace default
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Sidebar Context Card */}
        {!isMobile && selectedProviderDetails && (
          <div className="xl:col-span-4 space-y-6 animate-in fade-in slide-in-from-right-8 duration-700">
            <Card className="border-border/40 shadow-sm sticky top-6">
              <CardHeader className="bg-muted/10">
                <div className="flex items-center gap-2">
                  <div className="h-8 w-8 rounded-full bg-primary/10 flex items-center justify-center">
                    <ShieldCheck className="h-4 w-4 text-primary" />
                  </div>
                  <div>
                    <CardTitle className="text-sm font-bold uppercase tracking-widest">{selectedProviderLabel || selectedProviderDetails.display_name}</CardTitle>
                    <p className="text-[10px] text-muted-foreground uppercase font-bold tracking-tight">Registered provider details</p>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="pt-4 space-y-6">
                <div className="space-y-4">
                  <div className="rounded-xl border border-border/60 bg-muted/5 px-4 py-3">
                    <p className="text-xs leading-relaxed text-muted-foreground/90 font-medium italic">&quot;{selectedProviderDetails.description}&quot;</p>
                  </div>
                  
                  <div className="grid gap-2">
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span className="text-muted-foreground">Type</span>
                      <span className="uppercase tracking-widest text-primary/80">
                        {PROVIDER_TYPE_LABELS[selectedProviderDetails.provider_type?.toLowerCase() || ''] || selectedProviderDetails.provider_type}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span className="text-muted-foreground">Auth</span>
                      <span className="max-w-[180px] text-right text-muted-foreground">
                        {describeProviderAuthentication(selectedProviderDetails)}
                      </span>
                    </div>
                    {selectedProviderDetails.selected_model && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Saved provider model</span>
                        <span className="max-w-[120px] truncate font-mono text-primary/70">{selectedProviderDetails.selected_model}</span>
                      </div>
                    )}
                    {usesRuntimeOptions && selectedRuntimeOption && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Runtime Source</span>
                        <span className="uppercase tracking-widest text-primary/80">{selectedRuntimeOption.label}</span>
                      </div>
                    )}
                    {normalizedSettings?.systemFallbackProvider && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Automatic Fallback</span>
                        <span className="uppercase tracking-widest text-primary/80">{normalizedSettings.systemFallbackProvider.runtime_display_name}</span>
                      </div>
                    )}
                    {selectedProviderDetails.runtime_engine && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Runtime Engine</span>
                        <span className="uppercase tracking-widest text-primary/80">{selectedProviderDetails.runtime_engine}</span>
                      </div>
                    )}
                    {selectedProviderDetails.execution_family && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Execution</span>
                        <span className="tracking-widest text-primary/80">{formatExecutionFamilyLabel(selectedProviderDetails.execution_family)}</span>
                      </div>
                    )}
                    {selectedProviderDetails.adapter_class && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Adapter</span>
                        <span className="max-w-[120px] truncate font-mono text-primary/70">{selectedProviderDetails.adapter_class}</span>
                      </div>
                    )}
                    {connectionTarget && (
                      <div className="flex items-center justify-between text-xs font-semibold">
                        <span className="text-muted-foreground">Connection Target</span>
                        <span className="max-w-[120px] truncate font-mono text-[10px] text-primary/70">{connectionTarget}</span>
                      </div>
                    )}
                    {selectedProviderDetails.execution_notes && (
                      <div className="flex flex-col gap-1 mt-2 p-2 rounded bg-muted/40 border border-border/30">
                        <span className="text-[10px] font-bold uppercase text-muted-foreground">Execution Notes</span>
                        <span className="text-[10px] text-muted-foreground leading-tight">{selectedProviderDetails.execution_notes}</span>
                      </div>
                    )}
                    {selectedProviderDetails.degraded_reason && (
                      <div className="flex flex-col gap-1 mt-2 p-2 rounded bg-destructive/10 border border-destructive/20">
                        <span className="text-[10px] font-bold uppercase text-destructive">Degradation Reason</span>
                        <span className="text-[10px] text-destructive leading-tight italic">{selectedProviderDetails.degraded_reason}</span>
                      </div>
                    )}
                  </div>
                </div>

                <div className="space-y-3">
                  <h4 className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground/80">Capabilities</h4>
                  <div className="flex flex-wrap gap-2">
                    {selectedProviderDetails.supports_model_discovery && <Badge variant="outline" className="h-6 text-[9px] font-bold bg-primary/5 uppercase">Discovery</Badge>}
                    {selectedProviderDetails.supports_model_pull && <Badge variant="outline" className="h-6 text-[9px] font-bold bg-emerald-50/10 uppercase">Local Pull</Badge>}
                    {selectedProviderDetails.supports_manual_model_entry && <Badge variant="outline" className="h-6 text-[9px] font-bold bg-blue-50/10 uppercase">Manual Node</Badge>}
                  </div>
                </div>


              </CardContent>
            </Card>

            <Alert className="bg-primary/5 border-primary/20">
              <InfoIcon className="h-4 w-4 !text-primary" />
              <AlertDescription className="text-[10px] font-semibold leading-relaxed text-primary/80">
                Local and cloud connections remain subject to runtime policy. Cloud inference may send selected request data to the authorized external provider.
              </AlertDescription>
            </Alert>
          </div>
        )}
      </div>
    </div>
  );
}
