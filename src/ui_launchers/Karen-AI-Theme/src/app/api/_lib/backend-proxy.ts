import { NextRequest, NextResponse } from 'next/server';
import { existsSync, readFileSync } from 'node:fs';
import { sanitizeBackendCookies } from './backend-cookies';

const HOSTED_ON_VERCEL =
  process.env.VERCEL === '1' || Boolean(process.env.VERCEL_ENV);

// Hosted deployments must use the single canonical backend authority.
// BACKEND_URL remains a local compatibility alias, never a Vercel fallback.
const EXPLICIT_BACKEND_URL = HOSTED_ON_VERCEL
  ? (process.env.KAREN_BACKEND_URL || '')
  : (process.env.KAREN_BACKEND_URL || process.env.BACKEND_URL || '');

const runningInContainer = (() => {
  if (process.env.KAREN_DOCKER === 'true' || process.env.IS_DOCKER === 'true') {
    return true;
  }
  if (process.env.container?.toLowerCase() === 'docker') {
    return true;
  }
  try {
    if (existsSync('/.dockerenv')) {
      return true;
    }
  } catch {
    // Ignore filesystem detection failures and fall through to other heuristics.
  }
  try {
    const cgroup = readFileSync('/proc/1/cgroup', 'utf8');
    if (cgroup.includes('docker') || cgroup.includes('containerd')) {
      return true;
    }
  } catch {
    // Ignore cgroup detection failures.
  }
  return false;
})();

const IS_DOCKER =
  process.env.KAREN_DOCKER === 'true' ||
  process.env.IS_DOCKER === 'true' ||
  process.env.HOSTNAME?.includes('api') ||
  process.env.HOSTNAME?.includes('web') ||
  runningInContainer;

// Explicit deployment configuration is authoritative. Never silently rewrite an
// operator-selected backend hostname based on container heuristics (which may
// also be true in hosted serverless environments).
const DEFAULT_BACKEND_URL =
  EXPLICIT_BACKEND_URL || (IS_DOCKER ? 'http://api:8000' : 'http://localhost:8000');

const DEFAULT_TIMEOUT_MS = Number.parseInt(
  process.env.NEXT_PUBLIC_API_PROXY_TIMEOUT_MS || '30000',
  10,
);
const LONG_TIMEOUT_MS = Number.parseInt(
  process.env.NEXT_PUBLIC_API_PROXY_LONG_TIMEOUT_MS || '120000',
  10,
);

// Consumer requests that legitimately exceed the default deadline: a chat turn
// that performs retrieval plus answer synthesis, and a governed plugin search
// execution. Authorization is unchanged; only the transport deadline grows.
const LONG_RUNNING_API_PATHS = new Set(['chat', 'plugins/execute']);

export function apiPathNeedsLongTimeout(pathname: string): boolean {
  const normalized = pathname
    .trim()
    .replace(/^\/+/, '')
    .replace(/^api\/+/, '')
    .replace(/\/+$/, '');
  return LONG_RUNNING_API_PATHS.has(normalized);
}
const RETRYABLE_PROXY_ERROR_CODES = new Set([
  'ECONNREFUSED',
  'ECONNRESET',
  'EPIPE',
  'UND_ERR_CONNECT_TIMEOUT',
  'UND_ERR_SOCKET',
]);

export type BackendTargetStatus =
  | 'configured'
  | 'missing'
  | 'invalid'
  | 'local_only'
  | 'insecure';

/**
 * Vercel is a distinct network from local Docker. An absent or Docker-only
 * backend URL is a deployment configuration failure, not a local fallback.
 */
function getBackendTargetStatus(): BackendTargetStatus {
  if (!HOSTED_ON_VERCEL) return 'configured';
  if (!EXPLICIT_BACKEND_URL.trim()) return 'missing';
  try {
    const target = new URL(EXPLICIT_BACKEND_URL);
    if (
      !['http:', 'https:'].includes(target.protocol) ||
      !target.hostname ||
      target.username || target.password ||
      (target.pathname !== '/' && target.pathname !== '') ||
      target.search || target.hash
    ) return 'invalid';
    const scope = backendTargetScope(EXPLICIT_BACKEND_URL);
    if (scope === 'loopback' || scope === 'docker_only') return 'local_only';
    if (scope === 'invalid') return 'invalid';
    if (scope === 'public_or_routed' && target.protocol !== 'https:') {
      return 'insecure';
    }
    return 'configured';
  } catch {
    return 'invalid';
  }
}

function getBackendBaseUrl(): string {
  if (getBackendTargetStatus() !== 'configured') {
    throw new Error('Canonical backend target is not configured for this deployment');
  }
  return DEFAULT_BACKEND_URL.replace(/\/$/, '');
}

/**
 * Diagnose connectivity without logging the operator-configured host, port,
 * path, username, password, DNS result or secret. Vercel's sensitive env vars
 * are intentionally unavailable to ordinary log readers.
 */
function backendTargetScope(baseUrl: string): string {
  try {
    const host = new URL(baseUrl).hostname.toLowerCase().replace(/^\[|\]$/g, '');
    if (/^(?:localhost|0\.0\.0\.0|127(?:\.\d{1,3}){3}|::1)$/.test(host)) {
      return 'loopback';
    }
    if (host === 'api' || host === 'host.docker.internal' || host.endsWith('.docker.internal')) {
      return 'docker_only';
    }
    if (/^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(host)) {
      return 'private_ip';
    }
    if (host.endsWith('.internal') || host.endsWith('.local') || !host.includes('.')) {
      return 'private_dns';
    }
    return 'public_or_routed';
  } catch {
    return 'invalid';
  }
}

/**
 * Fetch may reject with a DOMException that does not inherit from Error in
 * the active JS realm (including jsdom). Recognize only the standard abort
 * class, never arbitrary message text or untrusted error details.
 */
function isAbortError(error: unknown): boolean {
  return (
    error instanceof Error ||
    (typeof DOMException !== 'undefined' && error instanceof DOMException)
  ) && error.name === 'AbortError';
}

function safeCauseCode(error: unknown): string {
  if (!(error instanceof Error)) return 'UNKNOWN';
  const cause = (error as Error & { cause?: unknown }).cause;
  const code = cause && typeof cause === 'object' && 'code' in cause
    ? (cause as { code?: unknown }).code : undefined;
  const supported = new Set([
    'ECONNREFUSED', 'ECONNRESET', 'ENOTFOUND', 'EAI_AGAIN', 'ETIMEDOUT',
    'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_SOCKET', 'CERT_HAS_EXPIRED',
    'UNABLE_TO_VERIFY_LEAF_SIGNATURE', 'DEPTH_ZERO_SELF_SIGNED_CERT',
  ]);
  return typeof code === 'string' && supported.has(code) ? code : 'UNKNOWN';
}

function normalizeForwardedProto(value: string | null): 'http' | 'https' | null {
  const candidate = (value || '').trim().toLowerCase();
  if (candidate === 'http' || candidate === 'https') {
    return candidate;
  }
  return null;
}


function sanitizeHeaders(headers: Headers, backendBaseUrl: string): Headers {
  const nextHeaders = new Headers();

  headers.forEach((value, key) => {
    const k = key.toLowerCase();
    const skipHeaders = [
      'host',
      'cookie',
      'content-length',
      'content-encoding',
      'connection',
      'keep-alive',
      'proxy-authenticate',
      'proxy-authorization',
      'te',
      'trailers',
      'transfer-encoding',
      'upgrade',
      // Forwarded scheme is normalized below. In production the canonical
      // server.mjs ingress overwrites it before Next handles the request.
      'x-forwarded-proto',
      // Vercel's deployment-authorization tokens are for the frontend ingress
      // only. They must never traverse Karen's authenticated API proxy.
      'x-vercel-protection-bypass',
      'x-vercel-set-bypass-cookie',
      'x-vercel-trusted-oidc-idp-token',
      'x-vercel-oidc-token',
    ];

    if (!skipHeaders.includes(k)) {
      nextHeaders.set(key, value);
    }
  });

  const auth = headers.get('authorization');
  if (auth) nextHeaders.set('Authorization', auth);

  const cookie = headers.get('cookie');
  if (cookie) {
    const appCookies = sanitizeBackendCookies(cookie);
    if (appCookies) nextHeaders.set('Cookie', appCookies);
  }

  const backendHost = new URL(backendBaseUrl).host;
  nextHeaders.set('x-forwarded-host', headers.get('host') || backendHost);

  const forwardedProto = normalizeForwardedProto(headers.get('x-forwarded-proto'));
  if (forwardedProto) {
    nextHeaders.set('x-forwarded-proto', forwardedProto);
  }

  return nextHeaders;
}

export { getBackendBaseUrl, getBackendTargetStatus, normalizeForwardedProto, sanitizeHeaders };

type ProxyAbortOrigin = 'proxy_deadline' | 'client_disconnect';
type ProxyRequestInit = RequestInit & {
  __timeout?: ReturnType<typeof setTimeout>;
  __detachDisconnect?: () => void;
  __abortOrigin?: () => ProxyAbortOrigin | undefined;
};

async function buildInit(
  request: NextRequest,
  backendBaseUrl: string,
  timeoutMs: number,
  overrideBody?: string | ArrayBuffer,
  cancelOnDisconnect = false,
): Promise<RequestInit> {
  const controller = new AbortController();
  let abortOrigin: ProxyAbortOrigin | undefined;
  const abort = (origin: ProxyAbortOrigin) => {
    if (controller.signal.aborted) return;
    abortOrigin = origin;
    controller.abort();
  };
  const timeout = setTimeout(() => abort('proxy_deadline'), timeoutMs);
  const disconnect = () => abort('client_disconnect');
  if (cancelOnDisconnect) {
    if (request.signal.aborted) disconnect();
    else request.signal.addEventListener('abort', disconnect, { once: true });
  }

  const body =
    request.method === 'GET' || request.method === 'HEAD' ? undefined : overrideBody;

  const init: ProxyRequestInit = {
    method: request.method,
    headers: sanitizeHeaders(request.headers, backendBaseUrl),
    body,
    cache: 'no-store',
    redirect: 'manual',
    signal: controller.signal,
    // @ts-expect-error Node/undici extension supported in Next runtime.
    duplex: body ? 'half' : undefined,
    next: { revalidate: 0 },
  };

  init.__timeout = timeout;
  init.__abortOrigin = () => abortOrigin;
  if (cancelOnDisconnect) {
    init.__detachDisconnect = () => request.signal.removeEventListener('abort', disconnect);
  }
  return init;
}

function getTimeoutHandle(init: RequestInit): ReturnType<typeof setTimeout> | undefined {
  return (init as RequestInit & { __timeout?: ReturnType<typeof setTimeout> }).__timeout;
}

function clearInitTimeout(init: RequestInit): void {
  const timeout = getTimeoutHandle(init);
  if (timeout !== undefined) {
    clearTimeout(timeout);
  }
  (init as ProxyRequestInit).__detachDisconnect?.();
}

function isRetryableProxyError(error: unknown): boolean {
  if (!(error instanceof Error)) {
    return false;
  }

  if (error.name === 'AbortError') {
    return true;
  }

  const errorWithCode = error as Error & { code?: string; cause?: { code?: string } };
  const code = errorWithCode.code || errorWithCode.cause?.code;
  return Boolean(code && RETRYABLE_PROXY_ERROR_CODES.has(code));
}

async function sleep(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

export async function proxyToBackend(
  request: NextRequest,
  upstreamPath: string,
  options?: {
    longTimeout?: boolean;
    retryAttempts?: number;
    retryDelayMs?: number;
    rawBody?: string;
    retryOnStatusCodes?: number[];
    // Disable for mutating execution endpoints to prevent replaying a POST.
    followRedirects?: boolean;
  },
): Promise<NextResponse> {
  const targetStatus = getBackendTargetStatus();
  if (targetStatus !== 'configured') {
    console.error('[BackendProxy] canonical_backend_configuration_invalid', {
      target_status: targetStatus,
    });
    return NextResponse.json(
      {
        detail: 'Canonical backend connection is not configured for this deployment.',
        error_code: 'BACKEND_TARGET_NOT_CONFIGURED',
      },
      { status: 503, headers: { 'cache-control': 'no-store' } },
    );
  }
  const backendBaseUrl = getBackendBaseUrl();
  const timeoutMs = options?.longTimeout ? LONG_TIMEOUT_MS : DEFAULT_TIMEOUT_MS;
  // An inbox wait holds an upstream subscription even though it is a GET.
  // Never replay it or follow a redirect; propagate the incoming disconnect.
  // Keep this policy in the canonical proxy so catch-all and other callers
  // cannot accidentally opt the wait back into generic read retries.
  const boundedWait = upstreamPath.replace(/\/+$/, '') === '/api/communications-center/inbox/wait';
  // Ordinary safe reads retain their existing retry behavior.
  const safeRead = !boundedWait && (request.method === 'GET' || request.method === 'HEAD');
  const retryAttempts = safeRead ? Math.max(1, options?.retryAttempts ?? 2) : 1;
  const retryDelayMs = Math.max(0, options?.retryDelayMs ?? 250);
  const retryOnStatusCodes = new Set(options?.retryOnStatusCodes ?? [502]);
  // Method-preserving redirects (307/308) are safe to follow for any method:
  // the backend canonicalizes collection paths that Next delivers without a
  // trailing slash. Method-rewriting redirects (301/302/303 on non-GET)
  // remain rejected, the bounded inbox wait never follows, and a caller can
  // still opt out entirely with followRedirects: false.
  const followRedirects = !boundedWait && (options?.followRedirects ?? true);
  const upstreamUrl = `${backendBaseUrl}${upstreamPath}${request.nextUrl.search}`;

  // Read the body once as raw bytes to preserve binary payloads (e.g. audio/wav
  // uploads) without UTF-8 corruption, while allowing reuse on safe retries.
  let capturedBody: string | ArrayBuffer | undefined;
  if (options?.rawBody !== undefined) {
    capturedBody = options.rawBody;
  } else if (request.method !== 'GET' && request.method !== 'HEAD') {
    if (typeof request.arrayBuffer === 'function') {
      const buffer = await request.arrayBuffer();
      capturedBody = buffer.byteLength > 0 ? buffer : undefined;
    } else {
      capturedBody = await request.text();
    }
  }

  let init = await buildInit(request, backendBaseUrl, timeoutMs, capturedBody, boundedWait);

  try {
    let upstream: Response | undefined;
    let lastError: unknown;

    for (let attempt = 1; attempt <= retryAttempts; attempt += 1) {
      try {
        if (boundedWait && init.signal?.aborted) throw new DOMException('Request cancelled', 'AbortError');
        upstream = await fetch(upstreamUrl, init);
        if (boundedWait && init.signal?.aborted) throw new DOMException('Request cancelled', 'AbortError');
        const shouldRetryStatus =
          retryOnStatusCodes.has(upstream.status) && attempt < retryAttempts;

        if (shouldRetryStatus) {
          clearInitTimeout(init);
          await sleep(retryDelayMs * attempt);
          init = await buildInit(request, backendBaseUrl, timeoutMs, capturedBody, boundedWait);
          continue;
        }

        lastError = undefined;
        break;
      } catch (error) {
        clearInitTimeout(init);
        lastError = error;

        // Our own request deadline is already exhausted. Repeating a
        // 30-second timeout can leave first-run/auth checks hanging for
        // multiple full deadlines. Preserve retries for fast, transient
        // failures on safe reads, but never restart a timed-out request.
        const deadlineExceeded = init.signal?.aborted === true;
        const canRetry = !deadlineExceeded &&
          isRetryableProxyError(error) && attempt < retryAttempts;
        if (!canRetry) {
          throw error;
        }

        await sleep(retryDelayMs * attempt);
        init = await buildInit(request, backendBaseUrl, timeoutMs, capturedBody, boundedWait);
      }
    }

    if (!upstream) {
      throw lastError instanceof Error ? lastError : new Error('Unknown proxy error');
    }

    // Follow redirects server-side to prevent internal Docker hostnames
    // (e.g. http://api:8000) from leaking to the browser via Location headers.
    const MAX_REDIRECTS = 5;
    let redirectCount = 0;
    while (
      followRedirects &&
      upstream.status >= 300 &&
      upstream.status < 400 &&
      upstream.headers.has('location') &&
      redirectCount < MAX_REDIRECTS &&
      (safeRead || upstream.status === 307 || upstream.status === 308)
    ) {
      redirectCount += 1;
      const locationHeader = upstream.headers.get('location')!;

      // Never reinterpret an external Location as a path on Karen's API.
      // Follow only redirects that resolve to the same canonical origin.
      let redirectUrl: string;
      try {
        const parsed = new URL(locationHeader, upstreamUrl);
        if (parsed.origin !== new URL(backendBaseUrl).origin ||
            parsed.username || parsed.password) {
          throw new Error('Backend redirect crossed the canonical origin');
        }
        redirectUrl = parsed.toString();
      } catch {
        // No credential-bearing request is sent to another origin or to a
        // rewritten backend path derived from an external redirect.
        clearInitTimeout(init);
        return NextResponse.json(
          { detail: 'Backend redirect rejected.', error_code: 'BACKEND_REDIRECT_REJECTED' },
          { status: 502, headers: { 'cache-control': 'no-store' } },
        );
      }

      // A redirect starts a new upstream request with its own deadline.
      // Clear the previous attempt first and retain the new deadline through
      // response-body consumption; otherwise a redirected timeout could leak
      // a timer and be incorrectly attributed to the original request.
      clearInitTimeout(init);
      init = await buildInit(request, backendBaseUrl, timeoutMs, capturedBody, boundedWait);
      upstream = await fetch(redirectUrl, init);
    }

    // A redirect without a safe, completed target is not an API result.
    // Do not return a stripped 3xx that a caller might misinterpret as success.
    if (upstream.status >= 300 && upstream.status < 400) {
      clearInitTimeout(init);
      return NextResponse.json(
        { detail: 'Backend redirect rejected.', error_code: 'BACKEND_REDIRECT_REJECTED' },
        { status: 502, headers: { 'cache-control': 'no-store' } },
      );
    }

    // Preserve raw binary response bytes (e.g. audio/wav synthesis output)
    // without UTF-8 text decoding corruption.
    const responseBody =
      typeof upstream.arrayBuffer === 'function'
        ? await upstream.arrayBuffer()
        : await upstream.text();
    if (boundedWait && init.signal?.aborted) throw new DOMException('Request cancelled', 'AbortError');
    const headers = new Headers(upstream.headers);
    clearInitTimeout(init);

    headers.delete('content-encoding');
    headers.delete('content-length');
    headers.delete('transfer-encoding');
    headers.delete('connection');
    // Remove any stale Location headers that point to internal Docker hosts
    headers.delete('location');
    headers.set('cache-control', 'no-store');

    return new NextResponse(responseBody, {
      status: upstream.status,
      headers,
    });
  } catch (error) {
    clearInitTimeout(init);

    // Preserve the first observed cancellation cause, including a browser
    // disconnect for bounded waits. Never expose the incoming abort reason.
    const abortOrigin = (init as ProxyRequestInit).__abortOrigin?.()
      ?? (isAbortError(error) ? 'upstream_or_transport' : 'not_aborted');
    // Some fetch/TLS errors embed the full upstream URL, including secrets.
    // Record structured error class only; never return or log raw causes.
    console.error('[BackendProxy] canonical_upstream_unavailable', {
      method: request.method,
      upstream_path: upstreamPath,
      error_type: isAbortError(error)
        ? 'AbortError'
        : error instanceof Error ? error.name : 'UnknownError',
      cause_code: safeCauseCode(error),
      abort_origin: abortOrigin,
      timeout_ms: timeoutMs,
      target_scope: backendTargetScope(backendBaseUrl),
      configuration_source: EXPLICIT_BACKEND_URL ? 'explicit' : 'default',
    });

    return NextResponse.json(
      {
        detail: 'Canonical backend is unavailable.',
        error: 'Backend connection failed',
        error_code: 'BACKEND_UPSTREAM_UNAVAILABLE',
      },
      { status: 502, headers: { 'cache-control': 'no-store' } },
    );
  }
}
