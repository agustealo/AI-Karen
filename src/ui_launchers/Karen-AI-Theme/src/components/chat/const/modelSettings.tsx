import { useCallback } from 'react';
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope } from '@/lib/api';
import { authService } from '@/lib/auth';
import { formatModelSwitchError } from '@/lib/model-switch-errors';
import type { NormalizedRuntimeInventory } from '@/lib/model-runtime-inventory';
import type {
  ModelDetails,
  ProviderDetails,
} from './types';

interface ToastOptions {
  title: string;
  description?: string;
  variant?: 'default' | 'destructive';
}

type ToastFn = (options: ToastOptions) => void;

type SetModelSettings = React.Dispatch<
  React.SetStateAction<NormalizedRuntimeInventory | null>
>;

type SetStringState = React.Dispatch<React.SetStateAction<string>>;

type SetBooleanState = React.Dispatch<React.SetStateAction<boolean>>;

const MODEL_SELECTION_ENDPOINT = '/api/settings/model-selection';

interface ModelSelectionReceipt {
  role: 'conversation';
  revision: number;
  runtime_authorized: false;
  status?: string;
  model_selection: { provider: string | null; model: string | null };
}

const cleanString = (value: unknown): string => {
  return typeof value === 'string' ? value.trim() : '';
};

const isSelectableProvider = (provider: ProviderDetails): boolean => {
  return (
    provider.selectable !== false &&
    provider.enabled !== false &&
    provider.user_selectable !== false &&
    provider.policy_allowed !== false &&
    provider.is_configured !== false &&
    !provider.policy_rejection_reason &&
    provider.models.length > 0
  );
};

const getProviderDisplayName = (provider: ProviderDetails | null | undefined): string => {
  return (
    cleanString(provider?.display_name) ||
    cleanString(provider?.id) ||
    'selected provider'
  );
};

const getModelDisplayName = (model: ModelDetails | null | undefined): string => {
  return cleanString(model?.name) || cleanString(model?.id);
};

const getAllowedProviders = (
  modelSettings: NormalizedRuntimeInventory | null,
): ProviderDetails[] => {
  return (modelSettings?.selectableProviders ?? [])
    .filter(isSelectableProvider)
    .filter((provider) => cleanString(provider.id));
};

const findProvider = (
  providers: ProviderDetails[],
  providerId: string,
): ProviderDetails | null => {
  return providers.find((provider) => provider.id === providerId) ?? null;
};

const findModel = (
  provider: ProviderDetails | null,
  modelId: string,
): ModelDetails | null => {
  if (!provider) {
    return null;
  }

  return provider.models.find((model) => model.id === modelId) ?? null;
};

export function useModelSettings() {
  const getSelectableProviders = useCallback(
    (modelSettings: NormalizedRuntimeInventory | null): ProviderDetails[] => {
      return getAllowedProviders(modelSettings);
    },
    [],
  );

  const applyModelSelection = useCallback(
    async (
      providerId: string,
      modelId: string,
      modelSettings: NormalizedRuntimeInventory | null,
      _setModelSettings: SetModelSettings,
      setSelectedProvider: SetStringState,
      setSelectedModel: SetStringState,
      setIsUpdatingModelSelection: SetBooleanState,
      toast: ToastFn,
    ) => {
      const requestedProviderId = cleanString(providerId);
      const requestedModelId = cleanString(modelId);

      if (!modelSettings) {
        toast({
          title: 'Model settings unavailable',
          description:
            'Karen could not apply the model selection because settings have not loaded yet.',
          variant: 'destructive',
        });
        return;
      }

      const selectableProviders = getAllowedProviders(modelSettings);
      const provider = findProvider(selectableProviders, requestedProviderId);

      if (!provider) {
        toast({
          title: 'Provider unavailable',
          description:
            requestedProviderId
              ? `Karen could not find a selectable provider named "${requestedProviderId}".`
              : 'Karen could not find the selected provider.',
          variant: 'destructive',
        });
        return;
      }

      if (!requestedModelId) {
        toast({
          title: 'Model required',
          description: `Select a model for ${getProviderDisplayName(provider)} before applying settings.`,
          variant: 'destructive',
        });
        return;
      }

      const selectedModel = findModel(provider, requestedModelId);
      if (!selectedModel) {
        toast({
          title: 'Model unavailable',
          description: 'This model is not in the current authorized provider inventory. Refresh available models and choose again.',
          variant: 'destructive',
        });
        return;
      }

      setIsUpdatingModelSelection(true);

      try {
        const actor = authService.getCurrentUser();
        const scope = actor && captureApiPrincipalScope(actor.tenant_id, actor.user_id);
        if (!scope) throw new Error('Sign in to save your model preference.');
        const current = await apiClient.get<ModelSelectionReceipt>(MODEL_SELECTION_ENDPOINT, scope);
        if (!isCurrentApiPrincipalScope(scope)) {
          throw new Error('Authenticated request scope changed.');
        }
        if (current.role !== 'conversation' || current.runtime_authorized !== false ||
            !Number.isSafeInteger(current.revision) || current.revision < 0 ||
            current.revision >= Number.MAX_SAFE_INTEGER) {
          throw new Error('Karen could not verify the current model preference revision.');
        }
        const saved = await apiClient.put<ModelSelectionReceipt>(
          MODEL_SELECTION_ENDPOINT,
          {
            provider: requestedProviderId,
            model: requestedModelId,
            expected_revision: current.revision,
          },
          {},
          scope,
        );
        if (!isCurrentApiPrincipalScope(scope)) {
          throw new Error('Authenticated request scope changed.');
        }
        if (saved.status !== 'success' || saved.role !== 'conversation' ||
            saved.runtime_authorized !== false || saved.revision !== current.revision + 1 ||
            saved.model_selection?.provider !== requestedProviderId ||
            saved.model_selection?.model !== requestedModelId) {
          throw new Error('Karen could not confirm the saved model preference. Refresh your settings.');
        }

        // This saves user preference only. The backend runtime still owns
        // provider eligibility, actual model selection and fallback reporting.
        setSelectedProvider(requestedProviderId);
        setSelectedModel(requestedModelId);

        toast({
          title: 'Model preference saved',
          description: `Preferred model: ${getModelDisplayName(selectedModel) || requestedModelId} via ${getProviderDisplayName(provider)}. Karen will confirm the actual model in response details.`,
        });
      } catch (error) {
        toast({
          title: 'Model switch failed',
          description: formatModelSwitchError(
            error,
            getProviderDisplayName(provider),
          ),
          variant: 'destructive',
        });
      } finally {
        setIsUpdatingModelSelection(false);
      }
    },
    [],
  );

  return {
    applyModelSelection,
    getSelectableProviders,
  };
}
