import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const settings = readFileSync(resolve(process.cwd(), 'src/components/settings/SettingsDialog.tsx'), 'utf8');
const dashboard = readFileSync(resolve(process.cwd(), 'src/app/dashboard/page.tsx'), 'utf8');
const models = readFileSync(resolve(process.cwd(), 'src/components/settings/ModelSettings.tsx'), 'utf8');
const expression = readFileSync(resolve(process.cwd(), 'src/components/settings/ExpressionSettings.tsx'), 'utf8');
const downloads = readFileSync(resolve(process.cwd(), 'src/components/settings/ModelDownloads.tsx'), 'utf8');
const facts = readFileSync(resolve(process.cwd(), 'src/components/settings/PersonalFactsSettings.tsx'), 'utf8');
const privacy = readFileSync(resolve(process.cwd(), 'src/components/settings/PrivacySettings.tsx'), 'utf8');
const notifications = readFileSync(resolve(process.cwd(), 'src/components/settings/NotificationSettings.tsx'), 'utf8');
const channels = readFileSync(resolve(process.cwd(), 'src/components/settings/ChannelsSettings.tsx'), 'utf8');

describe('settings UX ownership contract', () => {
  it('keeps settings navigation in the shell and persistence in existing panels', () => {
    expect(settings).toContain("render: () => <ModelSettings />");
    expect(settings).toContain("id: 'expressions'");
    expect(settings).toContain('render: () => <ExpressionSettings mode="catalog" />');
    expect(settings).toContain("id: 'expression-runtime' as const");
    expect(settings).toContain('render: () => <ExpressionSettings mode="runtime" />');
    expect(settings).toContain("...(adminMode ? [{");
    expect(settings).not.toContain("render: () => <ExpressionSettings />");
    expect(settings).not.toContain('localStorage.setItem');
    expect(settings).not.toContain("apiClient.put");
  });

  it('reports model load failures without silently presenting a configuration', () => {
    expect(models).toContain("setSettingsLoadError(message)");
    expect(models).toContain("if (!settings || settingsLoadError)");
    expect(models).toContain('role="alert"');
    expect(models).toContain('Retry loading settings');
    expect(models).toContain('onClick={() => void loadSettings()}');
    expect(models).toContain('The current saved provider and model selection could not be confirmed');
  });

  it('refreshes authoritative settings after each unconfirmed mutation', () => {
    for (const [start, end] of [
      ['const handleSave =', 'const handleClearApiKey ='],
      ['const handleClearApiKey =', 'const handleAdminChatAccessChange ='],
      ['const handleAdminChatAccessChange =', 'const handleCreateCustomProvider ='],
      ['const handleCreateCustomProvider =', 'if (isLoading) {'],
    ]) {
      const handler = models.split(start)[1]?.split(end)[0] || '';
      expect(handler.split('catch (error) {')[1]).toContain('await loadSettings();');
    }
    const clear = models.split('const handleClearApiKey =')[1]?.split('const handleAdminChatAccessChange =')[0] || '';
    expect(clear).not.toContain('runtime_source:');
    expect(models).not.toContain("runtime_source === 'container' ? 'container' : 'host'");
    expect(models).toContain("setRuntimeSource(usesRuntimeOptions ? selectedSource : '');");
  });

  it('cannot claim a stored key or a legacy validation response is verified', () => {
    expect(models).toContain("setApiKeyValidationState('idle')");
    expect(models).toContain('key is stored, but has not been verified in this session');
    expect(models).toContain("response.status === 'verified'");
    expect(models).toContain("response.status !== 'verified'");
    expect(models).not.toContain("setApiKeyValidationState(selectedProviderDetails?.api_key_configured ? 'valid' : 'idle')");
    expect(models).not.toContain("if (!response.valid) {");
  });

  it('distinguishes saved provider selection from runtime health and draft changes', () => {
    expect(models).toContain('const hasUnsavedSelection');
    expect(models).toContain("Workspace default:");
    expect(models).toContain("Browsing a provider below does not change the workspace default");
    expect(models).toContain("New default chosen but not saved");
    expect(models).toContain("Registered provider details");
    expect(models).toContain("Save provider connection");
    expect(models).toContain("Set as workspace default");
    expect(models).toContain("canSetWorkspaceDefault");
    expect(models).toContain("configuredEndpoint");
    expect(models).toContain("!isEditingApiKey");
    const saveBranches = models.match(/setWorkspaceDefault\s*\?\s*buildWorkspaceDefaultSavePayload\(\{\s*provider: selectedProvider,\s*model: selectedModel,\s*chatResponseMode,\s*revision: workspaceReceipt!\.revision,\s*\}\)\s*:\s*(\{[\s\S]*?\n\s*\}),\s*\{\},\s*scope,\s*\n\s*\);/);
    expect(saveBranches).not.toBeNull();
    expect(models).toContain("model: params.model.trim()");
    expect(saveBranches?.[1]).not.toMatch(/\b(?:model|workspace_mode|expected_workspace_revision|chat_response_mode)\s*:/);
    expect(models).toContain("expected_workspace_revision: params.revision");
    expect(models).toContain("workspace_mode: 'custom' as const");
    expect(models).toContain("confirmed.revision !== workspaceReceipt!.revision + 1");
    expect(models).toContain("Connection-only saves may store an unverified candidate");
    expect(models).toContain("not verified for chat");
    expect(models).toContain("Ready for chat");
    expect(models).not.toContain("Finalize Intelligence Settings");
    expect(models).not.toContain("Active Node Status");
    expect(models).not.toContain("Active Model</span>");
  });

  it('distinguishes detected runtimes from verified model inventory and handles clipboard denial', () => {
    expect(models).toContain('Detected');
    expect(models).toContain('No models were reported by this provider.');
    expect(models).toContain('saved model availability has not been verified');
    expect(models).toContain('Unable to copy setup command');
    expect(models).toContain('aria-label="Refresh model discovery"');
  });

  it('does not fabricate an enabled expression engine after an unavailable inventory', () => {
    expect(expression).toContain("setLoadError('Karen could not load expression settings");
    expect(expression).toContain("if (loadError || inventoryError || !exprSettings || !modelSettings)");
    expect(expression).toContain('Expression settings unavailable');
    expect(expression).toContain('Retry loading expression settings');
    expect(expression).toContain('const currentEngineConfig = exprSettings.engines?.[activeEngine]');
    expect(expression).not.toContain('fallback_eligible: true,\\n    metadata: {}');
    expect(expression).toContain('Saved primary');
    expect(expression).toContain('"Enabled" : "Disabled"');
  });

  it('never presents stale download reads as healthy empty inventory', () => {
    expect(downloads).toContain('setInstalled(null)');
    expect(downloads).toContain('setDiscovery(null)');
    expect(downloads).toContain('setRuntimeTelemetry(null)');
    expect(downloads).toContain("delete next.jobs");
    expect(downloads).toContain("endpointErrors.jobs ? 'Unavailable' : 'Idle'");
    expect(downloads).toContain("installed ?");
    expect(downloads).toContain('Discovery status unavailable');
  });

  it('blocks download actions when queue or policy truth is unavailable', () => {
    expect(downloads).toContain('Download job status is unavailable.');
    expect(downloads).toContain('Existing jobs may still be running.');
    expect(downloads).toContain('endpointErrors.jobs ? "Jobs unavailable"');
    expect(downloads).toContain('!endpointErrors.jobs &&');
    expect(downloads).toContain('!endpointErrors.policy &&');
    expect(downloads).toContain('!endpointErrors.channels;');
    expect(downloads).toContain('disabled={Boolean(endpointErrors.jobs) || !canPauseJob');
    expect(downloads).toContain('disabled={Boolean(endpointErrors.jobs) || retryingJobs');
  });

  it('does not invent personal memory creation times or reuse stale privacy request status', () => {
    expect(facts).toContain('created_at:');
    expect(facts).not.toContain('new Date().toISOString()');
    expect(privacy).toContain('setRequestStatus(null)');
    expect(privacy).toContain('setRequestStatus(response)');
    expect(privacy).toContain('setLastRequest(response)');
  });

  it('keeps durable Facts out of Application Settings ownership', () => {
    expect(settings).not.toContain("id: 'personal-facts'");
    expect(settings).not.toContain("<PersonalFactsSettings />");
    expect(dashboard).toContain('import PersonalFactsSettings from "@/components/settings/PersonalFactsSettings";');
    expect(dashboard).toContain('personalFacts: (');
    expect(dashboard).toContain('<PersonalFactsSettings />');
    expect(facts).toContain('What KAREN remembers about you');
  });

  it('keeps notification local draft status synchronized with backend save outcomes', () => {
    expect(notifications).toContain('const [hasDraft, setHasDraft] = useState(false)');
    expect(notifications).toContain('setHasDraft(Boolean(draft))');
    expect(notifications).toContain('setHasDraft(true)');
    expect(notifications).toContain('setHasDraft(false)');
    expect(notifications).toContain("clearDraftSettings()");
    expect(notifications).toContain("apiClient.put<NotificationSettingsResponse>");
  });

  it('requires confirmation before deleting saved facts and hides unavailable history action', () => {
    expect(facts).toContain('factPendingDeletion');
    expect(facts).toContain('Delete saved fact?');
    expect(facts).toContain('Confirm deletion');
    expect(facts).toContain('onClick={() => setFactPendingDeletion(fact)}');
    expect(facts).not.toContain('Use History');
    expect(facts).toContain('await apiClient.delete');
  });

  it('keeps channel inventory read-only and gates consent writes through canonical scoped endpoints', () => {
    expect(settings).toContain("render: () => <ChannelsSettings />");
    expect(settings).toContain("id: 'channels'");
    expect(channels).toContain("'/api/channels/personal/connections'");
    expect(channels).toContain('parseInventory(response)');
    expect(channels).toContain('setInventory(null)');
    expect(channels).toContain('Not verified connected');
    expect(channels).toContain('historical, not a health check');
    expect(channels).toContain('PersonalChannelRiskConsent');
    expect(channels).toContain('apiClient.post<ConsentReceipt>(consentPath');
    expect(channels).toContain("apiClient.post<ConsentReceipt>(endpoint + '/revoke'");
    expect(channels).toContain('const fresh = await readConsent()');
    expect(channels).toContain('disabled={!checked || busy}');
    expect(channels).not.toContain('localStorage.setItem');
    expect(channels).not.toContain('sessionStorage.setItem');
    expect(channels).not.toContain('apiClient.delete');
  });

  it('uses the canonical backend and runtime inventory instead of fabricated options', () => {
    expect(models).toContain("apiClient.get<ModelSettingsResponse>('/api/settings/model', scope)");
    expect(models).toContain("normalizeModelSettingsResponse");
    expect(models).toContain("canSetWorkspaceDefault");
    expect(models).toContain("verifiedModels.some((model) => model.id === selectedModel)");
    expect(models).not.toContain("localStorage.setItem");
  });
});


describe('Expression shared settings boundary', () => {
  it('keeps the catalog and runtime modes on one authenticated Expression owner', () => {
    expect(expression).toContain('ExpressionSettingsMode = \'catalog\' | \'runtime\' | \'all\'');
    expect(expression).toContain('mode === \'catalog\'');
    expect(expression).toContain('mode !== \'runtime\'');
    expect(expression).toContain('mode !== \'catalog\'');
    expect(expression).toContain('<ExpressionRolePreferences principalScope={scope} inventory={modelSettings}');
    expect(expression).toContain('captureApiPrincipalScope(user.tenant_id, user.user_id)');
    expect(expression).toContain("apiClient.get<RuntimeSettingsResponse>('/api/settings/model', scope)");
    expect(expression).toContain("apiClient.get<ExpressionSettingsResponse>('/api/settings/model/expression', scope)");
    expect(expression).toContain('isCurrentApiPrincipalScope(scope)');
    expect(expression).toContain("{ redirect: 'error' }, scope");
  });

  it('takes write availability from the backend and does not offer phantom engine steps', () => {
    expect(expression).toContain('exprSettings?.can_manage_runtime === true');
    expect(expression).not.toContain('user?.roles');
    expect(expression).not.toContain('Emergency Static Endpoint');
    expect(expression).not.toContain('value="builtin"');
    expect(expression).toContain('registeredEngines.map');
    expect(expression).toContain('No additional fallback configured.');
  });

  it('does not promote an inspected engine on a provider/model edit', () => {
    expect(expression).toContain('{ engine_configs: engineConfigs }');
    expect(expression).toContain('{ fallback_order: newFallbackOrder }');
    expect(expression).toContain('{ active_engine: activeEngine }');
    expect(expression).toContain("preferred_provider: val, preferred_model: 'auto'");
    expect(expression).toContain('selectedProvider?.models || []');
    expect(expression).toContain('await loadData();');
  });
});
