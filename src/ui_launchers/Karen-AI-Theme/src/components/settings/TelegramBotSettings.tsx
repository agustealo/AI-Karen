'use client';

/**
 * Governed Telegram Bot operator setup and local lifecycle panel.
 *
 * The browser never stores bot tokens or webhook signing secrets, never accepts
 * raw credentials (only lowercase Identity Vault `vault://<uuid>` references),
 * and never implies live Telegram connectivity from local persistence flags.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Loader2,
  RefreshCw,
  Send,
  ShieldCheck,
} from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { ApiError, apiClient } from '@/lib/api';
import { useAuth } from '@/lib/useAuth';

const OPERATOR_ENDPOINT = '/api/channels/personal/operator/telegram/connections';
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const VAULT_HANDLE_PATTERN =
  /^vault:\/\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

type ConnectionState = {
  connection_id: string;
  connection_revision: number;
  enabled: boolean;
};

type WebhookInspection = {
  registered: boolean;
  path_matches: boolean;
  pending_update_count: number;
  provider_reported_error: boolean;
  endpoint_origin_verified: false;
};

type ReconciliationObservation = {
  claim_state: 'absent' | 'in_flight' | 'uncertain' | 'verified';
  claim_revision_matches: boolean;
  claim_expired: boolean;
  bot_identity_owner_verified: true;
  provider_url_matches: boolean;
  provider_webhook_registered: boolean;
  live_connected: false;
  claim_released: false;
  reconciliation_authorized: false;
};

type RecoveryVerification = {
  claim_verified: boolean;
  claim_released: false;
  bot_ownership_released: false;
  live_connected: false;
};

type InboxRecovery = {
  scheduled_count: number;
  execution_verified: false;
  provider_delivery_verified: false;
  live_connected: false;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function hasExactKeys(record: Record<string, unknown>, allowed: string[]): boolean {
  const keys = Object.keys(record);
  return keys.length === allowed.length && allowed.every((key) => key in record);
}

function isStrictIntInRange(value: unknown, min: number, max = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max;
}

function parseConnections(value: unknown): ConnectionState[] {
  if (!isRecord(value) || !hasExactKeys(value, ['connections'])) {
    throw new Error('Invalid Telegram operator inventory');
  }
  const raw = value.connections;
  if (!Array.isArray(raw) || raw.length > 50) {
    throw new Error('Invalid Telegram operator inventory');
  }
  const seen = new Set<string>();
  return raw.map((item) => {
    if (
      !isRecord(item) ||
      !hasExactKeys(item, ['connection_id', 'connection_revision', 'enabled']) ||
      typeof item.connection_id !== 'string' ||
      !UUID_PATTERN.test(item.connection_id) ||
      seen.has(item.connection_id) ||
      !isStrictIntInRange(item.connection_revision, 1) ||
      typeof item.enabled !== 'boolean'
    ) {
      throw new Error('Invalid Telegram connection entry');
    }
    seen.add(item.connection_id);
    return {
      connection_id: item.connection_id,
      connection_revision: item.connection_revision,
      enabled: item.enabled,
    };
  });
}

function parseProvisionResult(value: unknown): string {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['connection_id', 'installation_id', 'enabled', 'revision', 'operational']) ||
    typeof value.connection_id !== 'string' ||
    !UUID_PATTERN.test(value.connection_id) ||
    value.installation_id !== 'telegram-bot' ||
    value.enabled !== false ||
    value.revision !== 1 ||
    value.operational !== false
  ) {
    throw new Error('Unverified Telegram provision response');
  }
  return value.connection_id;
}

function parseActivationResult(value: unknown, expectedId: string, expectedRevision: number): number {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'connection_id',
      'installation_id',
      'enabled',
      'revision',
      'provider_identity_verified_at_activation',
      'webhook_registration_verified',
      'live_connected',
    ]) ||
    value.connection_id !== expectedId ||
    value.installation_id !== 'telegram-bot' ||
    value.enabled !== true ||
    !isStrictIntInRange(value.revision, 2) ||
    value.revision !== expectedRevision + 1 ||
    value.provider_identity_verified_at_activation !== true ||
    value.webhook_registration_verified !== false ||
    value.live_connected !== false
  ) {
    throw new Error('Unverified Telegram activation response');
  }
  return value.revision;
}

function parseDeactivationResult(value: unknown, expectedId: string, expectedRevision: number): number {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'connection_id',
      'installation_id',
      'enabled',
      'revision',
      'provider_unlink_verified',
      'credential_erasure_verified',
      'live_connected',
    ]) ||
    value.connection_id !== expectedId ||
    value.installation_id !== 'telegram-bot' ||
    value.enabled !== false ||
    !isStrictIntInRange(value.revision, 2) ||
    value.revision !== expectedRevision + 1 ||
    value.provider_unlink_verified !== false ||
    value.credential_erasure_verified !== false ||
    value.live_connected !== false
  ) {
    throw new Error('Unverified Telegram deactivation response');
  }
  return value.revision;
}

function parseWebhookRegistration(value: unknown): void {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['provider_registration_verified', 'live_connected']) ||
    value.provider_registration_verified !== true ||
    value.live_connected !== false
  ) {
    throw new Error('Unverified Telegram webhook registration response');
  }
}

function parseWebhookInspection(value: unknown): WebhookInspection {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'registered',
      'path_matches',
      'pending_update_count',
      'provider_reported_error',
      'endpoint_origin_verified',
    ]) ||
    typeof value.registered !== 'boolean' ||
    typeof value.path_matches !== 'boolean' ||
    !isStrictIntInRange(value.pending_update_count, 0, 1_000_000) ||
    typeof value.provider_reported_error !== 'boolean' ||
    value.endpoint_origin_verified !== false ||
    (!value.registered && value.path_matches)
  ) {
    throw new Error('Invalid Telegram webhook inspection response');
  }
  return {
    registered: value.registered,
    path_matches: value.path_matches,
    pending_update_count: value.pending_update_count,
    provider_reported_error: value.provider_reported_error,
    endpoint_origin_verified: false,
  };
}

function parseReconciliationObservation(value: unknown): ReconciliationObservation {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'claim_state',
      'claim_revision_matches',
      'claim_expired',
      'bot_identity_owner_verified',
      'provider_url_matches',
      'provider_webhook_registered',
      'live_connected',
      'claim_released',
      'reconciliation_authorized',
    ]) ||
    !['absent', 'in_flight', 'uncertain', 'verified'].includes(String(value.claim_state)) ||
    typeof value.claim_revision_matches !== 'boolean' ||
    typeof value.claim_expired !== 'boolean' ||
    value.bot_identity_owner_verified !== true ||
    typeof value.provider_url_matches !== 'boolean' ||
    typeof value.provider_webhook_registered !== 'boolean' ||
    value.live_connected !== false ||
    value.claim_released !== false ||
    value.reconciliation_authorized !== false
  ) {
    throw new Error('Invalid Telegram reconciliation observation');
  }
  return {
    claim_state: value.claim_state as ReconciliationObservation['claim_state'],
    claim_revision_matches: value.claim_revision_matches,
    claim_expired: value.claim_expired,
    bot_identity_owner_verified: true,
    provider_url_matches: value.provider_url_matches,
    provider_webhook_registered: value.provider_webhook_registered,
    live_connected: false,
    claim_released: false,
    reconciliation_authorized: false,
  };
}

function parseRecoveryVerification(value: unknown): RecoveryVerification {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'claim_verified',
      'claim_released',
      'bot_ownership_released',
      'live_connected',
    ]) ||
    typeof value.claim_verified !== 'boolean' ||
    value.claim_released !== false ||
    value.bot_ownership_released !== false ||
    value.live_connected !== false
  ) {
    throw new Error('Invalid Telegram recovery response');
  }
  return {
    claim_verified: value.claim_verified,
    claim_released: false,
    bot_ownership_released: false,
    live_connected: false,
  };
}

function parseInboxRecovery(value: unknown): InboxRecovery {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'scheduled_count',
      'execution_verified',
      'provider_delivery_verified',
      'live_connected',
    ]) ||
    !isStrictIntInRange(value.scheduled_count, 0, 100) ||
    value.execution_verified !== false ||
    value.provider_delivery_verified !== false ||
    value.live_connected !== false
  ) {
    throw new Error('Invalid Telegram inbox recovery response');
  }
  return {
    scheduled_count: value.scheduled_count,
    execution_verified: false,
    provider_delivery_verified: false,
    live_connected: false,
  };
}

function readableError(error: unknown, actionLabel = 'Telegram operation'): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return 'Sign in to manage Telegram Bot connections.';
    if (error.status === 403) {
      return `Your account or configuration is not authorized for ${actionLabel}.`;
    }
    if (error.status === 409) return 'Connection state changed. Refresh connections before retrying.';
    if (error.status === 422) return 'The Telegram bot account ID, Vault reference, or revision was rejected.';
    if (error.status === 503) return 'Telegram host service is unavailable. No change is verified.';
  }
  return 'Karen could not verify the Telegram operation. Refresh before retrying.';
}

function validateProvisionInputs(accountId: string, handle: string): string | null {
  const trimmedAccount = accountId.trim();
  const trimmedHandle = handle.trim();
  if (!trimmedAccount || trimmedAccount.length > 256 || /\s/.test(trimmedAccount)) {
    return 'Enter a non-empty Telegram Bot Account ID without spaces.';
  }
  if (trimmedAccount.includes(':')) {
    return 'Do not paste a raw BotFather token into Telegram Bot Account ID. Use the bot identifier (for example, numeric bot ID or handle) and reference secrets via Identity Vault.';
  }
  if (!VAULT_HANDLE_PATTERN.test(trimmedHandle)) {
    return 'Enter a canonical Identity Vault reference (vault://<lowercase-uuid>). Never paste a raw bot token or webhook secret.';
  }
  return null;
}

export default function TelegramBotSettings() {
  const { isAuthenticated, isLoading: authLoading, user } = useAuth();
  const principal = [
    String(user?.tenant_id ?? ''),
    String(user?.user_id ?? ''),
  ].join(':');
  const authenticated = isAuthenticated && !authLoading;
  const generation = useRef(0);

  const [connections, setConnections] = useState<ConnectionState[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [botAccountId, setBotAccountId] = useState('');
  const [credentialHandle, setCredentialHandle] = useState('');
  const [webhookByConn, setWebhookByConn] = useState<Record<string, WebhookInspection>>({});
  const [reconciliationByConn, setReconciliationByConn] = useState<
    Record<string, ReconciliationObservation>
  >({});

  const refresh = useCallback(async () => {
    const currentGen = generation.current;
    setConnections(null);
    setError(null);
    setLoading(true);
    try {
      const response = await apiClient.get<unknown>(OPERATOR_ENDPOINT);
      const verified = parseConnections(response);
      if (generation.current === currentGen) {
        setConnections(verified);
      }
    } catch (failure) {
      if (generation.current === currentGen) {
        setError(readableError(failure, 'Telegram inventory inspection'));
      }
    } finally {
      if (generation.current === currentGen) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    generation.current += 1;
    setConnections(null);
    setError(null);
    setNotice(null);
    setPendingAction(null);
    setBotAccountId('');
    setCredentialHandle('');
    setWebhookByConn({});
    setReconciliationByConn({});
    if (authenticated) {
      void refresh();
    }
    return () => {
      generation.current += 1;
    };
  }, [authenticated, principal, refresh]);

  const provisionConnection = async () => {
    if (!authenticated || pendingAction || loading) return;
    const validationError = validateProvisionInputs(botAccountId, credentialHandle);
    if (validationError) {
      setError(validationError);
      return;
    }
    const currentGen = generation.current;
    setPendingAction('provision');
    setError(null);
    setNotice(null);
    try {
      const response = await apiClient.post<unknown>(OPERATOR_ENDPOINT, {
        provider_account_id: botAccountId.trim(),
        credential_handle: credentialHandle.trim(),
      });
      const createdId = parseProvisionResult(response);
      if (generation.current !== currentGen) return;
      setBotAccountId('');
      setCredentialHandle('');
      setNotice(
        `Provisioned disabled connection ${createdId} (revision 1). Not operational or live connected yet.`,
      );
      await refresh();
    } catch (failure) {
      if (generation.current === currentGen) {
        setError(readableError(failure, 'Telegram provisioning'));
      }
    } finally {
      if (generation.current === currentGen) {
        setPendingAction(null);
      }
    }
  };

  const runConnectionMutation = async (
    action: 'activate' | 'deactivate' | 'webhook' | 'verify-claim' | 'recover-inbox',
    connection: ConnectionState,
  ) => {
    if (!authenticated || pendingAction || loading) return;
    const currentGen = generation.current;
    const actionKey = `${connection.connection_id}:${action}`;
    setPendingAction(actionKey);
    setError(null);
    setNotice(null);
    try {
      if (action === 'activate') {
        const res = await apiClient.post<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/activate`,
          { expected_revision: connection.connection_revision },
        );
        const rev = parseActivationResult(
          res,
          connection.connection_id,
          connection.connection_revision,
        );
        if (generation.current !== currentGen) return;
        setNotice(
          `Telegram bot identity checked (getMe) and connection enabled locally at revision ${rev}. Webhook registration and live messaging remain unverified.`,
        );
        await refresh();
      } else if (action === 'deactivate') {
        const res = await apiClient.post<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/deactivate`,
          { expected_revision: connection.connection_revision },
        );
        const rev = parseDeactivationResult(
          res,
          connection.connection_id,
          connection.connection_revision,
        );
        if (generation.current !== currentGen) return;
        setNotice(
          `Connection disabled locally at revision ${rev}. External Telegram webhook removal and credential erasure are not verified.`,
        );
        await refresh();
      } else if (action === 'webhook') {
        const res = await apiClient.post<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/webhook`,
          { expected_revision: connection.connection_revision },
        );
        parseWebhookRegistration(res);
        if (generation.current !== currentGen) return;
        setNotice(
          'Telegram webhook registration accepted for configured KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN. End-to-end live chat remains unverified.',
        );
      } else if (action === 'verify-claim') {
        const res = await apiClient.post<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/reconciliation/verify`,
          { expected_revision: connection.connection_revision },
        );
        const recovery = parseRecoveryVerification(res);
        if (generation.current !== currentGen) return;
        setNotice(
          recovery.claim_verified
            ? 'Uncertain webhook claim verified against provider read-back (bot ownership not released; live_connected: false).'
            : 'Expired webhook claim quarantined in Karen ledger (claim_released: false; bot ownership not released).',
        );
      } else {
        const res = await apiClient.post<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/inbox/recover`,
          { expected_revision: connection.connection_revision, limit: 100 },
        );
        const inbox = parseInboxRecovery(res);
        if (generation.current !== currentGen) return;
        setNotice(
          `Scheduled ${inbox.scheduled_count} durable inbound item(s) for recovery. Execution and provider delivery remain unverified here.`,
        );
      }
    } catch (failure) {
      if (generation.current === currentGen) {
        if (action === 'activate' || action === 'deactivate') {
          setConnections(null);
        }
        setError(readableError(failure, `Telegram ${action}`));
      }
    } finally {
      if (generation.current === currentGen) {
        setPendingAction(null);
      }
    }
  };

  const inspectConnection = async (
    kind: 'webhook' | 'reconciliation',
    connection: ConnectionState,
  ) => {
    if (!authenticated || pendingAction || loading) return;
    const currentGen = generation.current;
    const actionKey = `${connection.connection_id}:${kind}`;
    setPendingAction(actionKey);
    setError(null);
    setNotice(null);
    try {
      if (kind === 'webhook') {
        const res = await apiClient.get<unknown>(
          `/api/channels/personal/connections/${connection.connection_id}/telegram-webhook`,
        );
        const parsed = parseWebhookInspection(res);
        if (generation.current === currentGen) {
          setWebhookByConn((prev) => ({
            ...prev,
            [connection.connection_id]: parsed,
          }));
        }
      } else {
        const res = await apiClient.get<unknown>(
          `${OPERATOR_ENDPOINT}/${connection.connection_id}/reconciliation?expected_revision=${connection.connection_revision}`,
        );
        const parsed = parseReconciliationObservation(res);
        if (generation.current === currentGen) {
          setReconciliationByConn((prev) => ({
            ...prev,
            [connection.connection_id]: parsed,
          }));
        }
      }
    } catch (failure) {
      if (generation.current === currentGen) {
        setError(readableError(failure, `Telegram ${kind} inspection`));
      }
    } finally {
      if (generation.current === currentGen) {
        setPendingAction(null);
      }
    }
  };

  const isDisabledFormValid =
    authenticated &&
    !loading &&
    !pendingAction &&
    validateProvisionInputs(botAccountId, credentialHandle) === null;

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Send aria-hidden="true" className="h-5 w-5" />
            Telegram Bot operator setup
          </CardTitle>
          <CardDescription>
            Official Bot API text transport governed by ChannelHost. Credentials stay
            inside Karen Identity Vault; provisioning and local activation never claim
            a live webhook or user chat session until separately verified.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground space-y-1">
            <p className="font-semibold text-foreground">Governed setup sequence</p>
            <ol className="list-decimal pl-4 space-y-1">
              <li>Create your bot via @BotFather and generate a webhook signing token.</li>
              <li>
                Store a single tenant-scoped bundle in Identity Vault with keys{' '}
                <code>bot_token</code> and <code>webhook_secret</code> to obtain a{' '}
                <code>vault://&lt;lowercase-uuid&gt;</code> reference.
              </li>
              <li>Provision the disabled bot connection below, then Activate it (runs read-only <code>getMe</code>).</li>
              <li>
                Set <code>KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN</code> to your HTTPS ingress origin and click{' '}
                <strong>Register webhook</strong>.
              </li>
              <li>
                Have each Karen user link their Telegram identity under{' '}
                <strong>Settings &rarr; Personal &rarr; Channels</strong> using a single-use <code>/link &lt;token&gt;</code> command.
              </li>
            </ol>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="telegram-bot-account-id">Telegram Bot Account ID</Label>
              <Input
                id="telegram-bot-account-id"
                value={botAccountId}
                onChange={(event) => setBotAccountId(event.target.value)}
                autoComplete="off"
                spellCheck={false}
                placeholder="Bot numeric ID or @username (not bot token)"
                maxLength={256}
                disabled={!authenticated || Boolean(pendingAction)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="telegram-bot-vault-handle">
                Identity Vault Credential Reference
              </Label>
              <Input
                id="telegram-bot-vault-handle"
                value={credentialHandle}
                onChange={(event) => setCredentialHandle(event.target.value)}
                autoComplete="off"
                spellCheck={false}
                placeholder="vault://xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
                maxLength={256}
                disabled={!authenticated || Boolean(pendingAction)}
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            Only a canonical <code>vault://&lt;lowercase-uuid&gt;</code> bundle handle is
            accepted. Never enter raw BotFather tokens or webhook secrets in this form.
          </p>
          <Button
            type="button"
            disabled={!isDisabledFormValid}
            onClick={() => {
              void provisionConnection();
            }}
          >
            {pendingAction === 'provision' && (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
            )}
            Provision disabled bot
          </Button>
        </CardContent>
      </Card>

      {!authenticated && !authLoading && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Sign-in required</AlertTitle>
          <AlertDescription>
            Sign in with an authorized operator account to manage Telegram Bot connections.
          </AlertDescription>
        </Alert>
      )}

      {error && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Operation not verified</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}

      {notice && (
        <Alert role="status">
          <ShieldCheck className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Backend response confirmed</AlertTitle>
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      )}

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3">
            <div>
              <CardTitle>Tenant Telegram connections</CardTitle>
              <CardDescription>
                Persisted Karen host state only; not proof of live Telegram Bot API delivery.
              </CardDescription>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={!authenticated || loading || Boolean(pendingAction)}
              onClick={() => {
                void refresh();
              }}
              aria-label="Refresh Telegram connections"
            >
              <RefreshCw aria-hidden="true" className="mr-2 h-4 w-4" />
              Refresh connections
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {(loading || authLoading) && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              Checking Telegram connection inventory
            </p>
          )}
          {!loading && !authLoading && connections?.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No Telegram Bot connections found for this tenant.
            </p>
          )}
          {connections?.map((connection) => {
            const webhook = webhookByConn[connection.connection_id];
            const reconciliation = reconciliationByConn[connection.connection_id];
            return (
              <div key={connection.connection_id} className="rounded-lg border p-4 space-y-3">
                <div>
                  <p className="break-all font-mono text-xs">{connection.connection_id}</p>
                  <p className="mt-1 text-sm font-medium">
                    {connection.enabled
                      ? 'Enabled locally (live webhook & delivery unverified)'
                      : 'Disabled locally'}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    Revision {connection.connection_revision}. Credentials remain isolated in Vault.
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {!connection.enabled ? (
                    <Button
                      type="button"
                      disabled={!authenticated || Boolean(pendingAction) || loading}
                      onClick={() => {
                        void runConnectionMutation('activate', connection);
                      }}
                    >
                      {pendingAction === `${connection.connection_id}:activate` && (
                        <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
                      )}
                      Activate connection
                    </Button>
                  ) : (
                    <>
                      <Button
                        type="button"
                        variant="destructive"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void runConnectionMutation('deactivate', connection);
                        }}
                      >
                        {pendingAction === `${connection.connection_id}:deactivate` && (
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
                        )}
                        Deactivate connection
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void runConnectionMutation('webhook', connection);
                        }}
                      >
                        {pendingAction === `${connection.connection_id}:webhook` && (
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
                        )}
                        Register webhook
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void inspectConnection('webhook', connection);
                        }}
                      >
                        {pendingAction === `${connection.connection_id}:webhook` && (
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
                        )}
                        Inspect webhook
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void inspectConnection('reconciliation', connection);
                        }}
                      >
                        Inspect reconciliation
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void runConnectionMutation('verify-claim', connection);
                        }}
                      >
                        Verify / quarantine claim
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={!authenticated || Boolean(pendingAction) || loading}
                        onClick={() => {
                          void runConnectionMutation('recover-inbox', connection);
                        }}
                      >
                        Recover inbox
                      </Button>
                    </>
                  )}
                </div>

                {webhook && (
                  <div
                    role="region"
                    aria-label="Telegram webhook observation"
                    className="rounded-md border border-border/60 bg-muted/20 p-3 text-xs space-y-1"
                  >
                    <p className="font-semibold">Provider webhook observation (unverified origin)</p>
                    <p>
                      Registered: {webhook.registered ? 'Yes' : 'No'} | Tenant route path matches:{' '}
                      {webhook.path_matches ? 'Yes' : 'No'}
                    </p>
                    <p>
                      Pending updates: {webhook.pending_update_count} | Provider error flag:{' '}
                      {webhook.provider_reported_error ? 'Reported' : 'None reported'}
                    </p>
                  </div>
                )}

                {reconciliation && (
                  <div
                    role="region"
                    aria-label="Telegram reconciliation observation"
                    className="rounded-md border border-border/60 bg-muted/20 p-3 text-xs space-y-1"
                  >
                    <p className="font-semibold">Reconciliation evidence</p>
                    <p>
                      Claim state: <strong>{reconciliation.claim_state}</strong> | Revision matches:{' '}
                      {reconciliation.claim_revision_matches ? 'Yes' : 'No'} | Expired:{' '}
                      {reconciliation.claim_expired ? 'Yes' : 'No'}
                    </p>
                    <p>
                      Provider webhook registered:{' '}
                      {reconciliation.provider_webhook_registered ? 'Yes' : 'No'} | URL matches:{' '}
                      {reconciliation.provider_url_matches ? 'Yes' : 'No'} | Live connected: No
                    </p>
                  </div>
                )}
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}
