"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  apiClient,
  isCurrentApiPrincipalScope,
  type ApiPrincipalScope,
} from "@/lib/api";
import type { ComposerModelRequest } from "@/components/chat/KarenComposerRuntimeCatalog";

const MODEL_SELECTION_ENDPOINT = "/api/settings/model-selection";

type ModelSelectionReceipt = {
  status?: string;
  role?: string;
  revision?: number;
  runtime_authorized?: boolean;
  state?: string;
  model_selection?: { provider: string | null; model: string | null } | null;
};

type SavedPair = { provider: string | null; model: string | null };

function parsePair(value: unknown): SavedPair | null {
  if (!value || typeof value !== "object") return null;
  const pair = value as { provider?: unknown; model?: unknown };
  const provider = typeof pair.provider === "string" ? pair.provider.trim()
    : pair.provider === null ? null : undefined;
  const model = typeof pair.model === "string" ? pair.model.trim()
    : pair.model === null ? null : undefined;
  if (provider === undefined || model === undefined) return null;
  if ((provider === null) !== (model === null)) return null;
  if (provider !== null && (!provider || !model)) return null;
  return { provider, model };
}

function readReceipt(value: unknown): {
  revision: number;
  pair: SavedPair | null;
  savedModel: ComposerModelRequest;
} {
  if (!value || typeof value !== "object") {
    throw new Error("Model preference response is invalid.");
  }
  const receipt = value as ModelSelectionReceipt;
  if (receipt.role !== "conversation" || receipt.runtime_authorized === true) {
    throw new Error("Model preference response is not an account preference.");
  }
  const revision = receipt.revision;
  if (typeof revision !== "number" || !Number.isSafeInteger(revision) ||
      revision < 0 || revision >= Number.MAX_SAFE_INTEGER) {
    throw new Error("Model preference revision is invalid.");
  }
  const pair = parsePair(receipt.model_selection);
  const savedModel = pair && pair.provider !== null && pair.model !== null
    ? { provider: pair.provider, model: pair.model }
    : null;
  return { revision, pair, savedModel };
}

async function loadSavedModelRequest(
  scope: ApiPrincipalScope,
): Promise<ComposerModelRequest> {
  const receipt = await apiClient.get<unknown>(MODEL_SELECTION_ENDPOINT, scope);
  if (!isCurrentApiPrincipalScope(scope)) {
    throw new Error("Authenticated request scope changed.");
  }
  return readReceipt(receipt).savedModel;
}

async function saveModelRequest(
  scope: ApiPrincipalScope,
  request: ComposerModelRequest,
): Promise<ComposerModelRequest> {
  const current = await apiClient.get<unknown>(MODEL_SELECTION_ENDPOINT, scope);
  if (!isCurrentApiPrincipalScope(scope)) {
    throw new Error("Authenticated request scope changed.");
  }
  const expected = readReceipt(current).revision;
  const pair: SavedPair = {
    provider: request?.provider ?? null,
    model: request?.model ?? null,
  };
  const saved = await apiClient.put<unknown>(
    MODEL_SELECTION_ENDPOINT,
    { ...pair, expected_revision: expected },
    {},
    scope,
  );
  if (!isCurrentApiPrincipalScope(scope)) {
    throw new Error("Authenticated request scope changed.");
  }
  if (!saved || typeof saved !== "object") {
    throw new Error("Saved model preference response is invalid.");
  }
  const receipt = saved as ModelSelectionReceipt;
  if (receipt.status !== "success") {
    throw new Error("Karen did not confirm the model preference.");
  }
  const confirmed = readReceipt(receipt);
  if (receipt.revision !== expected + 1 || confirmed.pair === null ||
      confirmed.pair.provider !== pair.provider ||
      confirmed.pair.model !== pair.model) {
    throw new Error("Karen could not confirm the saved model preference.");
  }
  return request;
}

/**
 * Account-scoped model preference with a per-conversation override.
 *
 * The backend `/api/settings/model-selection` receipt is a user preference
 * only; runtime authorization and actual model selection remain with the
 * governed runtime. Personal credential choices are never persisted.
 */
export const USER_MODEL_SELECTION_CHANGED_EVENT = "karen:user-model-selection-changed";

export function publishSavedModelRequestChange(
  scope: ApiPrincipalScope,
  request: ComposerModelRequest,
): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent<{ scope: ApiPrincipalScope; request: ComposerModelRequest }>(
      USER_MODEL_SELECTION_CHANGED_EVENT,
      { detail: { scope, request } },
    ),
  );
}

export function usePersistentModelRequest({
  principal,
  conversationId,
}: {
  principal: ApiPrincipalScope | null;
  conversationId: string | null;
}) {
  const [savedPreference, setSavedPreference] = useState<ComposerModelRequest>(null);
  const [scopedRequest, setScopedRequest] = useState<{
    scopeKey: string;
    request: ComposerModelRequest;
  } | null>(null);
  const [preferenceError, setPreferenceError] = useState<string | null>(null);
  const saveQueue = useRef<Promise<void>>(Promise.resolve());
  const principalRef = useRef<ApiPrincipalScope | null>(principal);
  principalRef.current = principal;
  const scopedRequestRef = useRef(scopedRequest);
  scopedRequestRef.current = scopedRequest;
  const savedPreferenceRef = useRef(savedPreference);
  savedPreferenceRef.current = savedPreference;

  const principalKey = principal
    ? `${principal.tenant_id}\u0000${principal.user_id}\u0000${principal.revision}`
    : "";
  const scopeKey = `${principalKey}\u0000${conversationId ?? ""}`;

  useEffect(() => {
    const scope = principalRef.current;
    if (!scope || !principalKey || !isCurrentApiPrincipalScope(scope)) {
      setSavedPreference(null);
      return;
    }
    let cancelled = false;
    setSavedPreference(null);
    loadSavedModelRequest(scope)
      .then((request) => {
        if (!cancelled && isCurrentApiPrincipalScope(scope)) {
          setSavedPreference(request);
        }
      })
      .catch(() => {
        if (!cancelled && isCurrentApiPrincipalScope(scope)) {
          setSavedPreference(null);
        }
      });
    return () => { cancelled = true; };
  }, [principalKey]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onChanged = (event: Event) => {
      const detail = (
        event as CustomEvent<{ scope: ApiPrincipalScope; request: ComposerModelRequest }>
      ).detail;
      const current = principalRef.current;
      if (
        !detail ||
        !current ||
        !isCurrentApiPrincipalScope(current) ||
        detail.scope.tenant_id !== current.tenant_id ||
        detail.scope.user_id !== current.user_id ||
        detail.scope.revision !== current.revision
      ) {
        return;
      }
      setSavedPreference(detail.request);
      setScopedRequest(null);
      setPreferenceError(null);
    };
    window.addEventListener(USER_MODEL_SELECTION_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(USER_MODEL_SELECTION_CHANGED_EVENT, onChanged);
  }, [principalKey]);

  const selectModelRequest = useCallback((request: ComposerModelRequest) => {
    const scope = principalRef.current;
    if (!scope || !isCurrentApiPrincipalScope(scope)) return;
    setScopedRequest({ scopeKey, request });
    setPreferenceError(null);

    // Personal connections are per-message consent, never an account default.
    if (request?.credentialId) return;

    saveQueue.current = saveQueue.current.then(async () => {
      const currentScope = principalRef.current;
      if (!currentScope || !isCurrentApiPrincipalScope(currentScope)) return;
      try {
        await saveModelRequest(currentScope, request);
        if (isCurrentApiPrincipalScope(currentScope)) {
          setSavedPreference(request);
        }
      } catch {
        if (isCurrentApiPrincipalScope(currentScope)) {
          setPreferenceError(
            "Model preference was not saved. This choice applies to this chat only.",
          );
        }
      }
    });
  }, [scopeKey]);

  const invalidateModelRequest = useCallback(() => {
    const scopedNow = scopedRequestRef.current;
    if (!scopedNow || scopedNow.scopeKey !== scopeKey) {
      // A persisted account preference may simply be waiting for provider
      // health verification; keep the user's saved choice visible instead of
      // erasing it whenever the catalog has not verified it yet.
      return;
    }
    setScopedRequest({ ...scopedNow, request: null });
    const savedNow = savedPreferenceRef.current;
    if (
      savedNow &&
      savedNow.provider === scopedNow.request?.provider &&
      savedNow.model === scopedNow.request?.model
    ) {
      setSavedPreference(null);
    }
  }, [scopeKey]);

  const scoped = scopedRequest && scopedRequest.scopeKey === scopeKey
    ? scopedRequest.request
    : undefined;
  const request = scoped !== undefined ? scoped : savedPreference;

  return {
    request,
    preferenceError,
    selectModelRequest,
    invalidateModelRequest,
  };
}
