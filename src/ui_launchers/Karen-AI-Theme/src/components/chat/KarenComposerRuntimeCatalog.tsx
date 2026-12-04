"use client";

import { useEffect, useMemo, useState } from "react";
import { apiClient } from "@/lib/api";
import { isRuntimeProviderOperational } from "@/lib/model-runtime-inventory";
import type {
  RuntimeProviderCatalogProvider,
  RuntimeProviderCatalogResponse,
  RuntimeProviderCatalogModel,
} from "@/lib/model-runtime-inventory";

/**
 * Display readiness is derived from the backend's observed catalog. An
 * untested provider is never silently treated as an executable option.
 */
export function getRuntimeProviderStatusLabel(provider: RuntimeProviderCatalogProvider): string {
  if (provider.enabled === false) return "Disabled";
  if (provider.chat_enabled === false) return "Hidden from chat";
  if (provider.configured === false) return "Not configured";
  const status = provider.health?.status ?? "unknown";
  if (status === "unknown") return "Not checked";
  if (status === "degraded") return "Degraded";
  if (status === "unavailable") return "Unavailable";
  if (status === "unhealthy") return "Unhealthy";
  if (status !== "healthy" || provider.healthy !== true) return "Unverified";
  const available = (provider.models ?? []).filter((model) => model.available === true && model.chat_enabled !== false).length;
  return available > 0 ? `${available} ready model${available === 1 ? "" : "s"}` : "No verified models";
}

export type ComposerModelRequest = { provider: string; model: string } | null;

function isSelectableProvider(provider: RuntimeProviderCatalogProvider): boolean {
  return provider.enabled === true &&
    provider.chat_enabled !== false &&
    provider.allowed_for_current_user !== false &&
    provider.configured === true &&
    isRuntimeProviderOperational(provider);
}

function selectableModels(provider: RuntimeProviderCatalogProvider | undefined): RuntimeProviderCatalogModel[] {
  if (!provider || !isSelectableProvider(provider)) return [];
  return (provider.models ?? []).filter(
    (model) => typeof model.id === "string" && model.id.length > 0 && model.available === true && model.chat_enabled !== false,
  );
}

/** A personal request, never an execution grant or a global provider mutation. */
export function KarenComposerRuntimeCatalog({
  selection,
  onSelectionChange,
  onOpenProviders,
}: {
  selection: ComposerModelRequest;
  onSelectionChange: (selection: ComposerModelRequest) => void;
  onOpenProviders?: () => void;
}) {
  const [catalog, setCatalog] = useState<RuntimeProviderCatalogResponse | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [refreshGeneration, setRefreshGeneration] = useState(0);
  const [query, setQuery] = useState("");

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setLoadError(false);
    apiClient.getRuntimeProviderCatalog()
      .then((data) => {
        if (cancelled) return;
        if (!data || !Array.isArray(data.providers)) throw new Error("Invalid catalog");
        setCatalog(data);
      })
      .catch(() => {
        if (!cancelled) {
          setCatalog(null);
          setLoadError(true);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => { cancelled = true; };
  }, [refreshGeneration]);

  useEffect(() => {
    if (!catalog || catalog.catalog_version === "bootstrap" || !selection) return;
    const selected = catalog.providers.find((provider) => provider.id === selection.provider);
    if (!selectableModels(selected).some((model) => model.id === selection.model)) {
      // An inventory change must not leave an obsolete per-message request
      // silently attached to the next CopilotKit run.
      onSelectionChange(null);
    }
  }, [catalog, selection, onSelectionChange]);

  // Search is presentation only. Every row keeps its original provider/model
  // pair; provider labels or duplicate model IDs are not routing identities.
  const providers = useMemo(
    () => (catalog?.providers ?? []).filter((provider) =>
      typeof provider.id === "string" && provider.id.length > 0 &&
      selectableModels(provider).length > 0),
    [catalog],
  );
  const needle = query.trim().toLocaleLowerCase();
  const groups = providers.map((provider) => ({
    provider,
    models: selectableModels(provider).filter((model) =>
      !needle || [provider.id, provider.label, model.id, model.label]
        .some((value) => typeof value === "string" && value.toLocaleLowerCase().includes(needle))),
  })).filter((group) => group.models.length > 0);
  const validCatalog = Boolean(catalog && catalog.catalog_version !== "bootstrap");
  const canChoose = validCatalog && !isLoading;
  const refresh = () => {
    setIsLoading(true);
    setRefreshGeneration((generation) => generation + 1);
  };

  return (
    <section aria-label="Runtime provider discovery" className="min-w-0 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">Provider / Model</h2>
          <p className="text-xs text-muted-foreground">
            Request a model; Karen reports the actual executor after the response.
          </p>
        </div>
        <button type="button" onClick={refresh} disabled={isLoading}
          className="min-h-9 rounded-lg px-2.5 text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
          {isLoading ? "Checking…" : "Refresh models"}
        </button>
      </div>
      <button type="button" aria-label="Automatic routing (Karen default)" aria-pressed={selection === null} onClick={() => onSelectionChange(null)}
        className="flex min-h-11 w-full items-center justify-between gap-2 rounded-lg border border-border/60 px-3 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring aria-pressed:bg-muted">
        <span>Automatic routing (Karen default)</span>
        {selection === null && <span className="text-xs font-medium">Selected</span>}
      </button>
      <input type="search" aria-label="Search available models" placeholder="Search models…"
        value={query} onChange={(event) => setQuery(event.target.value)}
        className="h-10 w-full min-w-0 rounded-lg border border-input bg-background px-3 text-sm focus-visible:outline-2 focus-visible:outline-ring" />
      {isLoading ? (
        <p role="status" className="text-xs text-muted-foreground">Checking available models…</p>
      ) : loadError || !validCatalog ? (
        <p role="status" className="text-xs text-muted-foreground">
          Runtime provider catalog unavailable. No provider selection was changed.
        </p>
      ) : providers.length === 0 ? (
        <p role="status" className="text-xs text-muted-foreground">
          No selectable models are verified. Configure a provider or local runtime, then refresh models.
          Automatic routing remains the default; it does not guarantee an available executor.
        </p>
      ) : groups.length === 0 ? (
        <p role="status" className="text-xs text-muted-foreground">No models match your search.</p>
      ) : (
        <div aria-label="Choose a model" className="max-h-56 space-y-3 overflow-y-auto">
          {groups.map(({ provider, models }) => (
            <section key={provider.id} aria-label={provider.label || provider.id} className="space-y-1">
              <h3 className="px-2 text-xs font-medium text-muted-foreground">{provider.label || provider.id}</h3>
              {models.map((model) => {
                const selected = selection?.provider === provider.id && selection.model === model.id;
                return (
                  <button key={model.id} type="button" disabled={!canChoose}
                    aria-label={`${model.label || model.id} (${provider.label || provider.id})`}
                    aria-pressed={selected}
                    onClick={() => {
                      if (canChoose && selectableModels(provider).some((entry) => entry.id === model.id)) {
                        onSelectionChange({ provider: provider.id, model: model.id });
                      }
                    }}
                    className="flex min-h-11 w-full items-center justify-between gap-2 rounded-lg px-3 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring aria-pressed:bg-muted disabled:opacity-50">
                    <span className="min-w-0 break-all">{model.label || model.id}</span>
                    {selected && <span className="shrink-0 text-xs font-medium">Selected</span>}
                  </button>
                );
              })}
            </section>
          ))}
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        {selection
          ? `Requested: ${selection.provider} / ${selection.model}. Karen reports the actual model after execution.`
          : "Automatic lets Karen choose an available model. Your preference may change if a model is unavailable."}
      </p>
      {onOpenProviders && (
        <button type="button" onClick={onOpenProviders}
          className="min-h-11 w-full rounded-lg border-t border-border/60 px-3 text-left text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
          Configure providers
        </button>
      )}
    </section>
  );
}
