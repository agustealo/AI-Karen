"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { parsePersonalConnectionPage, type PersonalConnectionPage } from "@/lib/chat-model-connection";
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

export type ComposerModelRequest = { provider: string; model: string; credentialId?: string } | null;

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
  onSelectionInvalidated,
  onOpenProviders,
  disabled = false,
  personalConnectionsAllowed = true,
}: {
  selection: ComposerModelRequest;
  onSelectionChange: (selection: ComposerModelRequest) => void;
  /** Retire a stale local request without persisting a new preference. */
  onSelectionInvalidated?: () => void;
  onOpenProviders?: () => void;
  disabled?: boolean;
  /** UI compatibility only; backend policy remains authoritative. */
  personalConnectionsAllowed?: boolean;
}) {
  const [catalog, setCatalog] = useState<RuntimeProviderCatalogResponse | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [refreshGeneration, setRefreshGeneration] = useState(0);
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const { user, isAuthenticated } = useAuth();
  const tenantId = isAuthenticated ? user?.tenant_id : undefined;
  const userId = isAuthenticated ? user?.user_id : undefined;
  // A cursor and its page belong to the exact authentication revision that
  // obtained them, not merely to the displayed account or model.
  const principalRevision = tenantId && userId
    ? captureApiPrincipalScope(tenantId, userId)?.revision : undefined;
  const personalScope = !personalConnectionsAllowed || principalRevision === undefined ? null
    : JSON.stringify([tenantId, userId, principalRevision]);
  const [personalPageRequest, setPersonalPageRequest] = useState<{ scope: string; cursor: string } | null>(null);
  const personalCursor = personalPageRequest && personalPageRequest.scope === personalScope
    ? personalPageRequest.cursor : null;
  const [personalGeneration, setPersonalGeneration] = useState(0);
  const [personalState, setPersonalState] = useState<{
    scope: string; principal: ApiPrincipalScope; cursor: string | null; generation: number;
    page: PersonalConnectionPage | null; error: boolean;
  } | null>(null);
  const visiblePersonalState = personalState && personalState.scope === personalScope &&
    personalState.cursor === personalCursor && personalState.generation === personalGeneration &&
    isCurrentApiPrincipalScope(personalState.principal) ? personalState : null;
  useEffect(() => {
    if (!personalConnectionsAllowed) {
      setPersonalPageRequest(null);
      setPersonalState(null);
      return;
    }
    if (!open || !tenantId || !userId || !personalScope) return;
    const principal = captureApiPrincipalScope(tenantId, userId);
    if (!principal || principal.revision !== principalRevision) return;
    const evidence = { scope: personalScope, principal, cursor: personalCursor, generation: personalGeneration };
    let cancelled = false;
    setPersonalState(null);
    const endpoint = "/api/settings/model/credentials/chat-connections?limit=50" +
      (personalCursor ? "&after=" + encodeURIComponent(personalCursor) : "");
    apiClient.get<unknown>(endpoint, principal).then((data) => {
      if (cancelled || !isCurrentApiPrincipalScope(principal)) return;
      const page = parsePersonalConnectionPage(data, personalCursor);
      if (!page) throw new Error("Invalid personal connection catalog");
      setPersonalState({ ...evidence, page, error: false });
    }).catch(() => {
      if (!cancelled && isCurrentApiPrincipalScope(principal))
        setPersonalState({ ...evidence, page: null, error: true });
    });
    return () => { cancelled = true; };
  }, [open, tenantId, userId, personalScope, principalRevision, personalCursor, personalGeneration, personalConnectionsAllowed]);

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
    if (disabled || !catalog || catalog.catalog_version === "bootstrap" || !selection || selection.credentialId) return;
    const selected = catalog.providers.find((provider) => provider.id === selection.provider);
    if (!selectableModels(selected).some((model) => model.id === selection.model)) {
      // An inventory change must not leave an obsolete per-message request
      // silently attached to the next CopilotKit run. A persisted account
      // preference may have arrived before the catalog did; dropping it
      // locally is not a reason to overwrite the saved preference.
      if (onSelectionInvalidated) onSelectionInvalidated();
      else onSelectionChange(null);
    }
  }, [catalog, selection, onSelectionChange, onSelectionInvalidated, disabled]);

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
  const canChoose = validCatalog && !isLoading && !disabled;
  const selectedModel = providers.find((provider) => provider.id === selection?.provider)
    ?.models?.find((model) => model.id === selection?.model);
  const label = selection ? (selection.credentialId ? selection.model + " · Personal" : selectedModel?.label || selection.model) : "Automatic";
  const refresh = () => {
    if (disabled || isLoading) return;
    setPersonalPageRequest(null);
    setPersonalGeneration(generation => generation + 1);
    setIsLoading(true);
    setRefreshGeneration((generation) => generation + 1);
  };

  return (
    <Popover open={open} onOpenChange={(next) => {
      setOpen(next);
      if (next) {
        setQuery("");
        setPersonalPageRequest(null);
        setPersonalState(null);
      }
    }}>
      <PopoverTrigger asChild>
        <button type="button" aria-label={`Model settings: ${label}`}
          title={selection ? `${selection.provider} / ${selection.model}` : "Automatic routing (Karen default)"}
          className="inline-flex h-11 max-w-[min(9.5rem,45vw)] items-center gap-1 rounded-full px-2.5 text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring sm:max-w-[12rem]">
          <span className="min-w-0 truncate">{label}</span>
          <ChevronDown aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        </button>
      </PopoverTrigger>
      <PopoverContent side="top" align="start" sideOffset={8}
        aria-label="Model preferences" data-testid="karen-composer-model-menu"
        className="w-96 max-w-[calc(100vw-2rem)] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto p-3"
        onClick={(event) => event.stopPropagation()}>
        <section aria-label="Runtime provider discovery" className="min-w-0">
          <fieldset disabled={disabled} className="min-w-0 space-y-2 disabled:opacity-60">
            <legend className="sr-only">Model preferences</legend>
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
      <button type="button" aria-label="Automatic routing (Karen default)" aria-pressed={selection === null} onClick={() => {
          if (disabled) return;
          onSelectionChange(null);
          setOpen(false);
        }}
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
                const selected = !selection?.credentialId && selection?.provider === provider.id && selection.model === model.id;
                return (
                  <button key={model.id} type="button" disabled={!canChoose}
                    aria-label={`${model.label || model.id} (${provider.label || provider.id})`}
                    aria-pressed={selected}
                    onClick={() => {
                      if (canChoose && selectableModels(provider).some((entry) => entry.id === model.id)) {
                        onSelectionChange({ provider: provider.id, model: model.id });
                        setOpen(false);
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
      <section aria-label="Personal connections" className="space-y-2 border-t border-border/60 pt-2">
        <h3 className="text-xs font-medium">Personal connections</h3>
        {!personalConnectionsAllowed ? <p role="status" className="text-xs text-muted-foreground">Personal connections are unavailable in an Agent Runtime workspace. Choose Automatic or a workspace model.</p>
          : !personalScope ? <p role="status" className="text-xs text-muted-foreground">Sign in to verify personal connections.</p>
          : !visiblePersonalState ? <p role="status" className="text-xs text-muted-foreground">Checking personal connections…</p>
          : visiblePersonalState.error ? <p role="status" className="text-xs text-muted-foreground">Personal connection catalog unavailable. Your selection was not changed.</p>
          : !visiblePersonalState.page?.policy_enabled ? <p className="text-xs text-muted-foreground">Personal execution is not enabled.</p>
          : <>
            <p className="text-xs text-muted-foreground">Consented connections. Karen checks permission again when you send.</p>
            {visiblePersonalState.page.connections.filter(row => !needle ||
              [row.provider, row.model].some(value => value.toLowerCase().includes(needle))).map(row => {
              const selected = selection?.credentialId === row.credential_id &&
                selection.provider === row.provider && selection.model === row.model;
              return <button key={row.credential_id} type="button" disabled={disabled}
                aria-pressed={selected}
                onClick={() => {
                  if (disabled || !personalConnectionsAllowed || !isCurrentApiPrincipalScope(visiblePersonalState.principal)) return;
                  onSelectionChange({ provider: row.provider, model: row.model, credentialId: row.credential_id });
                  setOpen(false);
                }}
                className="flex min-h-11 w-full flex-col items-start rounded-lg px-3 py-2 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring aria-pressed:bg-muted">
                <span className="break-all">{row.model}{selected ? " · Selected" : ""}</span>
                <span className="text-xs text-muted-foreground">{row.provider} · Personal connection {row.credential_id.slice(-8)}</span>
              </button>;
            })}
            {!visiblePersonalState.page.connections.length && <p className="text-xs text-muted-foreground">No eligible connections on this page.</p>}
            {visiblePersonalState.page.next_cursor && <button type="button" disabled={disabled}
              onClick={() => {
                const cursor = visiblePersonalState.page?.next_cursor;
                if (!disabled && personalScope && cursor && isCurrentApiPrincipalScope(visiblePersonalState.principal))
                  setPersonalPageRequest({ scope: personalScope, cursor });
              }}
              className="min-h-9 rounded-lg px-3 text-xs hover:bg-muted">Next connections</button>}
            {personalCursor && <button type="button" disabled={disabled} onClick={() => setPersonalPageRequest(null)}
              className="min-h-9 rounded-lg px-3 text-xs hover:bg-muted">First connections</button>}
          </>}
      </section>
      <p role={selection ? "status" : undefined} data-testid={selection ? "karen-pending-model-preference" : undefined} className="text-xs text-muted-foreground">
        {selection
          ? `Requested: ${selection.provider} / ${selection.model}${selection.credentialId ? " · Personal connection " + selection.credentialId.slice(-8) : ""}. Karen reports the actual model after execution.`
          : "Automatic lets Karen choose an available model. Your preference may change if a model is unavailable."}
      </p>
      {onOpenProviders && (
        <button type="button" onClick={() => {
          if (disabled) return;
          setOpen(false);
          onOpenProviders();
        }}
          className="min-h-11 w-full rounded-lg border-t border-border/60 px-3 text-left text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
          Configure providers
        </button>
      )}
          </fieldset>
          {disabled && <p role="status" className="mt-2 text-xs text-muted-foreground">
            Model changes are unavailable while Karen is processing this message.
          </p>}
        </section>
      </PopoverContent>
    </Popover>
  );
}
