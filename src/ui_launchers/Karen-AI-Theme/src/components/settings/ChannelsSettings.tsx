'use client';

/**
 * KOC-05: backend-owned personal channel inventory and governed self-link.
 *
 * Only the canonical ChannelHost may report an assigned connection or its
 * evidence status. Personal channel inventory remains read-only; the separate
 * WhatsApp Cloud self-link control can request a host-issued one-time proof.
 * Neither action initiates personal Linked Devices pairing, infers provider
 * health, manufactures a QR, or treats stored events as a live session.
 */

import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, Loader2, RefreshCw, ShieldAlert } from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { apiClient, ApiError } from '@/lib/api';
import { useAuth } from '@/lib/useAuth';
import WhatsAppCloudSelfLink from './WhatsAppCloudSelfLink';

type PersonalChannel = {
  connection_id: string;
  installation_id: string;
  provider_id: string | null;
  active_consent_provider_ids: string[];
  availability: 'configured' | 'unavailable';
  last_observed_phase: string | null;
  live_connected: boolean;
  qr_available: boolean;
  provider_unlinked: boolean;
};

type ChannelInventoryResponse = {
  connections: PersonalChannel[];
};

// The backend currently admits historical pairing phases, not a live
// provider probe or a QR. These are the only stored reducer states.
const PERSONAL_PAIRING_PHASES = new Set([
  'ready', 'qr_available', 'connected',
  'disconnect_pending', 'disconnected', 'unknown',
]);

function isPersonalChannel(value: unknown): value is PersonalChannel {
  if (!value || typeof value !== 'object') {
    return false;
  }
  const record = value as Record<string, unknown>;
  return (
    typeof record.connection_id === 'string' &&
    typeof record.installation_id === 'string' &&
    (record.provider_id === null || typeof record.provider_id === 'string') &&
    Array.isArray(record.active_consent_provider_ids) &&
    record.active_consent_provider_ids.length <= 16 &&
    record.active_consent_provider_ids.every(
      (provider): provider is string =>
        typeof provider === 'string' &&
        provider.trim().length > 0 &&
        provider.length <= 128,
    ) &&
    new Set(record.active_consent_provider_ids).size === record.active_consent_provider_ids.length &&
    (record.availability === 'configured' || record.availability === 'unavailable') &&
    (record.last_observed_phase === null || (
      typeof record.last_observed_phase === 'string' &&
      PERSONAL_PAIRING_PHASES.has(record.last_observed_phase)
    )) &&
    record.live_connected === false &&
    record.qr_available === false &&
    typeof record.provider_unlinked === 'boolean' &&
    (record.provider_unlinked === false || (
      record.availability === 'configured' &&
      record.last_observed_phase === 'disconnected'
    ))
  );
}

function parseInventory(value: unknown): PersonalChannel[] {
  if (!value || typeof value !== 'object') {
    throw new Error('Channel inventory was not returned by Karen.');
  }
  const response = value as Partial<ChannelInventoryResponse>;
  if (!Array.isArray(response.connections) || !response.connections.every(isPersonalChannel)) {
    throw new Error('Channel inventory response is incomplete.');
  }
  return response.connections;
}

function readableFailure(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 401:
        return 'Sign in to view your assigned channel connections.';
      case 403:
        return 'Karen did not authorize access to your channel connections.';
      case 503:
        return 'The Channels service is unavailable. No connection status has been verified.';
      default:
        return 'Karen could not verify your channel connections.';
    }
  }
  return 'Karen could not verify your channel connections.';
}


type TelegramWebhookObservation = {
  registered: boolean;
  path_matches: boolean;
  pending_update_count: number;
  provider_reported_error: boolean;
  endpoint_origin_verified: false;
};

function parseTelegramWebhookObservation(value: unknown): TelegramWebhookObservation {
  if (!value || typeof value !== 'object') {
    throw new Error('Telegram webhook evidence is unavailable.');
  }
  const result = value as Record<string, unknown>;
  if (
    typeof result.registered !== 'boolean' ||
    typeof result.path_matches !== 'boolean' ||
    typeof result.provider_reported_error !== 'boolean' ||
    result.endpoint_origin_verified !== false ||
    typeof result.pending_update_count !== 'number' ||
    !Number.isInteger(result.pending_update_count) ||
    result.pending_update_count < 0 ||
    result.pending_update_count > 1_000_000 ||
    (!result.registered && result.path_matches) ||
    Object.keys(result).some((key) => ![
      'registered', 'path_matches', 'pending_update_count',
      'provider_reported_error', 'endpoint_origin_verified',
    ].includes(key))
  ) {
    throw new Error('Karen returned invalid Telegram webhook evidence.');
  }
  return {
    registered: result.registered as boolean,
    path_matches: result.path_matches as boolean,
    pending_update_count: result.pending_update_count as number,
    provider_reported_error: result.provider_reported_error as boolean,
    endpoint_origin_verified: false,
  };
}

function TelegramWebhookInspection({ connectionId }: { connectionId: string }) {
  const [observation, setObservation] = useState<TelegramWebhookObservation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const inspect = useCallback(async () => {
    if (loading) return;
    setLoading(true);
    setError(null);
    setObservation(null);
    try {
      const response = await apiClient.get<unknown>(
        '/api/channels/personal/connections/' +
          encodeURIComponent(connectionId) + '/telegram-webhook',
      );
      setObservation(parseTelegramWebhookObservation(response));
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 403
        ? 'Telegram inspection is not authorized for this account or connection.'
        : 'Telegram webhook status could not be verified. No connection claim is available.');
    } finally {
      setLoading(false);
    }
  }, [connectionId, loading]);

  return (
    <section className="space-y-2 border-t border-border/50 pt-3" aria-label="Telegram webhook diagnostics">
      <p className="text-xs text-muted-foreground">
        Provider-reported webhook metadata only. This cannot prove incoming messages,
        webhook origin, or a working conversation.
      </p>
      <Button type="button" size="sm" variant="outline" onClick={() => void inspect()}
        disabled={loading} aria-label="Inspect Telegram webhook">
        {loading ? 'Inspecting Telegram...' : 'Inspect Telegram webhook'}
      </Button>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      {observation && (
        <div role="status" className="space-y-1 text-xs">
          <p>Telegram webhook: {observation.registered ? 'Registered (provider reported)' : 'Not registered'}</p>
          <p>Connection path: {observation.path_matches ? 'Matches tenant connection path' : 'Not verified for this connection'}</p>
          <p>Pending provider updates: {observation.pending_update_count}</p>
          <p>Provider delivery error: {observation.provider_reported_error ? 'Reported' : 'Not reported in this response'}</p>
          <p>Endpoint origin: Not verified</p>
          <p className="font-medium">End-to-end Telegram connectivity: Not verified</p>
        </div>
      )}
    </section>
  );
}

type TelegramReadinessEvidence = {
  host_enabled: boolean;
  installation_available: boolean;
  connection_enabled: boolean;
  connection_revision: number;
  credential_reference_recorded: boolean;
  bot_ownership_recorded: boolean;
  registration_claim_state: 'absent' | 'in_flight' | 'uncertain' | 'verified';
  registration_claim_revision_matches: boolean;
  registration_claim_expired: boolean;
  ingress_mode: 'none' | 'webhook' | 'polling';
  linked_identity_count: number;
  round_trip_observed: boolean;
  round_trip_evidence: {
    correlation_id: string | null;
    inbound_status: string | null;
    outbound_status: string | null;
    provider_send_receipt: boolean;
  };
  connected: boolean;
  evidence_basis: 'host_persisted_lineage_only';
  provider_live_verified: false;
};

const TELEGRAM_READINESS_KEYS = [
  'host_enabled', 'installation_available', 'connection_enabled',
  'connection_revision', 'credential_reference_recorded',
  'bot_ownership_recorded', 'registration_claim_state',
  'registration_claim_revision_matches', 'registration_claim_expired',
  'ingress_mode', 'linked_identity_count', 'round_trip_observed',
  'round_trip_evidence', 'connected', 'evidence_basis',
  'provider_live_verified',
] as const;

const TELEGRAM_CLAIM_STATES = ['absent', 'in_flight', 'uncertain', 'verified'] as const;
const TELEGRAM_INGRESS_MODES = ['none', 'webhook', 'polling'] as const;

function isStrictBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean';
}

function isStrictPositiveInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1;
}

function parseTelegramReadiness(value: unknown): TelegramReadinessEvidence {
  if (!value || typeof value !== 'object') {
    throw new Error('Telegram readiness evidence is unavailable.');
  }
  const result = value as Record<string, unknown>;
  const roundTrip = result.round_trip_evidence;
  if (
    TELEGRAM_READINESS_KEYS.some((key) => !(key in result)) ||
    Object.keys(result).some((key) =>
      !(TELEGRAM_READINESS_KEYS as readonly string[]).includes(key),
    ) ||
    !isStrictBoolean(result.host_enabled) ||
    !isStrictBoolean(result.installation_available) ||
    !isStrictBoolean(result.connection_enabled) ||
    !isStrictBoolean(result.credential_reference_recorded) ||
    !isStrictBoolean(result.bot_ownership_recorded) ||
    !isStrictBoolean(result.registration_claim_revision_matches) ||
    !isStrictBoolean(result.registration_claim_expired) ||
    !isStrictBoolean(result.round_trip_observed) ||
    !isStrictBoolean(result.connected) ||
    !isStrictPositiveInteger(result.connection_revision) ||
    typeof result.linked_identity_count !== 'number' ||
    !Number.isInteger(result.linked_identity_count) ||
    result.linked_identity_count < 0 ||
    !TELEGRAM_CLAIM_STATES.includes(
      result.registration_claim_state as typeof TELEGRAM_CLAIM_STATES[number],
    ) ||
    !TELEGRAM_INGRESS_MODES.includes(
      result.ingress_mode as typeof TELEGRAM_INGRESS_MODES[number],
    ) ||
    result.evidence_basis !== 'host_persisted_lineage_only' ||
    result.provider_live_verified !== false ||
    !roundTrip ||
    typeof roundTrip !== 'object' ||
    Object.keys(roundTrip as Record<string, unknown>).some((key) =>
      !['correlation_id', 'inbound_status', 'outbound_status', 'provider_send_receipt']
        .includes(key),
    )
  ) {
    throw new Error('Karen returned invalid Telegram readiness evidence.');
  }
  const lineage = roundTrip as Record<string, unknown>;
  const observed = result.round_trip_observed as boolean;
  const correlation = lineage.correlation_id;
  if (
    (observed && (
      typeof correlation !== 'string' ||
      correlation.length === 0 ||
      lineage.inbound_status !== 'completed'
    )) ||
    (!observed && (
      correlation !== null ||
      lineage.inbound_status !== null ||
      lineage.outbound_status !== null ||
      lineage.provider_send_receipt !== false
    )) ||
    (observed && !isStrictBoolean(lineage.provider_send_receipt))
  ) {
    throw new Error('Karen returned invalid Telegram readiness evidence.');
  }
  const connected = result.connected as boolean;
  if (
    connected && !(
      result.host_enabled &&
      result.installation_available &&
      result.connection_enabled &&
      result.bot_ownership_recorded &&
      result.registration_claim_state === 'verified' &&
      result.registration_claim_revision_matches &&
      !result.registration_claim_expired &&
      result.ingress_mode !== 'none'
    )
  ) {
    throw new Error('Karen returned invalid Telegram readiness evidence.');
  }
  if (result.ingress_mode === 'polling') {
    throw new Error('Karen returned invalid Telegram readiness evidence.');
  }
  return {
    host_enabled: result.host_enabled as boolean,
    installation_available: result.installation_available as boolean,
    connection_enabled: result.connection_enabled as boolean,
    connection_revision: result.connection_revision as number,
    credential_reference_recorded: result.credential_reference_recorded as boolean,
    bot_ownership_recorded: result.bot_ownership_recorded as boolean,
    registration_claim_state:
      result.registration_claim_state as TelegramReadinessEvidence['registration_claim_state'],
    registration_claim_revision_matches:
      result.registration_claim_revision_matches as boolean,
    registration_claim_expired: result.registration_claim_expired as boolean,
    ingress_mode: result.ingress_mode as TelegramReadinessEvidence['ingress_mode'],
    linked_identity_count: result.linked_identity_count as number,
    round_trip_observed: observed,
    round_trip_evidence: {
      correlation_id: (correlation as string | null) ?? null,
      inbound_status: (lineage.inbound_status as string | null) ?? null,
      outbound_status: (lineage.outbound_status as string | null) ?? null,
      provider_send_receipt: observed
        ? lineage.provider_send_receipt as boolean
        : false,
    },
    connected,
    evidence_basis: 'host_persisted_lineage_only',
    provider_live_verified: false,
  };
}

function telegramReadinessNextStep(evidence: TelegramReadinessEvidence): string | null {
  if (!evidence.host_enabled || !evidence.installation_available) {
    return 'The channel host is not running with the Telegram transport installed.';
  }
  if (!evidence.connection_enabled) {
    return 'Next: activate this connection, then register ingress.';
  }
  if (
    evidence.registration_claim_state === 'absent' ||
    evidence.registration_claim_state === 'in_flight'
  ) {
    return 'Next: register the webhook for this connection revision.';
  }
  if (
    evidence.registration_claim_state === 'uncertain' ||
    (evidence.registration_claim_state === 'verified' && evidence.registration_claim_expired)
  ) {
    return 'Next: verify the uncertain registration with a provider read-back.';
  }
  if (
    evidence.registration_claim_state === 'verified' &&
    !evidence.registration_claim_revision_matches
  ) {
    return 'The verified registration belongs to an older revision. Re-register after activation.';
  }
  if (evidence.ingress_mode === 'webhook' && evidence.linked_identity_count === 0) {
    return 'Next: send the /link command from your Telegram chat to link your account.';
  }
  if (evidence.ingress_mode === 'webhook' && !evidence.round_trip_observed) {
    return 'Next: send a test message in the linked Telegram chat to complete a round trip.';
  }
  return null;
}

function TelegramReadinessPanel({ connectionId }: { connectionId: string }) {
  const [evidence, setEvidence] = useState<TelegramReadinessEvidence | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const inspect = useCallback(async () => {
    if (loading) return;
    setLoading(true);
    setError(null);
    setEvidence(null);
    try {
      const response = await apiClient.get<unknown>(
        '/api/channels/personal/connections/' +
          encodeURIComponent(connectionId) + '/telegram-readiness',
      );
      setEvidence(parseTelegramReadiness(response));
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 403
        ? 'Telegram readiness is not authorized for this account or connection.'
        : 'Telegram readiness could not be read. No status claim is available.');
    } finally {
      setLoading(false);
    }
  }, [connectionId, loading]);

  const nextStep = evidence ? telegramReadinessNextStep(evidence) : null;

  return (
    <section className="space-y-2 border-t border-border/50 pt-3" aria-label="Telegram readiness">
      <p className="text-xs text-muted-foreground">
        Durable Karen evidence only. No live provider request is made here and
        stored evidence is separate from a live connection check.
      </p>
      <Button type="button" size="sm" variant="outline" onClick={() => void inspect()}
        disabled={loading} aria-label="Check Telegram readiness">
        {loading ? 'Reading durable evidence...' : 'Check readiness'}
      </Button>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      {evidence && (
        <div role="status" className="space-y-1 text-xs">
          <p>
            Connection status:{' '}
            <strong>{evidence.connected ? 'Connected (durable evidence)' : 'Not connected'}</strong>
            {' '}(no live provider check was performed by this view)
          </p>
          <p>Channel host runtime: {evidence.host_enabled ? 'Enabled' : 'Disabled'}</p>
          <p>
            Telegram transport:{' '}
            {evidence.installation_available ? 'Installed and canonical' : 'Unavailable'}
          </p>
          <p>
            Connection: {evidence.connection_enabled ? 'Enabled' : 'Disabled'}
            {' '}(revision {evidence.connection_revision})
          </p>
          <p>
            Credential reference:{' '}
            {evidence.credential_reference_recorded ? 'Recorded (value never displayed)' : 'None'}
          </p>
          <p>
            Bot ownership:{' '}
            {evidence.bot_ownership_recorded
              ? 'Provider-verified, durably recorded'
              : 'No verified ownership recorded'}
          </p>
          <p>
            Webhook registration claim: {evidence.registration_claim_state}
            {evidence.registration_claim_state === 'verified' &&
              !evidence.registration_claim_revision_matches && ' (older revision)'}
            {evidence.registration_claim_expired && ' (expired)'}
          </p>
          <p>Ingress mode: {evidence.ingress_mode === 'none' ? 'None registered' : evidence.ingress_mode}</p>
          <p>Linked Telegram accounts: {evidence.linked_identity_count}</p>
          <p>
            Round trip:{' '}
            {evidence.round_trip_observed
              ? 'Completed durable exchange recorded'
              : 'No completed exchange recorded'}
            {evidence.round_trip_observed &&
              evidence.round_trip_evidence.provider_send_receipt && ' (provider send acknowledged)'}
          </p>
          {nextStep && <p className="font-medium">{nextStep}</p>}
        </div>
      )}
    </section>
  );
}


type ConsentStatus = {
  acknowledged: boolean;
  has_active_consent: boolean;
  policy_version: string;
  notice_title: string;
  notice_text: string;
  paired: boolean;
  provider_unlinked: boolean;
};

type ConsentReceipt = {
  acknowledged?: boolean;
  revoked?: boolean;
  paired?: boolean;
  provider_unlinked?: boolean;
};

function verifyConsentStatus(value: unknown): ConsentStatus {
  if (!value || typeof value !== 'object') {
    throw new Error('Invalid consent response');
  }
  const record = value as Record<string, unknown>;
  if (
    typeof record.acknowledged !== 'boolean' ||
    typeof record.has_active_consent !== 'boolean' ||
    (record.acknowledged && !record.has_active_consent) ||
    typeof record.policy_version !== 'string' ||
    !record.policy_version.trim() ||
    record.policy_version.length > 128 ||
    typeof record.notice_title !== 'string' ||
    !record.notice_title.trim() ||
    typeof record.notice_text !== 'string' ||
    !record.notice_text.trim() ||
    typeof record.paired !== 'boolean' ||
    typeof record.provider_unlinked !== 'boolean'
  ) {
    throw new Error('Incomplete consent response');
  }
  return record as ConsentStatus;
}

function PersonalChannelRiskConsent({
  connectionId,
  providerId,
  allowAcknowledgement,
}: {
  connectionId: string;
  providerId: string;
  allowAcknowledgement: boolean;
}) {
  const [status, setStatus] = useState<ConsentStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<string | null>(null);

  const endpoint = '/api/channels/personal/' +
    encodeURIComponent(connectionId) + '/' + encodeURIComponent(providerId);
  const consentPath = endpoint + '/consent';
  const readConsent = useCallback(async () => verifyConsentStatus(
    await apiClient.get<ConsentStatus>(consentPath),
  ), [consentPath]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setStatus(null);
    setChecked(false);
    setError(null);
    setConfirmation(null);

    void readConsent()
      .then((result) => {
        if (!cancelled) {
          setStatus(result);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setError('Current consent could not be verified. No change was made.');
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [readConsent]);

  const refreshConsent = async () => {
    if (busy || loading) return;
    setLoading(true);
    setStatus(null);
    setChecked(false);
    setError(null);
    setConfirmation(null);
    try {
      setStatus(await readConsent());
    } catch {
      setError('Current consent could not be verified. No change was made.');
    } finally {
      setLoading(false);
    }
  };

  const mutateConsent = async (action: 'accept' | 'revoke') => {
    if (
      loading || busy || !status ||
      (action === 'accept' && (!allowAcknowledgement || status.has_active_consent || !checked)) ||
      (action === 'revoke' && !status.has_active_consent)
    ) return;

    const expectedVersion = status.policy_version;
    setBusy(true);
    setStatus(null);
    setChecked(false);
    setConfirmation(null);
    setError(null);

    try {
      const response = action === 'accept'
        ? await apiClient.post<ConsentReceipt>(consentPath, {
            accepted: true, policy_version: expectedVersion,
          })
        : await apiClient.post<ConsentReceipt>(endpoint + '/revoke', {});

      if (
        !response ||
        (action === 'accept' ? response.acknowledged !== true : response.revoked !== true) ||
        response.paired !== false ||
        response.provider_unlinked !== false
      ) {
        throw new Error('Consent mutation receipt unverified');
      }

      // A mutation receipt alone is not persisted truth. Always re-read.
      const fresh = await readConsent();
      if (
        fresh.has_active_consent !== (action === 'accept') ||
        fresh.acknowledged !== (action === 'accept') ||
        (action === 'accept' && fresh.policy_version !== expectedVersion)
      ) {
        throw new Error('Persisted consent did not confirm mutation');
      }
      setStatus(fresh);
      setConfirmation(action === 'accept'
        ? 'Risk acknowledgement verified in Karen. No WhatsApp device has been linked.'
        : 'Risk acknowledgement revoked in Karen. Remote unlink and credential erasure are not verified.');
    } catch {
      // The server may have committed before an ambiguous receipt was lost.
      // Never silently retry a mutation or claim it was rolled back.
      setStatus(null);
      setError('Consent change unverified. Refresh status before trying again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 border-t border-border/50 pt-4" aria-label="Personal connection risk consent">
      <p className="text-sm font-semibold">Unofficial personal WhatsApp risk consent</p>
      <p className="text-xs text-muted-foreground">
        This is not an account connection control. Consent does not create a QR,
        start a session, verify unlink, or erase provider credentials.
      </p>
      {loading && <p role="status">Checking stored risk acknowledgement...</p>}
      {!loading && status && (
        <>
          <p role="status" className="text-sm">
            <strong>Stored consent:</strong>{' '}
            {status.acknowledged
              ? 'Acknowledged'
              : status.has_active_consent
                ? 'Previous-policy acknowledgement still active'
                : 'Not acknowledged'}
          </p>
          {!allowAcknowledgement && (
            <p className="text-xs text-muted-foreground">
              This managed provider is no longer configured. Only revocation
              of existing consent is available; pairing and acknowledgement
              are disabled.
            </p>
          )}
          <div className="space-y-2 rounded-lg border border-border/60 bg-muted/20 p-3">
            <p className="font-semibold text-sm">{status.notice_title}</p>
            <p className="text-sm whitespace-pre-wrap">{status.notice_text}</p>
            <p className="text-xs text-muted-foreground">
              Current policy version: {status.policy_version}
            </p>
          </div>
          {allowAcknowledgement && !status.has_active_consent && (
            <>
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(event) => setChecked(event.target.checked)}
                  aria-label="I explicitly accept the personal WhatsApp risks"
                />
                <span>I understand and explicitly accept these risks for this connection.</span>
              </label>
              <Button
                type="button"
                size="sm"
                disabled={!checked || busy}
                onClick={() => void mutateConsent('accept')}
              >
                Acknowledge risks
              </Button>
            </>
          )}
          {status.has_active_consent && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => void mutateConsent('revoke')}
              aria-label="Revoke personal WhatsApp risk consent"
            >
              Revoke consent
            </Button>
          )}
        </>
      )}
      {busy && <p role="status">Verifying the persisted consent change...</p>}
      {!busy && !loading && confirmation && (
        <p role="status" className="text-sm">{confirmation}</p>
      )}
      {!busy && !loading && error && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Consent status unverified</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}
      {!busy && !loading && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => void refreshConsent()}
          aria-label="Refresh personal channel consent"
        >
          Refresh consent status
        </Button>
      )}
    </section>
  );
}


type RetiredConsentRecord = {
  connection_id: string;
  provider_id: string;
  policy_version: string;
};

function parseRetiredConsentRecords(value: unknown): RetiredConsentRecord[] {
  if (!value || typeof value !== 'object') {
    throw new Error('Missing consent recovery records');
  }
  const records = (value as { consents?: unknown }).consents;
  if (!Array.isArray(records) || records.length > 50) {
    throw new Error('Unverified consent recovery inventory');
  }
  const seen = new Set<string>();
  for (const record of records) {
    if (!record || typeof record !== 'object') {
      throw new Error('Incomplete consent recovery record');
    }
    const item = record as Record<string, unknown>;
    if (
      typeof item.connection_id !== 'string' ||
      !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(item.connection_id) ||
      typeof item.provider_id !== 'string' ||
      !item.provider_id.trim() ||
      item.provider_id.length > 128 ||
      typeof item.policy_version !== 'string' ||
      !item.policy_version.trim() ||
      item.policy_version.length > 128
    ) {
      throw new Error('Invalid consent recovery record');
    }
    const key = item.connection_id + ':' + item.provider_id;
    if (seen.has(key)) {
      throw new Error('Duplicate consent recovery record');
    }
    seen.add(key);
  }
  return records as RetiredConsentRecord[];
}

function RetiredPersonalConsentRecovery({
  channels,
  authenticated,
}: {
  channels: PersonalChannel[] | null;
  authenticated: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [records, setRecords] = useState<RetiredConsentRecord[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<string | null>(null);

  const endpoint = '/api/channels/personal/consent-recovery';
  const readRecords = async () => parseRetiredConsentRecords(
    await apiClient.get<{ consents: RetiredConsentRecord[] }>(endpoint),
  );

  const refreshRecords = async () => {
    if (!authenticated || loading || mutating) return;
    setExpanded(true);
    setLoading(true);
    setRecords(null);
    setFailure(null);
    setConfirmation(null);
    try {
      setRecords(await readRecords());
    } catch {
      setFailure('Stored channel consent could not be verified. No change was made.');
    } finally {
      setLoading(false);
    }
  };

  const revokeRecord = async (record: RetiredConsentRecord) => {
    if (!authenticated || loading || mutating || !records ||
        !records.some((item) =>
          item.connection_id === record.connection_id &&
          item.provider_id === record.provider_id,
        )) return;

    setMutating(true);
    setRecords(null);
    setFailure(null);
    setConfirmation(null);
    try {
      const path = endpoint + '/' + encodeURIComponent(record.connection_id) +
        '/' + encodeURIComponent(record.provider_id) + '/revoke';
      const receipt = await apiClient.post<ConsentReceipt>(path, {});
      if (!receipt || receipt.revoked !== true ||
          receipt.paired !== false || receipt.provider_unlinked !== false) {
        throw new Error('Retired consent revocation receipt is not authoritative');
      }
      const fresh = await readRecords();
      if (fresh.some((item) =>
        item.connection_id === record.connection_id &&
        item.provider_id === record.provider_id,
      )) {
        throw new Error('Durable consent revocation was not confirmed');
      }
      setRecords(fresh);
      setConfirmation(
        'Stored consent revocation verified. This does not unlink the provider or erase its data.',
      );
    } catch {
      // An ambiguous response may have committed. Never retry automatically.
      setRecords(null);
      setFailure('Revocation outcome unverified. Review the stored ledger again before retrying.');
    } finally {
      setMutating(false);
    }
  };

  const unrepresented = records?.filter((record) => !channels?.some(
    (channel) => channel.connection_id === record.connection_id &&
      channel.active_consent_provider_ids.includes(record.provider_id),
  ));

  return (
    <section className="space-y-3 border-t border-border/60 pt-4"
      aria-label="Retired channel consent recovery">
      <div className="space-y-2">
        <p className="text-sm font-semibold">Stored consent recovery</p>
        <p className="text-xs text-muted-foreground">
          Withdraw consent still recorded in Karen when a channel installation
          or its host is no longer running. This cannot reconnect or unlink a
          WhatsApp device, and is not proof of provider-side data deletion.
        </p>
        <Button type="button" variant="outline" size="sm"
          disabled={!authenticated || loading || mutating}
          onClick={() => void refreshRecords()}
          aria-label="Review stored channel consent">
          {expanded ? 'Refresh stored consent' : 'Review stored consent'}
        </Button>
      </div>
      {loading && <p role="status" className="text-sm">Reading the owned consent ledger...</p>}
      {mutating && <p role="status" className="text-sm">Verifying the consent withdrawal...</p>}
      {!loading && !mutating && failure && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Stored consent unverified</AlertTitle>
          <AlertDescription>{failure}</AlertDescription>
        </Alert>
      )}
      {!loading && !mutating && confirmation && (
        <p role="status" className="text-sm">{confirmation}</p>
      )}
      {!loading && !mutating && unrepresented?.length === 0 && expanded && (
        <p role="status" className="text-xs text-muted-foreground">
          No separate active stored consent requires recovery. Any current
          channel consent is managed in its own connection card.
        </p>
      )}
      {!loading && !mutating && unrepresented && unrepresented.length > 0 && (
        <div className="space-y-3">
          {unrepresented.map((record) => (
            <div key={record.connection_id + ':' + record.provider_id}
              className="space-y-2 rounded-md border border-border/60 p-3">
              <p className="text-sm font-semibold">{record.provider_id}</p>
              <p className="break-all text-xs text-muted-foreground">
                Connection {record.connection_id}
              </p>
              <p className="text-xs text-muted-foreground">
                Recorded policy: {record.policy_version}. This acknowledgement
                does not establish a live or authorized provider session.
              </p>
              <Button type="button" variant="outline" size="sm"
                disabled={!authenticated || mutating || loading}
                onClick={() => void revokeRecord(record)}
                aria-label={'Revoke stored consent for ' + record.provider_id}>
                Revoke stored consent
              </Button>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

type RetiredCredentialDeletion = {
  request_id: string;
  connection_id: string;
  provider_id: string;
  connection_revision: number;
  status:
    | 'requested'
    | 'provider_pending'
    | 'provider_claimed'
    | 'verification_pending'
    | 'verified'
    | 'unknown';
};

function parseRetiredCredentialDeletions(value: unknown): RetiredCredentialDeletion[] {
  if (!value || typeof value !== 'object') {
    throw new Error('Missing deletion request ledger');
  }
  const requests = (value as { requests?: unknown }).requests;
  if (!Array.isArray(requests) || requests.length > 50) {
    throw new Error('Invalid deletion request ledger');
  }
  const statuses = new Set([
    'requested', 'provider_pending', 'provider_claimed',
    'verification_pending', 'verified', 'unknown',
  ]);
  const seen = new Set<string>();
  for (const item of requests) {
    if (!item || typeof item !== 'object') {
      throw new Error('Invalid deletion request record');
    }
    const record = item as Record<string, unknown>;
    if (
      typeof record.request_id !== 'string' ||
      !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(record.request_id) ||
      typeof record.connection_id !== 'string' ||
      !record.connection_id.trim() || record.connection_id.length > 256 ||
      typeof record.provider_id !== 'string' ||
      !record.provider_id.trim() || record.provider_id.length > 128 ||
      typeof record.connection_revision !== 'number' ||
      !Number.isSafeInteger(record.connection_revision) || record.connection_revision < 1 ||
      typeof record.status !== 'string' || !statuses.has(record.status) ||
      seen.has(record.request_id)
    ) {
      throw new Error('Untrusted deletion request record');
    }
    seen.add(record.request_id);
  }
  return requests as RetiredCredentialDeletion[];
}

const deletionStatusDescription: Record<RetiredCredentialDeletion['status'], string> = {
  requested: 'Deletion requested in Karen. Provider outcome has not been verified.',
  provider_pending: 'Deletion request pending with the provider. Erasure has not been verified.',
  provider_claimed: 'Provider claims credential erasure. Independent verification is not established.',
  verification_pending: 'A verification step is pending. Erasure has not been confirmed here.',
  verified: 'Historical ledger status: verified. This screen does not independently verify provider or retained-data deletion.',
  unknown: 'Deletion outcome is unknown. No erasure confirmation is available.',
};

function RetiredCredentialDeletionHistory({ authenticated }: { authenticated: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [records, setRecords] = useState<RetiredCredentialDeletion[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState(false);

  useEffect(() => {
    if (!authenticated) {
      setRecords(null);
      setExpanded(false);
      setFailure(false);
    }
  }, [authenticated]);

  const review = async () => {
    if (!authenticated || loading) return;
    setExpanded(true);
    setLoading(true);
    setRecords(null);
    setFailure(false);
    try {
      const response = await apiClient.get<{ requests: RetiredCredentialDeletion[] }>(
        '/api/channels/personal/consent-recovery/deletion-requests',
      );
      setRecords(parseRetiredCredentialDeletions(response));
    } catch {
      setFailure(true);
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="space-y-3 border-t border-border/60 pt-4"
      aria-label="Retired provider deletion history">
      <p className="text-sm font-semibold">Credential deletion request history</p>
      <p className="text-xs text-muted-foreground">
        Review retained Karen deletion requests after a provider or channel host
        is retired. A vendor claim does not prove remote unlink, credential erasure,
        deletion of retained messages, or permission to purge the connection.
      </p>
      <Button type="button" size="sm" variant="outline"
        aria-label="Review credential deletion requests"
        disabled={!authenticated || loading}
        onClick={() => void review()}>
        {expanded ? 'Refresh deletion request history' : 'Review deletion requests'}
      </Button>
      {loading && <p role="status" className="text-sm">Reading the deletion request ledger...</p>}
      {!loading && failure && authenticated && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Deletion request status unavailable</AlertTitle>
          <AlertDescription>
            Karen could not verify your retained deletion requests. No deletion was performed.
          </AlertDescription>
        </Alert>
      )}
      {!loading && authenticated && records?.length === 0 && (
        <p role="status" className="text-xs text-muted-foreground">
          No retained deletion requests were found. This is not proof that provider data
          or credentials do not exist.
        </p>
      )}
      {!loading && authenticated && records && records.length > 0 && (
        <div className="space-y-3">
          {records.map((record) => (
            <div key={record.request_id}
              className="space-y-1 rounded-md border border-border/60 p-3">
              <p className="break-all text-sm font-semibold">{record.provider_id}</p>
              <p className="break-all text-xs text-muted-foreground">
                Connection {record.connection_id}, revision {record.connection_revision}
              </p>
              <p className="text-xs">{deletionStatusDescription[record.status]}</p>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

const RETIREMENT_REQUIRED_BLOCKERS = [
  'provider_unlink_independent_verification_unavailable',
  'credential_erasure_independent_verification_unavailable',
  'retention_and_backup_scope_verification_unavailable',
  'governed_final_cleanup_authority_unavailable',
] as const;

const RETIREMENT_BLOCKER_LABELS = {
  local_retirement_hold_missing: 'No durable local retirement hold',
  local_connection_still_enabled: 'Connection still enabled',
  active_pairing_consent_remains: 'Active consent still recorded',
  pairing_teardown_unresolved: 'Pairing teardown is unresolved',
  provider_unlink_claim_missing: 'Original-session provider unlink claim is missing',
  credential_deletion_request_missing: 'Credential deletion request not recorded',
  credential_deletion_claim_missing: 'Provider credential-deletion claim is missing',
  provider_revision_claims_mismatched: 'Unlink and credential-deletion claims do not match the same held provider and revision',
  credential_deletion_requests_unverified: 'Credential-deletion request remains unverified',
  inbound_work_unresolved: 'Inbound work remains unfinished',
  outbound_delivery_unconfirmed: 'Outbound delivery is not confirmed',
  provider_unlink_independent_verification_unavailable: 'Independent provider unlink verification unavailable',
  credential_erasure_independent_verification_unavailable: 'Independent credential-erasure verification unavailable',
  retention_and_backup_scope_verification_unavailable: 'Provider retention and backup coverage unverified',
  governed_final_cleanup_authority_unavailable: 'Governed final cleanup is unavailable',
} as const;

type RetirementBlocker = keyof typeof RETIREMENT_BLOCKER_LABELS;

type RetirementAssessment = {
  contract_version: 'retirement-verification-readiness-v2';
  status: 'blocked';
  cleanup_authorized: false;
  provider_unlink_independently_verified: false;
  credential_erasure_independently_verified: false;
  retention_scope_verified: false;
  blocking_reasons: RetirementBlocker[];
};

type PersonalRetirementEvidence = {
  connection_id: string;
  connection_revision: number;
  connection_enabled: boolean;
  retirement_held: boolean;
  active_consent: boolean;
  unresolved_pairing: boolean;
  provider_unlink_claim_recorded: boolean;
  deletion_request_recorded: boolean;
  credential_deletion_claim_recorded: boolean;
  provider_revision_claims_correlated: boolean;
  unverified_deletion_request: boolean;
  inbox_not_completed: boolean;
  outbound_not_confirmed: boolean;
  retirement_assessment: RetirementAssessment;
};

function expectedRetirementBlockers(row: Record<string, unknown>): RetirementBlocker[] {
  // Mirror the canonical backend assessment order when validating an
  // untrusted wire response. No blocker is derived from UI-local state.
  const reasons: RetirementBlocker[] = [];
  const blockIf = (condition: boolean, reason: RetirementBlocker) => {
    if (condition) reasons.push(reason);
  };
  blockIf(row.retirement_held === false, 'local_retirement_hold_missing');
  blockIf(row.connection_enabled === true, 'local_connection_still_enabled');
  blockIf(row.active_consent === true, 'active_pairing_consent_remains');
  blockIf(row.unresolved_pairing === true, 'pairing_teardown_unresolved');
  blockIf(row.provider_unlink_claim_recorded === false, 'provider_unlink_claim_missing');
  blockIf(row.deletion_request_recorded === false, 'credential_deletion_request_missing');
  blockIf(row.credential_deletion_claim_recorded === false, 'credential_deletion_claim_missing');
  blockIf(
    row.provider_unlink_claim_recorded === true &&
    row.credential_deletion_claim_recorded === true &&
    row.provider_revision_claims_correlated === false,
    'provider_revision_claims_mismatched',
  );
  blockIf(row.unverified_deletion_request === true, 'credential_deletion_requests_unverified');
  blockIf(row.inbox_not_completed === true, 'inbound_work_unresolved');
  blockIf(row.outbound_not_confirmed === true, 'outbound_delivery_unconfirmed');
  return [...reasons, ...RETIREMENT_REQUIRED_BLOCKERS];
}

function parseRetirementEvidence(value: unknown): PersonalRetirementEvidence[] {
  if (!value || typeof value !== 'object') {
    throw new Error('Missing channel retirement evidence');
  }
  const rows = (value as { connections?: unknown }).connections;
  if (!Array.isArray(rows) || rows.length > 50) {
    throw new Error('Invalid retirement evidence inventory');
  }
  const seen = new Set<string>();
  const booleanFields = [
    'connection_enabled', 'retirement_held', 'active_consent', 'unresolved_pairing',
    'provider_unlink_claim_recorded', 'deletion_request_recorded', 'credential_deletion_claim_recorded',
    'provider_revision_claims_correlated', 'unverified_deletion_request', 'inbox_not_completed', 'outbound_not_confirmed',
  ] as const;
  for (const entry of rows) {
    if (!entry || typeof entry !== 'object') {
      throw new Error('Untrusted retirement evidence');
    }
    const row = entry as Record<string, unknown>;
    if (
      typeof row.connection_id !== 'string' || !row.connection_id.trim() ||
      row.connection_id.length > 256 || seen.has(row.connection_id) ||
      typeof row.connection_revision !== 'number' ||
      !Number.isSafeInteger(row.connection_revision) || row.connection_revision < 1 ||
      booleanFields.some((field) => typeof row[field] !== 'boolean') ||
      row.deletion_request_recorded !== row.unverified_deletion_request ||
      (row.credential_deletion_claim_recorded === true &&
        row.deletion_request_recorded !== true)
    ) {
      throw new Error('Incomplete retirement evidence');
    }
    const assessment = row.retirement_assessment;
    if (!assessment || typeof assessment !== 'object' || Array.isArray(assessment)) {
      throw new Error('Missing retirement verification assessment');
    }
    const review = assessment as Record<string, unknown>;
    const blockers = review.blocking_reasons;
    if (
      review.contract_version !== 'retirement-verification-readiness-v2' ||
      review.status !== 'blocked' ||
      review.cleanup_authorized !== false ||
      review.provider_unlink_independently_verified !== false ||
      review.credential_erasure_independently_verified !== false ||
      review.retention_scope_verified !== false ||
      !Array.isArray(blockers) || blockers.length < RETIREMENT_REQUIRED_BLOCKERS.length ||
      blockers.some((code) => typeof code !== 'string' || !(code in RETIREMENT_BLOCKER_LABELS)) ||
      new Set(blockers).size !== blockers.length ||
      RETIREMENT_REQUIRED_BLOCKERS.some((code) => !blockers.includes(code))
      || (
        row.provider_revision_claims_correlated === true && (
          row.retirement_held !== true || row.connection_enabled !== false ||
          row.provider_unlink_claim_recorded !== true ||
          row.credential_deletion_claim_recorded !== true
        )
      )
      || (
        row.provider_unlink_claim_recorded === true &&
        row.credential_deletion_claim_recorded === true &&
        row.provider_revision_claims_correlated === false &&
        !blockers.includes('provider_revision_claims_mismatched')
      )
    ) {
      throw new Error('Untrusted or incomplete retirement verification');
    }
    const expected = expectedRetirementBlockers(row);
    if (
      blockers.length !== expected.length ||
      expected.some((reason, index) => blockers[index] !== reason)
    ) {
      throw new Error('Retirement blockers contradict stored connection evidence');
    }
    seen.add(row.connection_id);
  }
  return rows as PersonalRetirementEvidence[];
}

function PersonalRetirementEvidenceReview({ authenticated }: { authenticated: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [records, setRecords] = useState<PersonalRetirementEvidence[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState(false);

  useEffect(() => {
    if (!authenticated) {
      setExpanded(false);
      setRecords(null);
      setFailure(false);
    }
  }, [authenticated]);

  const review = async () => {
    if (!authenticated || loading) return;
    setExpanded(true);
    setLoading(true);
    setRecords(null);
    setFailure(false);
    try {
      const response = await apiClient.get<{ connections: PersonalRetirementEvidence[] }>(
        '/api/channels/personal/consent-recovery/retirement-evidence',
      );
      setRecords(parseRetirementEvidence(response));
    } catch {
      setFailure(true);
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="space-y-3 border-t border-border/60 pt-4"
      aria-label="Personal channel retirement evidence">
      <p className="text-sm font-semibold">Channel retirement evidence</p>
      <p className="text-xs text-muted-foreground">
        Review persisted consent, pairing observations, deletion requests and unfinished
        channel work. These are historical SQL observations, not live provider verification.
        This review never authorizes unlink, credential erasure or connection deletion.
      </p>
      <Button type="button" size="sm" variant="outline"
        aria-label="Review channel retirement evidence"
        disabled={!authenticated || loading}
        onClick={() => void review()}>
        {expanded ? 'Refresh retirement evidence' : 'Review retirement evidence'}
      </Button>
      {loading && <p role="status" className="text-sm">Reading retirement evidence...</p>}
      {!loading && failure && authenticated && (
        <Alert role="alert" variant="destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Retirement evidence unavailable</AlertTitle>
          <AlertDescription>
            Stored retirement evidence could not be verified. No change was made.
          </AlertDescription>
        </Alert>
      )}
      {!loading && authenticated && records?.length === 0 && (
        <p role="status" className="text-xs text-muted-foreground">
          No owned connections were found. This does not verify remote unlink
          or deletion of retained provider data.
        </p>
      )}
      {!loading && authenticated && records && records.length > 0 && (
        <div className="space-y-3">
          {records.map((record) => (
            <div key={record.connection_id}
              className="space-y-1 rounded-md border border-border/60 p-3">
              <p className="break-all text-sm font-semibold">
                Connection {record.connection_id}, revision {record.connection_revision}
              </p>
              <p className="text-xs">
                {record.connection_enabled ? 'Connection still enabled' : 'Connection disabled'}
              </p>
              <p className="text-xs">
                {record.retirement_held
                  ? 'Durable local retirement hold recorded. Reactivation is blocked.'
                  : 'No local retirement hold recorded'}
              </p>
              <p className="text-xs">
                {record.active_consent ? 'Active consent remains' : 'No active consent observed'}
              </p>
              <p className="text-xs">
                {record.unresolved_pairing
                  ? 'Unresolved pairing observation remains'
                  : 'No unresolved pairing observation recorded'}
              </p>
              <p className="text-xs">
                {record.provider_unlink_claim_recorded
                  ? 'Provider unlink receipt claimed for the original held session. Independent verification remains unavailable.'
                  : 'No scoped provider unlink claim recorded for the held session'}
              </p>
              <p className="text-xs">
                {record.deletion_request_recorded
                  ? 'Credential deletion request recorded'
                  : 'No credential deletion request recorded'}
              </p>
              <p className="text-xs">
                {record.credential_deletion_claim_recorded
                  ? 'Provider credential-deletion claim recorded. Independent erasure verification remains unavailable.'
                  : 'No provider credential-deletion claim recorded'}
              </p>
              <p className="text-xs">
                {record.provider_revision_claims_correlated
                  ? 'Unlink and deletion claims match provider and held revision only. Remote session identity is not independently verified.'
                  : 'No matching provider/revision evidence pair confirmed'}
              </p>
              <p className="text-xs">
                {record.unverified_deletion_request
                  ? 'Credential deletion request not verified'
                  : 'No credential-deletion request awaiting independent verification observed'}
              </p>
              <p className="text-xs">
                {record.inbox_not_completed
                  ? 'Unfinished inbound work exists'
                  : 'No unfinished inbound work observed'}
              </p>
              <p className="text-xs">
                {record.outbound_not_confirmed
                  ? 'Outbound delivery not confirmed'
                  : 'No unconfirmed outbound delivery observed'}
              </p>
              <div className="space-y-1 border-t border-border/60 pt-2"
                aria-label="Retirement verification blockers">
                <p className="text-xs font-semibold">Final cleanup: blocked</p>
                <p className="text-xs text-muted-foreground">
                  Provider claims and historical SQL labels cannot independently verify erasure.
                  The following checks are unresolved:
                </p>
                <ul className="list-disc pl-5 text-xs">
                  {record.retirement_assessment.blocking_reasons.map((code) => (
                    <li key={code}>{RETIREMENT_BLOCKER_LABELS[code]}</li>
                  ))}
                </ul>
                <p className="text-xs font-medium">
                  Retirement is not authorized by this report, regardless of these flags.
                </p>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export default function ChannelsSettings() {
  const { user, isAuthenticated, isLoading: isAuthLoading } = useAuth();
  const principalKey = isAuthenticated && user?.tenant_id && user?.user_id
    ? user.tenant_id + ':' + user.user_id
    : 'signed-out';
  const [inventory, setInventory] = useState<PersonalChannel[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setInventory(null);
    setError(null);

    if (isAuthLoading) {
      return () => {
        cancelled = true;
      };
    }
    if (!isAuthenticated) {
      setLoading(false);
      setError('Sign in to view your assigned channel connections.');
      return () => {
        cancelled = true;
      };
    }

    setLoading(true);
    void apiClient
      .get<ChannelInventoryResponse>('/api/channels/personal/connections')
      .then((response) => {
        const connections = parseInventory(response);
        if (!cancelled) {
          setInventory(connections);
          setError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!cancelled) {
          setInventory(null);
          setError(readableFailure(failure));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, isAuthLoading, reload, principalKey]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Review the connections assigned to your account. Karen reports stored
          channel evidence separately from verified live connectivity.
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={loading || isAuthLoading || !isAuthenticated}
          onClick={() => setReload((current) => current + 1)}
          aria-label="Refresh channel inventory"
        >
          {loading ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw className="mr-2 h-4 w-4" aria-hidden="true" />
          )}
          Refresh
        </Button>
      </div>

      <Alert role="note">
        <ShieldAlert className="h-4 w-4" aria-hidden="true" />
        <AlertTitle>Read-only channel status</AlertTitle>
        <AlertDescription>
          This panel does not initiate personal WhatsApp Linked Devices pairing,
          issue QR codes, unlink sessions, or erase provider credentials.
          A configured provider is not proof of a live connection. The official
          WhatsApp Business Cloud API remains a separate channel.
        </AlertDescription>
      </Alert>

      {(loading || isAuthLoading) && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          Checking assigned channel connections...
        </p>
      )}

      {!loading && !isAuthLoading && error && (
        <Alert variant="destructive" role="alert">
          <AlertCircle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Channel status unavailable</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}

      {!loading && !isAuthLoading && inventory?.length === 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">No assigned personal connections</CardTitle>
            <CardDescription>
              The Channels backend reported no channel connections assigned to
              your authenticated account. This does not indicate whether a provider
              is installed or operational.
            </CardDescription>
          </CardHeader>
        </Card>
      )}

      {!loading && !isAuthLoading && inventory && inventory.length > 0 && (
        <div className="space-y-3" aria-label="Your channel connections">
          {inventory.map((channel) => (
            <Card key={channel.connection_id}>
              <CardHeader>
                <CardTitle className="text-base">{channel.installation_id}</CardTitle>
                <CardDescription className="break-all">
                  Connection {channel.connection_id}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2 text-sm">
                <p>
                  <strong>Provider configuration:</strong>{' '}
                  {channel.availability === 'configured'
                    ? 'Registered in Karen, not verified live'
                    : 'Unavailable'}
                </p>
                <p>
                  <strong>Live session:</strong>{' '}
                  {channel.live_connected
                    ? 'Reported connected by Karen'
                    : 'Not verified connected'}
                </p>
                <p>
                  <strong>QR available:</strong>{' '}
                  {channel.qr_available ? 'Reported available by Karen' : 'No'}
                </p>
                {channel.installation_id === 'telegram-bot' &&
                  (user?.roles || []).some((role) => role === 'admin' || role === 'super_admin') && (
                    <>
                      <TelegramReadinessPanel
                        key={'readiness:' + principalKey + ':' + channel.connection_id}
                        connectionId={channel.connection_id}
                      />
                      <TelegramWebhookInspection
                        key={principalKey + ':' + channel.connection_id}
                        connectionId={channel.connection_id}
                      />
                    </>
                  )}
                {channel.last_observed_phase && (
                  <p>
                    <strong>Last persisted provider event:</strong>{' '}
                    {channel.last_observed_phase} (historical, not a health check)
                  </p>
                )}
                {channel.provider_unlinked && (
                  <p>
                    A provider unlink observation was recorded. This is not proof
                    of credential or message-data erasure.
                  </p>
                )}
                {channel.availability === 'configured' && channel.provider_id && (
                  <PersonalChannelRiskConsent
                    connectionId={channel.connection_id}
                    providerId={channel.provider_id}
                    allowAcknowledgement
                  />
                )}
                {channel.active_consent_provider_ids
                  .filter((providerId) =>
                    channel.availability !== 'configured' ||
                    providerId !== channel.provider_id,
                  )
                  .map((providerId) => (
                    <PersonalChannelRiskConsent
                      key={providerId}
                      connectionId={channel.connection_id}
                      providerId={providerId}
                      allowAcknowledgement={false}
                    />
                  ))}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      {isAuthenticated && !isAuthLoading && (
        <WhatsAppCloudSelfLink key={principalKey + ":whatsapp-cloud-link"} />
      )}
      <RetiredPersonalConsentRecovery
        key={'consent:' + principalKey}
        channels={inventory}
        authenticated={isAuthenticated && !isAuthLoading}
      />
      <RetiredCredentialDeletionHistory
        key={'deletion:' + principalKey}
        authenticated={isAuthenticated && !isAuthLoading}
      />
      <PersonalRetirementEvidenceReview
        key={'retirement:' + principalKey}
        authenticated={isAuthenticated && !isAuthLoading}
      />
    </div>
  );
}
