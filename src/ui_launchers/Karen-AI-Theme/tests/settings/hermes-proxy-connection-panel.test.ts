import { describe, expect, it } from 'vitest';

import { resolveHermesConnectionPresentation } from '@/components/settings/ModelSettings';

type Diagnostics = Parameters<typeof resolveHermesConnectionPresentation>[0];

const baseDiagnostics = {
  provider: 'hermes_proxy',
  display_name: 'Hermes Subscription Proxy',
  ready: true,
  deployment: {
    env_var: 'KARI_HERMES_PROXY_BASE_URL',
    target: 'http://host.docker.internal:8645/v1',
    approved: true,
    env_managed: true,
    editable: false,
    restart_required: true,
    compose_hint: 'KARI_HERMES_PROXY_BASE_URL=http://host.docker.internal:8645/v1',
  },
  credential: {
    env_var: 'HERMES_PROXY_TOKEN',
    present: true,
    source: 'managed' as const,
    editable: true,
    detail: 'Stored in the encrypted credential store.',
  },
  runtime: { enabled: true, chat_enabled: true, configured_model_count: 0 },
  probe: {
    supported: true,
    ran: true,
    reachable: true,
    authenticated: true,
    model_count: 410,
    latency_ms: 512,
    error_code: null,
  },
  blockers: [] as string[],
  next_actions: [] as { code: string; message: string }[],
} satisfies NonNullable<Diagnostics>;

function clone(patch: Partial<typeof baseDiagnostics> = {}): NonNullable<Diagnostics> {
  return JSON.parse(JSON.stringify({ ...baseDiagnostics, ...patch }));
}

describe('Hermes proxy connection panel', () => {
  it('reports a fully verified connection with the live inventory count', () => {
    const presentation = resolveHermesConnectionPresentation(clone());

    expect(presentation.ready).toBe(true);
    expect(presentation.requiresOperatorSetup).toBe(false);
    expect(presentation.rows.map((row) => row.key)).toEqual([
      'deployment',
      'credential',
      'runtime',
      'chat',
      'inventory',
    ]);
    expect(presentation.rows.every((row) => row.ok === true)).toBe(true);
    expect(presentation.rows[4].value).toBe('410 models · 512 ms');
  });

  it('never presents an unapproved address as a healthy deployment target', () => {
    const diagnostics = clone();
    diagnostics.deployment.target = null;
    diagnostics.deployment.approved = false;
    diagnostics.ready = false;
    diagnostics.blockers = ['deployment_target_not_approved'];
    diagnostics.next_actions = [{ code: 'set_deployment_target', message: 'Set the env var.' }];

    const presentation = resolveHermesConnectionPresentation(diagnostics);

    expect(presentation.rows[0].ok).toBe(false);
    expect(presentation.rows[0].value).toContain('KARI_HERMES_PROXY_BASE_URL');
    expect(presentation.requiresOperatorSetup).toBe(true);
    expect(presentation.setupHint).toContain('KARI_HERMES_PROXY_BASE_URL=');
    expect(presentation.ready).toBe(false);
    expect(presentation.actions).toEqual(['Set the env var.']);
  });

  it('distinguishes a deployment-owned token from a stored one', () => {
    const owned = clone();
    owned.credential = {
      ...owned.credential,
      source: 'environment',
      editable: false,
      detail: 'Supplied by the deployment.',
    };
    const stored = clone();

    expect(resolveHermesConnectionPresentation(owned).rows[1].value).toBe('Supplied by deployment');
    expect(resolveHermesConnectionPresentation(stored).rows[1].value).toBe('Stored encrypted');
  });

  it('marks a missing token as not stored instead of ready', () => {
    const diagnostics = clone();
    diagnostics.credential = {
      ...diagnostics.credential,
      present: false,
      source: 'missing',
      detail: 'Not stored.',
    };
    diagnostics.ready = false;

    const presentation = resolveHermesConnectionPresentation(diagnostics);

    expect(presentation.rows[1].ok).toBe(false);
    expect(presentation.rows[1].value).toBe('Not stored yet');
  });

  it('leaves live inventory unverified until a check actually runs', () => {
    const diagnostics = clone();
    diagnostics.probe = {
      supported: true,
      ran: false,
      reachable: false,
      authenticated: null,
      model_count: null,
      latency_ms: null,
      error_code: null,
    };
    diagnostics.ready = false;

    const presentation = resolveHermesConnectionPresentation(diagnostics);

    expect(presentation.rows[4].ok).toBeNull();
    expect(presentation.rows[4].value).toBe('Run a check to verify');
  });

  it('treats an empty authenticated inventory as a failure, not success', () => {
    const diagnostics = clone();
    diagnostics.probe.model_count = 0;
    diagnostics.ready = false;

    expect(resolveHermesConnectionPresentation(diagnostics).rows[4].ok).toBe(false);
  });

  it('returns an empty presentation before the first diagnostics response', () => {
    const presentation = resolveHermesConnectionPresentation(null);

    expect(presentation.rows).toEqual([]);
    expect(presentation.ready).toBe(false);
    expect(presentation.requiresOperatorSetup).toBe(false);
  });
});
