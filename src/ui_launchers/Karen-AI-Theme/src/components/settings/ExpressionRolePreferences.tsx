"use client";

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { CheckCircle2, CircleAlert, Loader2, LockKeyhole, RefreshCw, Sparkles } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { ApiError, apiClient, isCurrentApiPrincipalScope, type ApiPrincipalScope } from '@/lib/api';
import {
  type NormalizedRuntimeInventory, type NormalizedRuntimeProvider, type RuntimeProviderModel,
  getProviderModelDiscoveryNotice, isRuntimeProviderOperational, normalizeDiscoveredProviderModels,
} from '@/lib/model-runtime-inventory';
import {
  type ExpressionDefinition, type PreferenceChoice, type PreferenceMode,
  type PreferenceReceipt, type PreferenceScope,
  EXPRESSION_DEFINITIONS_ENDPOINT, INHERIT_CHOICE,
  buildPreferenceWrite, canManagePreference, confirmPreferenceWrite,
  definitionKey, isPreferenceChoice, parseExpressionCatalog, parsePreferenceReceipt,
  preferencePath, samePreference,
} from '@/lib/expression-preferences';

const SELECT_CLASS = 'h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50';
const SCOPE_LABEL = { system: 'System', workspace: 'Workspace', personal: 'Personal' } as const;
const MODE_LABEL = {
  inherit: 'Inherit defaults', disabled: 'Disabled', automatic: 'Automatic', custom: 'Specific provider and model',
} as const;
const REGISTRATION_LABEL = {
  definition_disabled: 'Definition disabled',
  required_missing: 'Required capabilities missing',
  optional_missing: 'Optional capabilities missing',
  registered: 'Capabilities registered',
} as const;

function choiceLabel(choice: PreferenceChoice): string {
  return choice.mode === 'custom' ? String(choice.provider) + ' / ' + String(choice.model) : MODE_LABEL[choice.mode];
}

const EXPRESSION_META: Record<string, { summary: string; category: string }> = {
  coding: { summary: 'Software engineering and code assistance', category: 'Build' },
  reasoning: { summary: 'Complex questions, constraints, and analysis', category: 'Think' },
  decision: { summary: 'Compare alternatives and explain tradeoffs', category: 'Decide' },
  research: { summary: 'Synthesize authorized evidence with sources', category: 'Research' },
  'image-analysis': { summary: 'Interpret visual input you provide', category: 'Understand' },
};

function registrationLabel(definition: ExpressionDefinition): string {
  if (!definition.enabled) return REGISTRATION_LABEL.definition_disabled;
  return REGISTRATION_LABEL[definition.capability_registration.state];
}

function registrationTone(definition: ExpressionDefinition): 'success' | 'warning' | 'muted' {
  if (!definition.enabled || definition.capability_registration.state === 'required_missing') return 'warning';
  if (definition.capability_registration.state === 'registered') return 'success';
  return 'muted';
}

function registrationCardLabel(definition: ExpressionDefinition): string {
  if (!definition.enabled) return 'Disabled';
  if (definition.capability_registration.state === 'registered') return 'Catalog ready';
  if (definition.capability_registration.state === 'required_missing') return 'Required gaps';
  return 'Optional gaps';
}

type EvidenceTone = 'success' | 'warning' | 'danger' | 'muted';

function providerAvailabilityEvidence(provider: NormalizedRuntimeProvider): {
  label: string;
  detail: string;
  tone: EvidenceTone;
} {
  if (provider.policy_allowed === false) {
    return { label: 'Policy blocked', detail: 'Runtime policy does not allow this provider.', tone: 'danger' };
  }
  if (provider.enabled === false || provider.chat_enabled === false) {
    return { label: 'Disabled', detail: 'The provider is not published for chat execution.', tone: 'danger' };
  }
  if (provider.is_configured === false) {
    return { label: 'Setup required', detail: 'Required provider configuration is missing.', tone: 'warning' };
  }
  const observed = String(provider.health?.status || provider.health_status || 'unknown').toLowerCase();
  if (isRuntimeProviderOperational(provider) && observed === 'healthy') {
    return { label: 'Observed healthy', detail: 'The canonical provider health monitor has a healthy observation.', tone: 'success' };
  }
  if (observed === 'degraded') {
    return { label: 'Degraded', detail: 'The canonical provider health monitor reports degraded service.', tone: 'warning' };
  }
  if (observed === 'unhealthy' || observed === 'unavailable') {
    return { label: 'Unavailable', detail: 'The canonical provider health monitor reports no usable service.', tone: 'danger' };
  }
  return { label: 'Health unverified', detail: 'No completed provider health observation proves readiness.', tone: 'warning' };
}

function isChatVisibleModel(provider: NormalizedRuntimeProvider, modelId: string | null): boolean {
  if (!modelId || provider.selectable === false || provider.user_selectable === false) return false;
  const visibility = provider.chat_model_visibility;
  return !visibility || visibility[modelId] !== false;
}

function modelInventoryEvidence(model: RuntimeProviderModel | undefined): {
  label: string;
  detail: string;
  tone: EvidenceTone;
} {
  if (!model) {
    return { label: 'Model not observed', detail: 'The selected model is not present in the current runtime inventory.', tone: 'warning' };
  }
  if (['provider_live', 'local_runtime', 'ollama_native'].includes(String(model.source))) {
    return { label: 'Live inventory observed', detail: 'The model was returned by the canonical provider/runtime inventory.', tone: 'success' };
  }
  return { label: 'Catalog only', detail: 'The model ID is configured, but live provider inventory has not verified it.', tone: 'warning' };
}

function evidenceClass(tone: EvidenceTone): string {
  return tone === 'success' ? 'text-emerald-700 dark:text-emerald-300'
    : tone === 'danger' ? 'text-destructive'
      : tone === 'warning' ? 'text-amber-700 dark:text-amber-300'
        : 'text-muted-foreground';
}

interface InventoryProps {
  inventory: NormalizedRuntimeInventory | null;
  inventoryLoading: boolean;
  inventoryError: string;
  onRefreshInventory: () => void;
}

interface CatalogProps extends InventoryProps {
  principalScope: ApiPrincipalScope;
}

/** The existing Expression settings page mounts this editor once per authenticated principal. */
export default function ExpressionRolePreferences({
  principalScope, ...inventoryProps
}: CatalogProps) {
  const [definitions, setDefinitions] = useState<ExpressionDefinition[] | null>(null);
  const [selectedKey, setSelectedKey] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [editorBusy, setEditorBusy] = useState(false);
  const generation = useRef(0);
  const selectorId = useId();

  const loadCatalog = useCallback(async () => {
    const request = ++generation.current;
    setDefinitions(null);
    setError('');
    setLoading(true);
    setEditorBusy(false);
    try {
      if (!isCurrentApiPrincipalScope(principalScope)) throw new Error('Session changed');
      const response = await apiClient.get<unknown>(EXPRESSION_DEFINITIONS_ENDPOINT, principalScope);
      if (request !== generation.current) return;
      if (!isCurrentApiPrincipalScope(principalScope)) throw new Error('Session changed');
      const catalog = parseExpressionCatalog(response);
      const specialized = catalog.filter(row => row.expression_id !== 'conversation');
      setDefinitions(specialized);
      setSelectedKey(previous => specialized.some(row => definitionKey(row) === previous)
        ? previous : specialized[0] ? definitionKey(specialized[0]) : '');
    } catch {
      if (request === generation.current) {
        setError('Expression catalog could not be verified. Reload before editing.');
      }
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [principalScope]);

  useEffect(() => {
    void loadCatalog();
    return () => { generation.current++; };
  }, [loadCatalog]);

  const selected = definitions?.find(row => definitionKey(row) === selectedKey);
  const current = isCurrentApiPrincipalScope(principalScope);

  return (
    <Card>
      <CardHeader className="border-b bg-muted/10">
        <div className="flex items-start gap-3">
          <div className="mt-0.5 rounded-lg border border-primary/20 bg-primary/10 p-2 text-primary">
            <Sparkles className="h-5 w-5" aria-hidden="true" />
          </div>
          <div>
            <CardTitle>Expression catalog</CardTitle>
            <CardDescription>Choose the kind of work you want to configure. Automatic behavior remains the default; saved choices are routing preferences, not execution permission.</CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-5 pt-5">
        {!current ? <p role="alert">Authentication changed. Reopen Expression settings.</p> : loading ? (
          <p role="status" className="flex items-center gap-2 text-sm"><Loader2 className="h-4 w-4 animate-spin" /> Loading Expressions…</p>
        ) : error || !definitions ? (
          <div className="space-y-3">
            <p role="alert" className="text-sm text-destructive">{error || 'Expression catalog unavailable.'}</p>
            <Button type="button" variant="outline" onClick={() => void loadCatalog()}>Reload Expressions</Button>
          </div>
        ) : definitions.length === 0 ? (
          <p className="text-sm text-muted-foreground">No specialized Expressions are registered.</p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label="Expression catalog">
              {definitions.map(row => {
                const meta = EXPRESSION_META[row.expression_id] || { summary: row.purpose, category: 'Specialized' };
                const tone = registrationTone(row);
                const Icon = tone === 'success' ? CheckCircle2 : tone === 'warning' ? CircleAlert : LockKeyhole;
                return (
                  <button
                    key={definitionKey(row)}
                    type="button"
                    aria-label={row.name + ' ' + SCOPE_LABEL[row.scope] + ' Expression'}
                    aria-pressed={definitionKey(row) === selectedKey}
                    disabled={editorBusy}
                    onClick={() => setSelectedKey(definitionKey(row))}
                    className={"rounded-xl border p-4 text-left transition-colors hover:border-primary/50 hover:bg-muted/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring " + (definitionKey(row) === selectedKey ? 'border-primary bg-primary/5' : 'border-border/60')}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <p className="font-semibold">{row.name}</p>
                        <p className="mt-1 text-xs uppercase tracking-wide text-muted-foreground">{meta.category} · {SCOPE_LABEL[row.scope]}</p>
                      </div>
                      <Icon className={"h-4 w-4 " + (tone === 'success' ? 'text-emerald-600' : tone === 'warning' ? 'text-amber-600' : 'text-muted-foreground')} aria-hidden="true" />
                    </div>
                    <p className="mt-3 text-sm text-muted-foreground">{meta.summary}</p>
                    <Badge variant={tone === 'success' ? 'default' : tone === 'warning' ? 'destructive' : 'secondary'} className="mt-3 text-[10px]">
                      {registrationCardLabel(row)}
                    </Badge>
                    <p className="mt-2 text-[11px] text-muted-foreground">Preferences only · specialized execution not authorized</p>
                  </button>
                );
              })}
            </div>
            <div className="flex flex-wrap items-end gap-3">
              <div className="min-w-0 flex-1 space-y-2">
                <Label htmlFor={selectorId}>Expression</Label>
                <select id={selectorId} className={SELECT_CLASS} value={selectedKey}
                  disabled={editorBusy} onChange={event => setSelectedKey(event.target.value)}>
                  {definitions.map(row => (
                    <option key={definitionKey(row)} value={definitionKey(row)}>
                      {row.name} · {SCOPE_LABEL[row.scope]}{row.enabled ? '' : ' · Disabled'}
                    </option>
                  ))}
                </select>
              </div>
              <Button variant="outline" type="button" disabled={editorBusy}
                onClick={() => void loadCatalog()}>
                <RefreshCw className="mr-2 h-4 w-4" /> Reload Expressions
              </Button>
            </div>
            {selected && <ExpressionPreferenceEditor
              key={definitionKey(selected) + ':' + selected.version}
              principalScope={principalScope} definition={selected}
              onBusyChange={setEditorBusy} {...inventoryProps}
            />}
          </>
        )}
      </CardContent>
    </Card>
  );
}

interface EditorProps extends CatalogProps {
  definition: ExpressionDefinition;
  onBusyChange: (busy: boolean) => void;
}

interface DiscoveryResponse {
  provider: string;
  models: RuntimeProviderModel[];
  discovery_status?: 'ready' | 'catalog_only' | 'empty';
  inventory_source?: 'configured_catalog' | 'local_runtime' | 'provider_live' | 'ollama_native' | 'mixed' | 'none';
  live_discovery_failed?: boolean;
}

function isDiscoveryResponse(value: unknown, providerId: string): value is DiscoveryResponse {
  if (!value || typeof value !== 'object') return false;
  const result = value as Partial<DiscoveryResponse>;
  return result.provider === providerId && Array.isArray(result.models) &&
    result.models.length <= 10000 && result.models.every(model =>
      model && typeof model.id === 'string' && typeof model.name === 'string');
}

function ExpressionPreferenceEditor({
  definition, principalScope, inventory, inventoryLoading, inventoryError, onRefreshInventory, onBusyChange,
}: EditorProps) {
  const [receipt, setReceipt] = useState<PreferenceReceipt | null>(null);
  const [scope, setScope] = useState<PreferenceScope>('personal');
  const [choice, setChoice] = useState<PreferenceChoice>(INHERIT_CHOICE);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [discovery, setDiscovery] = useState<{ provider: string; models: RuntimeProviderModel[]; notice: string } | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [discoveryError, setDiscoveryError] = useState('');
  const generation = useRef(0);
  const discoveryGeneration = useRef(0);
  const pendingSave = useRef(false);
  const id = useId();

  const isCurrent = (request: number) => generation.current === request && isCurrentApiPrincipalScope(principalScope);

  const resetDiscovery = () => {
    discoveryGeneration.current++;
    setDiscovery(null);
    setDiscovering(false);
    setDiscoveryError('');
  };

  useEffect(() => {
    const request = ++generation.current;
    setLoading(true);
    setReceipt(null);
    setError('');
    setNotice('');
    setScope('personal');
    setChoice(INHERIT_CHOICE);
    const read = async () => {
      try {
        if (!isCurrentApiPrincipalScope(principalScope)) throw new Error('Session changed');
        const response = await apiClient.get<unknown>(preferencePath(definition), principalScope);
        if (generation.current !== request) return;
        if (!isCurrentApiPrincipalScope(principalScope)) throw new Error('Session changed');
        const verified = parsePreferenceReceipt(response, definition);
        setReceipt(verified);
        setChoice(verified.personal.choice);
      } catch {
        if (generation.current === request) {
          setError('Preference state could not be verified. Reload Expressions before editing.');
        }
      } finally {
        if (generation.current === request) setLoading(false);
      }
    };
    void read();
    return () => {
      generation.current++;
      discoveryGeneration.current++;
      pendingSave.current = false;
    };
  }, [definition, principalScope, onBusyChange]);

  // A refreshed shared provider configuration invalidates prior model enumeration.
  useEffect(() => {
    discoveryGeneration.current++;
    setDiscovery(null);
    setDiscovering(false);
    setDiscoveryError('');
  }, [inventory]);

  const providers = (inventory?.providers || []).filter(provider => provider.enabled === true && provider.id !== 'fallback');
  const provider = providers.find(candidate => candidate.id === choice.provider);
  const candidates = provider ? (discovery?.provider === provider.id
    ? discovery.models : normalizeDiscoveredProviderModels(provider.id, provider.models)) : [];
  const models = Array.from(new Map(candidates.filter(model => isPreferenceChoice({
    mode: 'custom', provider: provider?.id, model: model.id,
  })).map(model => [model.id, model])).values());
  const manual = provider?.supports_manual_model_entry === true;
  const modelPresent = models.some(model => model.id === choice.model);
  const customValid = choice.mode !== 'custom' || (
    !inventoryLoading && !inventoryError && !discovering && Boolean(provider) &&
    isPreferenceChoice(choice) && (manual || (!discoveryError && modelPresent))
  );
  const editable = Boolean(receipt && canManagePreference(receipt, scope));
  const saved = receipt?.[scope];
  const registration = definition.capability_registration;
  const current = isCurrentApiPrincipalScope(principalScope);
  const hasEdits = Boolean(saved && !samePreference(saved.choice, choice));
  const dirty = hasEdits || saved?.state === 'stale';
  const saveEnabled = Boolean(current && receipt && editable && dirty && !saving &&
    customValid && isPreferenceChoice(choice) &&
    (definition.enabled || choice.mode === 'inherit' || choice.mode === 'disabled') &&
    receipt[scope].revision < Number.MAX_SAFE_INTEGER);

  const changeScope = (next: PreferenceScope) => {
    if (next !== 'personal' && next !== 'workspace') return;
    if (!receipt || pendingSave.current || receipt[next].state === 'not_applicable') return;
    resetDiscovery();
    setScope(next);
    setChoice(receipt[next].choice);
    setNotice('');
  };

  const changeMode = (mode: PreferenceMode) => {
    if (!['inherit', 'disabled', 'automatic', 'custom'].includes(mode)) return;
    resetDiscovery();
    setChoice({ mode, provider: null, model: null });
    setNotice('');
  };

  const discover = async () => {
    if (!provider || !current || saving || discovering) return;
    const request = generation.current;
    const discoveryRequest = ++discoveryGeneration.current;
    const providerId = provider.id;
    setDiscovering(true);
    setDiscovery(null);
    setDiscoveryError('');
    try {
      const result = await apiClient.get<unknown>(
        '/api/settings/model/providers/' + encodeURIComponent(providerId) + '/models', principalScope,
      );
      if (!isCurrent(request) || discoveryGeneration.current !== discoveryRequest) return;
      if (!isDiscoveryResponse(result, providerId)) throw new Error('Invalid discovery');
      setDiscovery({
        provider: providerId,
        models: normalizeDiscoveredProviderModels(providerId, result.models),
        notice: getProviderModelDiscoveryNotice(result) ||
          (result.live_discovery_failed ? 'Live discovery failed; these results are not verified.' : ''),
      });
    } catch {
      if (isCurrent(request) && discoveryGeneration.current === discoveryRequest) {
        setDiscovery({ provider: providerId, models: [], notice: '' });
        setDiscoveryError('Model discovery could not be confirmed. Refresh or choose another provider.');
      }
    } finally {
      if (isCurrent(request) && discoveryGeneration.current === discoveryRequest) setDiscovering(false);
    }
  };

  const save = async () => {
    if (!receipt || !saveEnabled || pendingSave.current || !current) return;
    const request = generation.current;
    const target = scope;
    pendingSave.current = true;
    setSaving(true);
    onBusyChange(true);
    setError('');
    setNotice('');
    try {
      const payload = buildPreferenceWrite(receipt, definition, target, choice);
      const response = await apiClient.put<unknown>(preferencePath(definition) + '/' + target, payload,
        { redirect: 'error' }, principalScope);
      if (!isCurrent(request)) return;
      const verified = confirmPreferenceWrite(response, definition, target, payload);
      setReceipt(verified);
      setChoice(verified[target].choice);
      setNotice('Preference saved. Runtime execution is not authorized by this setting.');
    } catch (failure) {
      if (isCurrent(request)) {
        // A lost response may have committed. Do not use the old revision or
        // automatically retry; require fresh catalog and preference readback.
        setReceipt(null);
        setChoice(INHERIT_CHOICE);
        setError(failure instanceof ApiError && failure.status === 409
          ? 'This Expression or preference changed. Reload Expressions before saving again.'
          : failure instanceof ApiError && failure.status === 403
            ? 'Management permission was denied. Reload Expressions to check access.'
            : 'Save could not be confirmed. Reload Expressions before trying again.');
      }
    } finally {
      if (generation.current === request) {
        pendingSave.current = false;
        setSaving(false);
        onBusyChange(false);
        if (!isCurrentApiPrincipalScope(principalScope)) {
          setReceipt(null);
          setChoice(INHERIT_CHOICE);
          setNotice('');
          setError('Authentication changed. Reopen Expression settings.');
        }
      }
    }
  };

  return (
    <div className="space-y-4 rounded-lg border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-base font-semibold break-words">{definition.name}</h3>
          <p className="mt-1 text-sm text-muted-foreground break-words">{definition.purpose}</p>
        </div>
        <Badge variant="outline" className="max-w-full whitespace-normal">
          {REGISTRATION_LABEL[registration.state]}
        </Badge>
      </div>
      <p className="text-xs text-muted-foreground break-words">
        Required capabilities: {definition.required_capabilities.join(', ') || 'None declared'}
        {definition.optional_capabilities.length > 0 && ` · Optional: ${definition.optional_capabilities.join(', ')}`}
      </p>
      <div role="group" className="space-y-1 text-xs text-muted-foreground break-words" aria-label="Capability registration">
        {registration.missing_required.length > 0 && (
          <p>Missing required: {registration.missing_required.join(', ')}</p>
        )}
        {registration.missing_optional.length > 0 && (
          <p>Missing optional: {registration.missing_optional.join(', ')}</p>
        )}
        <p>Registration does not verify model qualification or runtime readiness.</p>
      </div>
      {loading ? <p role="status" className="text-sm">Loading saved preferences…</p>
        : error || !receipt || !current ? (
          <p role="alert" className="text-sm text-destructive">{error || 'Preference state unavailable. Reload Expressions.'}</p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2 text-sm">
              <div className="min-w-0 rounded-md bg-muted/40 p-3">
                <p className="text-xs text-muted-foreground">Personal preference</p>
                <p className="break-words">{choiceLabel(receipt.personal.choice)}</p>
                {receipt.personal.state === 'stale' && <p className="text-xs text-amber-700 dark:text-amber-300">Requires rebind</p>}
              </div>
              {receipt.workspace.state !== 'not_applicable' && <div className="min-w-0 rounded-md bg-muted/40 p-3">
                <p className="text-xs text-muted-foreground">Workspace preference</p>
                <p className="break-words">{choiceLabel(receipt.workspace.choice)}</p>
                {receipt.workspace.state === 'stale' && <p className="text-xs text-amber-700 dark:text-amber-300">Requires rebind</p>}
              </div>}
            </div>
            <div className="rounded-md border p-3 text-sm">
              <p className="text-xs text-muted-foreground">Resolved desired preference (not running model)</p>
              <p className="font-medium break-words">{choiceLabel(receipt.desired)}</p>
              {receipt.source === 'stale_binding' && <p className="mt-1 text-xs text-muted-foreground">Definition changed. Rebind the stale preference to restore a desired selection.</p>}
              {receipt.workspace.state === 'current' && receipt.workspace.choice.mode === 'disabled' &&
                <p className="mt-1 text-xs text-muted-foreground">Workspace disables this Expression, overriding personal preference.</p>}
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor={id + '-scope'}>Edit scope</Label>
                <select id={id + '-scope'} className={SELECT_CLASS} value={scope} disabled={saving}
                  onChange={event => changeScope(event.target.value as PreferenceScope)}>
                  <option value="personal">Personal{receipt.can_manage_personal ? '' : ' (read only)'}</option>
                  {receipt.workspace.state !== 'not_applicable' &&
                    <option value="workspace">Workspace{receipt.can_manage_workspace ? '' : ' (read only)'}</option>}
                </select>
              </div>
              <div className="space-y-2">
                <Label htmlFor={id + '-mode'}>Preference mode</Label>
                <select id={id + '-mode'} className={SELECT_CLASS} value={choice.mode} disabled={!editable || saving}
                  onChange={event => changeMode(event.target.value as PreferenceMode)}>
                  <option value="inherit">Inherit defaults</option>
                  <option value="disabled">Disabled</option>
                  <option value="automatic" disabled={!definition.enabled}>Automatic</option>
                  <option value="custom" disabled={!definition.enabled}>Specific provider and model</option>
                </select>
              </div>
            </div>
            {!editable && <p className="text-sm text-muted-foreground">You can review this scope, but management permission is required to edit it.</p>}
            {choice.mode === 'custom' && (
              <div className="space-y-4">
                {inventoryError && <div className="flex flex-wrap items-center gap-2">
                  <p role="alert" className="text-sm text-destructive">Shared model inventory unavailable.</p>
                  <Button variant="outline" type="button" disabled={inventoryLoading || saving} onClick={onRefreshInventory}>Retry provider inventory</Button>
                </div>}
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor={id + '-provider'}>Shared provider</Label>
                    <select id={id + '-provider'} className={SELECT_CLASS} value={choice.provider || ''}
                      disabled={!editable || saving || inventoryLoading || Boolean(inventoryError)}
                      onChange={event => {
                        resetDiscovery();
                        setChoice({ mode: 'custom', provider: event.target.value || null, model: null });
                        setNotice('');
                      }}>
                      <option value="">{inventoryLoading ? 'Loading providers…' : 'Choose provider'}</option>
                      {choice.provider && !provider && <option value={choice.provider} disabled>{choice.provider} (not available in inventory)</option>}
                      {providers.map(item => <option key={item.id} value={item.id}>{item.display_name}</option>)}
                    </select>
                    {provider && <p className="text-xs text-muted-foreground">{provider.policy_allowed === false ? 'Current policy does not allow this provider; saving cannot override policy.' : provider.is_configured === true ? 'Configured; model eligibility not verified.' : 'Provider setup may be required; not verified ready.'}</p>}
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor={id + '-model'}>Model</Label>
                    {manual ? <>
                      <Input id={id + '-model'} list={id + '-models'} value={choice.model || ''} maxLength={250}
                        disabled={!editable || saving || !provider || inventoryLoading}
                        onChange={event => { setChoice({ ...choice, model: event.target.value }); setNotice(''); }}
                        placeholder="Enter model ID" />
                      <datalist id={id + '-models'}>
                        {models.map(model => <option key={model.id} value={model.id}>{model.name}</option>)}
                      </datalist>
                    </>
                      : <select id={id + '-model'} className={SELECT_CLASS} value={choice.model || ''}
                        disabled={!editable || saving || !provider || discovering || inventoryLoading}
                        onChange={event => { setChoice({ ...choice, model: event.target.value || null }); setNotice(''); }}>
                        <option value="">{discovering ? 'Discovering models…' : 'Choose model'}</option>
                        {choice.model && !modelPresent && <option value={choice.model} disabled>{choice.model} (not in inventory)</option>}
                        {models.map(model => <option key={model.id} value={model.id}>{model.name || model.id} · {model.id}</option>)}
                      </select>}
                    {manual && <p className="text-xs text-muted-foreground">Manual model ID; availability is not verified.</p>}
                  </div>
                </div>
                {provider && (() => {
                  const providerEvidence = providerAvailabilityEvidence(provider);
                  const selectedModel = models.find(model => model.id === choice.model);
                  const modelEvidence = modelInventoryEvidence(selectedModel);
                  const observedSelection = Boolean(
                    choice.model && modelPresent && providerEvidence.tone === 'success' &&
                    modelEvidence.label === 'Live inventory observed' &&
                    isChatVisibleModel(provider, choice.model),
                  );
                  return (
                    <div className="space-y-3 rounded-md border bg-muted/20 p-3" aria-label="Expression runtime evidence">
                      <div>
                        <p className="text-sm font-medium">Runtime evidence</p>
                        <p className="text-xs text-muted-foreground">These facts come from Model Runtime. They do not grant specialized Expression execution.</p>
                      </div>
                      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 text-xs">
                        <div>
                          <p className="text-muted-foreground">Provider availability</p>
                          <p className={"font-medium " + evidenceClass(providerEvidence.tone)}>{providerEvidence.label}</p>
                          <p className="mt-1 text-muted-foreground">{providerEvidence.detail}</p>
                        </div>
                        <div>
                          <p className="text-muted-foreground">Model inventory</p>
                          <p className={"font-medium " + evidenceClass(modelEvidence.tone)}>{modelEvidence.label}</p>
                          <p className="mt-1 text-muted-foreground">{modelEvidence.detail}</p>
                        </div>
                        <div>
                          <p className="text-muted-foreground">Selection eligibility</p>
                          <p className={"font-medium " + evidenceClass(observedSelection ? 'success' : 'warning')}>
                            {observedSelection ? 'Observed eligible' : 'Not verified'}
                          </p>
                          <p className="mt-1 text-muted-foreground">Selection evidence is separate from authorization and qualification.</p>
                        </div>
                        <div>
                          <p className="text-muted-foreground">Qualification</p>
                          <p className="font-medium text-amber-700 dark:text-amber-300">Unverified</p>
                          <p className="mt-1 text-muted-foreground">No Model Runtime qualification receipt is available for this Expression.</p>
                        </div>
                      </div>
                      <p className="text-xs text-muted-foreground">Execution authorization: <span className="font-medium">Not authorized by this preference</span>.</p>
                    </div>
                  );
                })()}
                <div className="flex flex-wrap items-center gap-3">
                  <Button type="button" variant="outline" size="sm"
                    disabled={!editable || !provider || discovering || saving || inventoryLoading}
                    onClick={() => void discover()}>
                    <RefreshCw className="mr-2 h-4 w-4" /> {discovering ? 'Discovering…' : 'Refresh model list'}
                  </Button>
                  {discoveryError && <p role="alert" className="text-sm text-destructive">{discoveryError}</p>}
                  {discovery?.notice && <p className="text-xs text-muted-foreground">{discovery.notice}</p>}
                  {!discovering && provider && models.length === 0 && !manual && !discoveryError &&
                    <p className="text-sm text-muted-foreground">No selectable model IDs reported.</p>}
                </div>
                <p className="text-xs text-muted-foreground">Shared providers only. Personal connections are not yet supported for specialized Expression preferences. Reported model IDs are configuration choices, not proof of qualification.</p>
              </div>
            )}
            {saved?.state === 'stale' && <p role="status" className="text-sm text-muted-foreground">Saving explicitly binds this preference to the current definition version.</p>}
            {hasEdits && !saving && <p className="text-xs text-muted-foreground">Unsaved changes are discarded when you switch scope or Expression.</p>}
            <div className="flex flex-wrap items-center gap-3">
              <Button type="button" disabled={!saveEnabled} onClick={() => void save()}>
                {saving ? 'Saving…' : 'Save preference'}
              </Button>
              {hasEdits && saved && <Button type="button" variant="outline" disabled={saving} onClick={() => {
                resetDiscovery();
                setChoice(saved.choice);
                setNotice('');
              }}>Discard changes</Button>}
              {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
            </div>
          </>
        )}
    </div>
  );
}
