"use client";

import { useCallback, useEffect, useRef, useState } from 'react';
import { apiClient, ApiError, captureApiPrincipalScope, isCurrentApiPrincipalScope } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import type { RuntimeProviderDetails } from '@/lib/model-runtime-inventory';

const ENDPOINT = '/api/settings/model/credentials';
const PAGE_SIZE = 50;

type CredentialReceipt = {
  id: string;
  provider: string;
  status: string;
  masked_hint?: string | null;
  chat_consent_enabled?: boolean;
  chat_consent_model_id?: string | null;
  runtime_authorized: boolean;
};

function validModelId(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/.test(value) &&
    value.toLowerCase() !== 'auto';
}

type Discovery = { credentialId: string; provider: string; models: string[] };

function isReceipt(value: unknown): value is CredentialReceipt {
  if (!value || typeof value !== 'object') return false;
  const row = value as Partial<CredentialReceipt>;
  return typeof row.id === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(row.id) &&
    typeof row.provider === 'string' && row.provider.length > 0 && row.provider.length <= 64 &&
    typeof row.status === 'string' &&
    ['active', 'refresh_required', 'expired', 'revoked', 'invalid', 'rotating'].includes(row.status) &&
    typeof row.runtime_authorized === 'boolean' &&
    (row.chat_consent_enabled === undefined || typeof row.chat_consent_enabled === 'boolean') &&
    (row.chat_consent_model_id === undefined || row.chat_consent_model_id === null ||
      (typeof row.chat_consent_model_id === 'string' && row.chat_consent_model_id.length <= 255 &&
        row.chat_consent_model_id.trim() === row.chat_consent_model_id &&
        Array.from(row.chat_consent_model_id).every(ch => ch.charCodeAt(0) >= 32 && ch.charCodeAt(0) !== 127))) &&
    (row.chat_consent_enabled !== true || Boolean(row.chat_consent_model_id));
}

/** Credential storage and consent. The backend owns eligibility and execution authorization. */
export default function PersonalModelCredentials({
  tenantId, userId, provider,
}: {
  tenantId: string;
  userId: string;
  provider: RuntimeProviderDetails | null;
}) {
  const [rows, setRows] = useState<CredentialReceipt[] | null>(null);
  const [offset, setOffset] = useState(0);
  // An exact owner-scoped readback keeps the newly created key reachable
  // even when it is outside the current page. Never append to page length.
  const [pinned, setPinned] = useState<CredentialReceipt | null>(null);
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [discovery, setDiscovery] = useState<Discovery | null>(null);
  const [selectedModel, setSelectedModel] = useState('');
  const pending = useRef(false);
  const generation = useRef(0);
  const scopeRef = useRef<ReturnType<typeof captureApiPrincipalScope>>(null);

  const current = useCallback((revision: number) => (
    generation.current === revision && scopeRef.current !== null &&
    isCurrentApiPrincipalScope(scopeRef.current)
  ), []);

  const read = useCallback(async (page: number, revision: number, focus: Discovery | null = null) => {
    const scope = scopeRef.current;
    if (!scope || !current(revision)) throw new Error('Scope changed');
    const result = await apiClient.get<{
      credentials: unknown; limit: number; offset: number;
    }>(ENDPOINT + '?limit=' + PAGE_SIZE + '&offset=' + page, scope);
    if (!current(revision)) return;
    if (!result || !Array.isArray(result.credentials) ||
      result.credentials.length > PAGE_SIZE || !result.credentials.every(isReceipt) ||
      result.offset !== page || result.limit !== PAGE_SIZE) {
      throw new Error('Invalid credential list receipt');
    }
    let exact: CredentialReceipt | null = null;
    if (focus && !result.credentials.some(row => row.id === focus.credentialId)) {
      const receipt = await apiClient.get<unknown>(ENDPOINT + '/' + focus.credentialId, scope);
      if (!current(revision)) return;
      if (!isReceipt(receipt) || receipt.id !== focus.credentialId || receipt.provider !== focus.provider) {
        throw new Error('Invalid focused credential receipt');
      }
      exact = receipt;
    }
    setPinned(exact);
    setRows(result.credentials);
    setOffset(page);
  }, [current]);

  const finish = useCallback((revision: number) => {
    if (generation.current !== revision) return;
    if (!current(revision)) {
      setRows(null);
      setPinned(null);
      setKey('');
      setNotice('');
      setDiscovery(null);
      setSelectedModel('');
      setConfirmDelete(null);
      setError('Authentication changed. Refresh personal credentials before making changes.');
    }
    pending.current = false;
    setBusy(false);
  }, [current]);

  const refresh = useCallback(async (page: number, focus: Discovery | null = null) => {
    if (pending.current) return;
    // Explicit refresh may recover a new session for the same mounted owner.
    if (!scopeRef.current || !isCurrentApiPrincipalScope(scopeRef.current)) {
      scopeRef.current = captureApiPrincipalScope(tenantId, userId);
      setRows(null);
      setKey('');
      setNotice('');
      focus = null;
      setPinned(null);
      setDiscovery(null);
      setSelectedModel('');
      page = 0;
    }
    if (!scopeRef.current) {
      setError('An active authenticated session is required.');
      return;
    }
    pending.current = true;
    const revision = generation.current;
    setBusy(true);
    setError('');
    setConfirmDelete(null);
    if (!focus) {
      setPinned(null);
      setDiscovery(null);
      setSelectedModel('');
    }
    try {
      await read(page, revision, focus);
    } catch {
      if (current(revision)) {
        setRows(null);
        setPinned(null);
        setError('Personal credentials could not be loaded. Refresh before making changes.');
      }
    } finally {
      finish(revision);
    }
  }, [current, finish, read, tenantId, userId]);

  useEffect(() => {
    const revision = ++generation.current;
    scopeRef.current = captureApiPrincipalScope(tenantId, userId);
    pending.current = false;
    setBusy(false);
    setRows(null);
    setPinned(null);
    setKey('');
    setNotice('');
    setDiscovery(null);
    setSelectedModel('');
    setError('');
    if (scopeRef.current) void refresh(0);
    else setError('An active authenticated session is required.');
    return () => {
      if (generation.current === revision) {
        generation.current++;
        scopeRef.current = null;
        pending.current = false;
      }
    };
  }, [tenantId, userId, refresh]);

  // This is a presentation hint, not provisioning or execution permission.
  const eligible = Boolean(provider?.enabled === true && provider.chat_enabled === true &&
    provider.id !== 'hermes_proxy' &&
    provider.authentication_type === 'api_key' &&
    ['external', 'hybrid'].includes(provider.provider_type || ''));

  const mutate = async (operation: 'save' | 'revoke' | 'delete' | 'consent' | 'optout', row?: CredentialReceipt) => {
    const scope = scopeRef.current;
    const revision = generation.current;
    if (pending.current || rows === null) return;
    if (!scope || !current(revision)) {
      finish(revision);
      return;
    }
    if (operation === 'save' && (!eligible || !provider || !key || key !== key.trim())) return;
    if (operation !== 'save' && (!row || (
      !rows.some(item => item.id === row.id) && pinned?.id !== row.id
    ))) return;
    if (operation === 'delete' && confirmDelete !== row?.id) return;
    if (operation === 'consent' && (
      !row || row.status !== 'active' || !eligible || row.provider !== provider?.id ||
      discovery?.credentialId !== row.id || discovery.provider !== row.provider ||
      !discovery.models.includes(selectedModel)
    )) return;
    if (operation === 'optout' && row?.chat_consent_enabled !== true) return;
    pending.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    setConfirmDelete(null);
    let focus = operation === 'consent' || operation === 'optout' ? discovery : null;
    if (operation !== 'consent' && operation !== 'optout') {
      setPinned(null);
      setDiscovery(null);
      setSelectedModel('');
    }
    const submittedKey = key;
    setKey('');
    try {
      if (operation === 'save' && provider) {
        const result = await apiClient.post<unknown>(ENDPOINT, {
          provider: provider.id, api_key: submittedKey,
        }, { redirect: 'error' }, scope);
        if (!current(revision)) return;
        if (!isReceipt(result) || result.provider !== provider.id || result.status !== 'active') {
          throw new Error('Unconfirmed storage receipt');
        }
        const observed = (result as CredentialReceipt & { discovered_model_ids?: unknown }).discovered_model_ids;
        const models = Array.isArray(observed) && observed.length <= 200 && observed.every(validModelId) &&
          observed.every(model => !model.includes(submittedKey)) ? [...new Set(observed)] : [];
        focus = { credentialId: result.id, provider: result.provider, models };
        setDiscovery(focus);
        setNotice('Personal credential saved. Save model consent, then check Personal connections in chat for eligibility.');
      } else if ((operation === 'consent' || operation === 'optout') && row) {
        const enabled = operation === 'consent';
        const model = enabled ? selectedModel : null;
        const result = await apiClient.post<{
          credential_id: string; consent_enabled: boolean; model_id: string | null; runtime_authorized: boolean;
        }>(ENDPOINT + '/' + row.id + '/chat-consent', {
          enabled, model_id: model,
        }, { redirect: 'error' }, scope);
        if (!current(revision)) return;
        if (result?.credential_id !== row.id || result.consent_enabled !== enabled ||
          result.model_id !== model || result.runtime_authorized !== false) {
          throw new Error('Unconfirmed consent receipt');
        }
        setNotice(enabled
          ? 'Model consent saved. This is not proof of available chat execution.'
          : 'Personal chat consent withdrawn.');
      } else if (operation === 'revoke' && row) {
        const result = await apiClient.post<{ locally_revoked: boolean }>(
          ENDPOINT + '/' + row.id + '/revoke', undefined, { redirect: 'error' }, scope,
        );
        if (!current(revision)) return;
        if (result?.locally_revoked !== true) throw new Error('Unconfirmed revocation');
        setNotice('Credential revoked in Karen. Revoke it with the provider separately if needed.');
      } else if (operation === 'delete' && row) {
        const result = await apiClient.delete<{ locally_deleted: boolean }>(
          ENDPOINT + '/' + row.id, undefined, { redirect: 'error' }, scope,
        );
        if (!current(revision)) return;
        if (result?.locally_deleted !== true) throw new Error('Unconfirmed deletion');
        setNotice('Credential deleted from Karen. Provider-side revocation is not verified.');
      }
    } catch (failure) {
      if (current(revision)) {
        // Never display raw server errors: validation payloads may contain key material.
        setError(operation === 'save' && failure instanceof ApiError && failure.status === 409
          ? 'Personal credential storage is not available for this provider in your workspace. Ask a workspace administrator to check provisioning.'
          : operation === 'save' && failure instanceof ApiError && failure.status === 422
            ? 'The provider did not verify the credential. Check the key and provider.'
            : 'The change could not be confirmed. Review the refreshed credential list before retrying.');
      }
    } finally {
      if (current(revision)) {
        try {
          await read(operation === 'consent' || operation === 'optout' ? offset : 0, revision, focus);
        } catch {
          if (current(revision)) {
            setRows(null);
            setPinned(null);
            setError('Credential list could not be refreshed. Refresh before making another change.');
          }
        } finally {
          finish(revision);
        }
      } else {
        finish(revision);
      }
    }
  };

  const visibleRows = rows && pinned && !rows.some(row => row.id === pinned.id)
    ? [pinned, ...rows] : rows;

  return (
    <section aria-label="Personal provider credentials" className="space-y-4 rounded-xl border border-border/60 p-4">
      <div>
        <h3 className="font-semibold">My provider credentials</h3>
        <p className="text-sm text-muted-foreground">
          Private API keys belong to your account, not the workspace connection below.
          Saving a key verifies and stores it. Consent does not authorize execution; Karen checks eligibility in Personal connections and permission again when you send.
        </p>
      </div>
      {eligible && provider ? (
        <div className="space-y-2">
          <Label htmlFor="personal-model-api-key">Personal {provider.display_name} API key</Label>
          <Input id="personal-model-api-key" type="password" autoComplete="off" maxLength={4096}
            value={key} onChange={event => setKey(event.target.value)} disabled={busy || rows === null} />
          <Button type="button" disabled={busy || rows === null || !key || key !== key.trim()}
            onClick={() => void mutate('save')}>Verify and save personal key</Button>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          {provider?.id === 'hermes_proxy'
            ? 'Hermes uses the administrator-managed subscription proxy connection; personal upstream keys cannot be stored here.'
            : 'Select an enabled API-key provider to add a personal credential.'}
        </p>
      )}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {notice && <p role="status" className="text-sm">{notice}</p>}
      <Button type="button" variant="outline" disabled={busy}
        onClick={() => void refresh(offset)}>Refresh personal credentials</Button>
      {busy && <p role="status" className="text-sm text-muted-foreground">Checking personal credentials…</p>}
      {visibleRows?.length === 0 && <p className="text-sm">No personal credentials on this page.</p>}
      {visibleRows?.map(row => (
        <div key={row.id} className="space-y-2 border-t pt-3">
          {pinned?.id === row.id && <p className="text-xs text-muted-foreground">Newly saved credential (outside this page)</p>}
          <p className="text-sm font-medium">{row.provider} · {row.status}
            {typeof row.masked_hint === 'string' && row.masked_hint.startsWith('••••') && row.masked_hint.length <= 8 && row.masked_hint.length > 4 &&
              Array.from(row.masked_hint.slice(4)).every(ch => ch.charCodeAt(0) >= 32 && ch.charCodeAt(0) !== 127) ? ' · ' + row.masked_hint : ''}
          </p>
          <p className="text-xs text-muted-foreground">Stored credential, not a verified chat connection.</p>
          <p className="text-sm">
            {row.chat_consent_enabled === true ? 'Saved model consent: ' + row.chat_consent_model_id : 'No personal chat consent saved.'}
          </p>
          {row.status === 'active' && eligible && row.provider === provider?.id &&
            discovery?.credentialId === row.id && discovery.provider === row.provider && discovery.models.length > 0 && (
            <div className="space-y-2">
              <Label htmlFor={'personal-model-choice-' + row.id}>Model reported during key verification</Label>
              <select id={'personal-model-choice-' + row.id} className="w-full rounded-md border bg-background p-2 text-sm"
                value={selectedModel} disabled={busy} onChange={event => setSelectedModel(event.target.value)}>
                <option value="">Select a model</option>
                {discovery.models.map(model => <option key={model} value={model}>{model}</option>)}
              </select>
              <p className="text-xs text-muted-foreground">
                This is a limited, one-time listing from your submitted key, not verified chat compatibility.
                Personal chat may send messages to this provider and incur charges when execution is authorized.
              </p>
              <Button type="button" variant="outline" disabled={busy || !discovery.models.includes(selectedModel)}
                onClick={() => void mutate('consent', row)}>Save model consent</Button>
            </div>
          )}
          {row.status === 'active' && !(discovery?.credentialId === row.id && discovery.provider === row.provider && discovery.models.length > 0) &&
            <p className="text-xs text-muted-foreground">No current personal model listing. Discovery for saved keys is not yet available.</p>}
          <div className="flex flex-wrap gap-2">
            {row.chat_consent_enabled === true && <Button type="button" variant="outline" size="sm"
              disabled={busy} onClick={() => void mutate('optout', row)}>Withdraw chat consent</Button>}
            {row.status !== 'revoked' && <Button type="button" variant="outline" size="sm"
              disabled={busy} onClick={() => void mutate('revoke', row)}>Revoke in Karen</Button>}
            {confirmDelete === row.id ? <>
              <Button type="button" variant="destructive" size="sm" disabled={busy}
                onClick={() => void mutate('delete', row)}>Confirm delete</Button>
              <Button type="button" variant="outline" size="sm" disabled={busy}
                onClick={() => setConfirmDelete(null)}>Cancel</Button>
            </> : <Button type="button" variant="outline" size="sm" disabled={busy}
              onClick={() => setConfirmDelete(row.id)}>Delete saved key</Button>}
          </div>
        </div>
      ))}
      {rows && <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" disabled={busy || offset === 0}
          onClick={() => void refresh(Math.max(0, offset - PAGE_SIZE), discovery)}>Previous</Button>
        <Button type="button" variant="outline" size="sm" disabled={busy || rows.length !== PAGE_SIZE}
          onClick={() => void refresh(offset + PAGE_SIZE, discovery)}>Next</Button>
      </div>}
    </section>
  );
}
