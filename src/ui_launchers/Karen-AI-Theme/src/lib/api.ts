"use client";

import type { AgentStepEvent, AgentStepEventType } from '@/lib/types';
import type { RuntimeProviderCatalogResponse } from '@/lib/model-runtime-inventory';
import { authService } from '@/lib/auth';
import { dispatchAuthInvalidated } from '@/lib/auth-events';
import { runCoordinatedRefresh } from '@/lib/auth-refresh-coordinator';

// API service for HTTP requests
const SAME_ORIGIN_API_BASE_URL = '';

export class ApiError extends Error {
  status: number;
  details?: unknown;
  retryAfterSeconds: number | null;

  constructor(status: number, message: string, details?: unknown, retryAfterSeconds: number | null = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.details = details;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** Optional identity fence for principal-owned requests, including retries. */
export type ApiPrincipalScope = Readonly<{ tenant_id: string; user_id: string; revision: number }>;

export function captureApiPrincipalScope(tenant_id: string, user_id: string): ApiPrincipalScope | null {
  const user = authService.getCurrentUser();
  if (!tenant_id || !user_id || user?.tenant_id !== tenant_id || user.user_id !== user_id) return null;
  return { tenant_id, user_id, revision: authService.getAuthenticationRevision() };
}

export function isCurrentApiPrincipalScope(scope: ApiPrincipalScope): boolean {
  const user = authService.getCurrentUser();
  return user?.tenant_id === scope.tenant_id && user.user_id === scope.user_id
    && authService.getAuthenticationRevision() === scope.revision;
}

export interface StreamEvent {
  type: 'status' | 'content' | 'error' | 'complete' | 'agent_step' | 'tool' | 'citation' | 'warning' | 'approval';
  content: string;
  correlation_id: string;
  metadata?: Record<string, unknown>;
  event_id?: string;
  sequence?: number;
  request_id?: string;
  response_id?: string;
  conversation_id?: string;
  timestamp?: string;
}

export interface StreamingMetrics {
  startTime: number;
  chunksReceived: number;
  totalBytes: number;
  lastChunkTime: number;
  connectionHealth: 'excellent' | 'good' | 'poor' | 'critical';
}

export type { AgentStepEvent, AgentStepEventType } from '@/lib/types';

export interface Citation {
  id: string;
  url: string;
  title: string;
  snippet: string;
  index: number;
  metadata?: Record<string, unknown>;
}

export interface AssistStreamCallbacks {
  onStatus?: (message: string, metadata?: Record<string, unknown>) => void;
  onContent?: (token: string) => void;
  onError?: (message: string, metadata?: Record<string, unknown>) => void;
  onComplete?: (metadata?: Record<string, unknown>, content?: string) => void;
  onDone?: () => void;
  onMetrics?: (metrics: StreamingMetrics) => void;
  onAgentStep?: (event: AgentStepEvent) => void;
  onCitationBundle?: (citations: Citation[]) => void;
  onApproval?: (message: string, metadata: Record<string, unknown>) => void;
}

class ApiClient {
  private readonly SESSION_MARKER_KEY = 'kari_session_expected';
  private readonly SESSION_WARNING_SHOWN_KEY = 'session_warning_shown';
  private readonly TOKEN_REFRESH_ATTEMPTED_KEY = 'token_refresh_attempted';
  private refreshInFlight: Promise<void> | null = null;

  private invalidateAuthSession(
    reason: 'terminal_401' | 'refresh_failed' | 'session_invalid',
  ): void {
    if (!this.isBrowser()) return;

    authService.clearAuth();
    localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);
    this.clearSessionWarningFlag();
    dispatchAuthInvalidated(reason);
  }

  private formatApiErrorMessage(payload: unknown, fallback: string): string {
    if (typeof payload === 'string') {
      const trimmed = payload.trim();
      return trimmed || fallback;
    }

    if (payload && typeof payload === 'object') {
      const record = payload as Record<string, unknown>;
      const preferredKeys = ['user_message', 'message', 'detail', 'error'];

      let preferredMessage = '';
      for (const key of preferredKeys) {
        const value = record[key];
        if (typeof value === 'string' && value.trim()) {
          preferredMessage = value.trim();
          break;
        }
      }

      const nestedError =
        record.error && typeof record.error === 'object'
          ? (record.error as Record<string, unknown>)
          : null;
      const errorType =
        nestedError && typeof nestedError.error_type === 'string'
          ? nestedError.error_type.trim()
          : '';
      const correlationId =
        nestedError && typeof nestedError.correlation_id === 'string'
          ? nestedError.correlation_id.trim()
          : '';

      if (preferredMessage) {
        const diagnosticParts = [
          errorType ? `type=${errorType}` : '',
          correlationId && correlationId !== 'unknown'
            ? `correlation=${correlationId}`
            : '',
        ].filter(Boolean);
        return diagnosticParts.length
          ? `${preferredMessage} [${diagnosticParts.join(', ')}]`
          : preferredMessage;
      }

      try {
        return JSON.stringify(payload);
      } catch {
        return fallback;
      }
    }

    if (payload == null) {
      return fallback;
    }

    return String(payload);
  }

  /** Preserve server-directed cooldown without treating a POST as replayable. */
  private parseRetryAfterSeconds(value: string | null): number | null {
    if (!value) return null;
    const numeric = Number(value);
    if (Number.isFinite(numeric) && numeric >= 0) return Math.ceil(numeric);
    const date = Date.parse(value);
    if (Number.isNaN(date)) return null;
    return Math.max(0, Math.ceil((date - Date.now()) / 1000));
  }

  private isTransientError(error: unknown): boolean {
    if (!(error instanceof Error)) return false;
    const msg = error.message;
    return (
      msg.includes('502') ||
      msg.includes('503') ||
      msg.includes('504') ||
      msg.includes('fetch') ||
      msg.includes('timeout') ||
      msg.includes('Database unavailable') ||
      msg.includes('Session not found in memory')
    );
  }

  private async sleep(ms: number): Promise<void> {
    await new Promise((resolve) => setTimeout(resolve, ms));
  }

  private async retryWithExponentialBackoff<T>(
    operation: () => Promise<T>,
    maxRetries: number = 3,
    baseDelay: number = 1000,
    shouldRetry: (error: unknown) => boolean
  ): Promise<T> {
    let lastError: unknown;
    for (let attempt = 0; attempt <= maxRetries; attempt++) {
      try {
        return await operation();
      } catch (error) {
        lastError = error;
        if (attempt < maxRetries && shouldRetry(error)) {
          const delay = baseDelay * Math.pow(2, attempt);
          console.log(`[ApiClient] Retrying after ${delay}ms (attempt ${attempt + 1}/${maxRetries + 1})`);
          await this.sleep(delay);
        } else {
          throw error;
        }
      }
    }
    throw lastError;
  }

  private isBrowser(): boolean {
    return typeof window !== 'undefined' && (!!window.document || !!window.navigator);
  }

  private forceBrowserRelativeApiUrl(url: string): string {
    if (!this.isBrowser()) {
      return url;
    }

    if (url.startsWith('/')) {
      return url;
    }

    // Handle protocol-relative URLs (//api:8000/api/auth/me)
    if (url.startsWith('//')) {
      const apiIndex = url.indexOf('/api/');
      if (apiIndex >= 0) {
        return url.slice(apiIndex);
      }
      return url;
    }

    try {
      const parsed = new URL(url, window.location.origin);
      return `${parsed.pathname}${parsed.search}${parsed.hash}`;
    } catch {
      const apiIndex = url.indexOf('/api/');
      if (apiIndex >= 0) {
        return url.slice(apiIndex);
      }
      return url;
    }
  }

  /**
   * Determine the preferred base URL.
   * In a browser context, we return an empty string to force relative paths
   * which are then handled by the Next.js local proxy.
   */
  private getPreferredBaseUrl(): string {
    if (this.isBrowser()) {
      const env = (process as unknown as { env?: Record<string, string> }).env || {};
      // If NEXT_PUBLIC_API_BASE_URL is explicitly set, use it for direct API calls
      if (env.NEXT_PUBLIC_API_BASE_URL) {
        console.log('[ApiClient] Browser context, using configured API URL');
        return env.NEXT_PUBLIC_API_BASE_URL.replace(/\/$/, '');
      }
      console.log('[ApiClient] Browser context, forcing relative URLs');
      return '';
    }

    // Server-side only
    const env = (process as unknown as { env?: Record<string, string> }).env || {};
    if (env.KAREN_DOCKER === 'true' || env.KARI_DOCKER === 'true' || 
        env.HOSTNAME?.includes('api') || env.HOSTNAME?.includes('web')) {
      return 'http://api:8000';
    }
    
    return (env.KAREN_BACKEND_URL || env.NEXT_PUBLIC_API_BASE_URL || env.API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '');
  }

  private getFallbackBaseUrl(preferredBaseUrl: string): string | null {
    if (this.isBrowser()) {
      return null;
    }

    const env = (process as unknown as { env?: Record<string, string> }).env || {};
    const configuredBackendUrl = (env.KAREN_BACKEND_URL || env.NEXT_PUBLIC_API_BASE_URL || '').replace(/\/$/, '');
    
    if (preferredBaseUrl === SAME_ORIGIN_API_BASE_URL) {
      return configuredBackendUrl || null;
    }
    
    return SAME_ORIGIN_API_BASE_URL || null;
  }

  private hasFallbackBaseUrl(baseUrl: string | null): baseUrl is string {
    return baseUrl !== null && baseUrl !== '';
  }

  /**
   * Build the final URL, ensuring that Docker-internal hostnames are stripped
   * when running in a browser context to avoid ERR_NAME_NOT_RESOLVED.
   */
  private buildUrl(baseUrl: string | null, endpoint: string): string {
    const normalizedEndpoint = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
    
    // Aggressive browser-side URL hardening
    if (this.isBrowser()) {
      const dockerHostPattern = /https?:\/\/(api|api-copilot|172\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|host\.docker\.internal)(:\d+)?/gi;
      
      let finalUrl = baseUrl ? `${baseUrl}${normalizedEndpoint}` : normalizedEndpoint;
      
      // If it's an absolute URL pointing to internal Docker hosts, strip it
      if (finalUrl.startsWith('http')) {
        finalUrl = finalUrl.replace(dockerHostPattern, '');
      }
      
      // If we are in the browser and the URL is still absolute to 'api', force it to relative
      if (finalUrl.includes('://api')) {
         finalUrl = finalUrl.substring(finalUrl.indexOf('/api/'));
      }

      // Ensure it starts with /api if it's a relative path to our backend
      if (!finalUrl.startsWith('http') && !finalUrl.startsWith('/')) {
        finalUrl = '/' + finalUrl;
      }
      
      return finalUrl;
    }

    // Server-side logic
    if (endpoint.startsWith('http://') || endpoint.startsWith('https://')) {
      return endpoint;
    }

    return `${baseUrl || ''}${normalizedEndpoint}`;
  }

  private shouldRetryWithSameOrigin(error: unknown): boolean {
    return this.isBrowser() && error instanceof TypeError;
  }

  private shouldRetryWithDirectBackend(response: Response, fallbackBaseUrl: string | null): boolean {
    return (
      this.isBrowser() &&
      this.hasFallbackBaseUrl(fallbackBaseUrl) &&
      response.status >= 500
    );
  }

  private shouldRetryMissingApiRoute(endpoint: string, response: Response, fallbackBaseUrl: string | null): boolean {
    return (
      this.isBrowser() &&
      this.hasFallbackBaseUrl(fallbackBaseUrl) &&
      endpoint.startsWith('/api/') &&
      response.status === 404
    );
  }

  private shouldRetryAssistServerError(endpoint: string, response: Response): boolean {
    return (
      this.isBrowser() &&
      endpoint === '/api/copilot/assist' &&
      response.status >= 500
    );
  }

  private hasSessionMarker(): boolean {
    if (typeof window === 'undefined') return false;
    try {
      return localStorage.getItem(this.SESSION_MARKER_KEY) === 'true';
    } catch {
      return false;
    }
  }

  private shouldPreferCookieSession(): boolean {
    return this.isBrowser() && this.hasSessionMarker();
  }

  private getTimeUntilTokenExpiry(token: string): number | null {
    try {
      const expTime = this.getTokenExpirationTime(token);
      if (!expTime) return null;
      return expTime - (Date.now() / 1000);
    } catch {
      return null;
    }
  }

  private shouldShowSessionWarning(token: string): boolean {
    const timeUntilExpiry = this.getTimeUntilTokenExpiry(token);
    if (!timeUntilExpiry) return false;

    // Show warning if expires within 30 minutes
    const warningThreshold = 30 * 60; // 30 minutes in seconds
    return timeUntilExpiry <= warningThreshold && timeUntilExpiry > 0;
  }

  private hasShownSessionWarning(): boolean {
    if (typeof window === 'undefined') return false;
    return localStorage.getItem(this.SESSION_WARNING_SHOWN_KEY) === 'true';
  }

  private markSessionWarningShown(): void {
    if (typeof window !== 'undefined') {
      localStorage.setItem(this.SESSION_WARNING_SHOWN_KEY, 'true');
    }
  }

  private clearSessionWarningFlag(): void {
    if (typeof window !== 'undefined') {
      localStorage.removeItem(this.SESSION_WARNING_SHOWN_KEY);
    }
  }

  public async checkSessionStatus(): Promise<{
    isValid: boolean;
    timeUntilExpiry: number | null;
    shouldShowWarning: boolean;
    isExpired: boolean;
  }> {
    try {
      const accessToken = localStorage.getItem('access_token');
      if (!accessToken) {
        return { isValid: false, timeUntilExpiry: null, shouldShowWarning: false, isExpired: true };
      }

      const timeUntilExpiry = this.getTimeUntilTokenExpiry(accessToken);
      const isExpired = this.isTokenExpired(accessToken);
      const shouldShowWarning = !isExpired && this.shouldShowSessionWarning(accessToken);

      return {
        isValid: !isExpired,
        timeUntilExpiry,
        shouldShowWarning,
        isExpired
      };
    } catch {
      return { isValid: false, timeUntilExpiry: null, shouldShowWarning: false, isExpired: true };
    }
  }

  private async getAuthHeaders(passive = false): Promise<Record<string, string>> {
    try {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json'
      };

      const accessToken = localStorage.getItem('access_token');
      if (passive) {
        // An optional notification wait must not rotate credentials, publish
        // session warnings or invalidate another request's auth state.
        if (accessToken) headers['Authorization'] = `Bearer ${accessToken}`;
        return headers;
      }

      if (accessToken) {
        const expTime = this.getTokenExpirationTime(accessToken);
        const now = Date.now() / 1000;
        const timeUntilExpiry = expTime ? expTime - now : 0;

        // Check for session warning
        if (timeUntilExpiry > 0 && timeUntilExpiry <= 1800 && !this.hasShownSessionWarning()) { // 30 minutes
          console.log('[ApiClient] Session expires soon, should show warning');
          // Dispatch custom event for UI to show session warning
          if (typeof window !== 'undefined') {
            window.dispatchEvent(new CustomEvent('sessionWarning', {
              detail: { timeUntilExpiry }
            }));
            this.markSessionWarningShown();
          }
        }

        // Refresh proactively if token expires within 10 minutes
        if (timeUntilExpiry > 0 && timeUntilExpiry <= 600) { // 10 minutes
          console.log('[ApiClient] Token expires soon, refreshing proactively');
          try {
            await this.refreshAccessToken();
            const newToken = localStorage.getItem('access_token');
            if (newToken) {
              headers['Authorization'] = `Bearer ${newToken}`;
              // Clear warning flag on successful refresh
              this.clearSessionWarningFlag();
            }
          } catch {
            console.warn('[ApiClient] Proactive token refresh failed');
            // Continue with current token, let backend handle expiry
            headers['Authorization'] = `Bearer ${accessToken}`;
          }
        } else if (this.isTokenExpired(accessToken)) {
          const hasRefreshToken = typeof window !== 'undefined' && Boolean(localStorage.getItem('refresh_token'));
          if (!hasRefreshToken) {
            console.warn('[ApiClient] Access token expired and no refresh token present');
            this.invalidateAuthSession('session_invalid');
            return headers;
          }
          console.log('[ApiClient] Access token expired, attempting refresh');
          try {
            await this.refreshAccessToken();
            const newToken = localStorage.getItem('access_token');
            if (newToken) {
              headers['Authorization'] = `Bearer ${newToken}`;
            }
          } catch (error) {
            console.warn('[ApiClient] Token refresh failed during expiry check');
            
            if (this.isTransientError(error)) {
              console.warn('[ApiClient] Transient failure during token refresh. Preserving local auth state.');
              headers['Authorization'] = `Bearer ${accessToken}`; // Try with current token anyway
            } else {
              // Terminal failure is routed through the shared auth owner.
              this.invalidateAuthSession('refresh_failed');
            }
            return headers;
          }
        } else {
          console.log('[ApiClient] Using access token for Authorization header');
          headers['Authorization'] = `Bearer ${accessToken}`;
        }
      } else {
        console.log('[ApiClient] No access token available; relying on cookie session if present');
      }
      return headers;
    } catch {
      return { 'Content-Type': 'application/json' };
    }
  }

  private isTokenExpired(token: string): boolean {
    try {
      const payload = JSON.parse(atob(token.split('.')[1]));
      // Consider token expired if it expires within the next 5 minutes
      const bufferTime = 5 * 60; // 5 minutes in seconds
      return (payload.exp - bufferTime) < Date.now() / 1000;
    } catch {
      return true;
    }
  }

  private getTokenExpirationTime(token: string): number | null {
    try {
      const payload = JSON.parse(atob(token.split('.')[1]));
      return payload.exp;
    } catch {
      return null;
    }
  }

  private async refreshAccessToken(): Promise<void> {
    // Share a single credential-rotating request across concurrent API calls.
    if (this.refreshInFlight) return this.refreshInFlight;

    const refresh = runCoordinatedRefresh(async () => {
      await this.executeRefreshAccessToken();
      return localStorage.getItem('access_token') || '';
    }).then(() => undefined);
    this.refreshInFlight = refresh;
    try {
      await refresh;
    } finally {
      if (this.refreshInFlight === refresh) this.refreshInFlight = null;
    }
  }

  private async executeRefreshAccessToken(): Promise<void> {
    try {
      const refreshToken = typeof window !== 'undefined' ? localStorage.getItem('refresh_token') : null;
      if (!refreshToken) throw new Error('No refresh token available');

      const sendRefresh = async (baseUrl: string | null): Promise<Response> =>
        fetch(this.buildUrl(baseUrl, '/api/auth/refresh'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify({ refresh_token: refreshToken }),
        });

      // Refresh is a credential-rotating POST. A lost response may follow
      // successful token rotation, so never replay it at a fallback origin.
      const response = await sendRefresh(this.getPreferredBaseUrl());

      if (!response.ok) {
        const errorText = await response.text().catch(() => 'Token refresh failed');
        throw new Error(`Token refresh failed: ${response.status} ${errorText}`);
      }

      const data = await response.json();
      if (typeof data.access_token !== 'string' || !data.access_token.trim() ||
          typeof data.refresh_token !== 'string' || !data.refresh_token.trim() ||
          data.refresh_token === refreshToken) {
        throw new Error('Invalid refresh response: missing or unrotated token pair');
      }

      // A late refresh response must never restore a logged-out or changed session.
      if (localStorage.getItem('refresh_token') !== refreshToken) {
        throw new Error('Refresh session changed during request');
      }
      // Persist the rotated pair synchronously. Keeping the consumed refresh
      // credential would trigger the backend's replay detector on next refresh.
      localStorage.setItem('refresh_token', data.refresh_token);
      localStorage.setItem('access_token', data.access_token);
      // Clear any refresh attempt flags on success
      localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);
      this.clearSessionWarningFlag();
    } catch (error) {
      const isMissingToken = error instanceof Error && error.message === 'No refresh token available';
      if (isMissingToken) {
        console.warn('[ApiClient] Token refresh skipped: No refresh token in storage.');
      } else if (this.isTransientError(error)) {
        console.warn('[ApiClient] Token refresh temporarily unavailable');
      } else {
        console.error('[ApiClient] Token refresh failed');
      }
      // Do not clear auth state here; callers decide how to handle 401.
      // This prevents accidental hard logout during transient refresh issues.
      throw error;
    }
  }

  private async request<T>(
    endpoint: string,
    init: RequestInit = {},
    skipAuth: boolean = false,
    responseKind: 'json' | 'blob' = 'json',
    principalScope?: ApiPrincipalScope,
    boundedWait = false,
    maxResponseBytes?: number,
  ): Promise<T> {
    const assertScope = () => {
      if (boundedWait && init.signal?.aborted) throw new DOMException('Request cancelled', 'AbortError');
      if (principalScope && !isCurrentApiPrincipalScope(principalScope)) throw new Error('Authenticated request scope changed');
    };
    const send = async (baseUrl: string | null): Promise<Response> => {
      assertScope();
      const authHeaders = skipAuth ? {} : await this.getAuthHeaders(boundedWait);
      assertScope();
      const requestHeaders = {
        ...authHeaders,
        ...((init.headers as Record<string, string> | undefined) || {}),
      };
      // Let fetch assign the multipart boundary. The canonical auth headers
      // default to JSON for ordinary requests, which breaks FormData uploads.
      if (init.body instanceof FormData) {
        delete requestHeaders['Content-Type'];
      }

      const url = this.forceBrowserRelativeApiUrl(this.buildUrl(baseUrl, endpoint));
      // Targets and exception messages can contain private query values or credentials.
      // Log only fixed transport diagnostics; leave fetch and caller errors unchanged.
      console.log('[ApiClient] Request dispatched');
      
      try {
        const result = await fetch(url, {
          ...init,
          ...(principalScope ? { cache: 'no-store' as const } : {}),
          ...(boundedWait ? { redirect: 'error' as const } : {}),
          headers: requestHeaders,
          credentials: 'include',
        });
        assertScope();
        return result;
      } catch (err) {
        const aborted =
          Boolean(init.signal?.aborted) ||
          (typeof err === 'object' &&
            err !== null &&
            'name' in err &&
            (err as { name?: unknown }).name === 'AbortError');
        if (!aborted) {
          console.error('[ApiClient] Network request failed');
        }
        throw err;
      }
    };

    // Only idempotent reads may be retried or sent to a fallback origin.
    // A mutation might have committed before a proxy/network reply failed.
    const safeRead = !boundedWait && (!init.method || ['GET', 'HEAD'].includes(init.method.toUpperCase()));
    const preferredBaseUrl = boundedWait ? SAME_ORIGIN_API_BASE_URL : this.getPreferredBaseUrl();
    const fallbackBaseUrl: string | null = this.getFallbackBaseUrl(preferredBaseUrl) || null;

    let response: Response;
    try {
      response = await send(preferredBaseUrl);
    } catch (error) {
      if (!safeRead || !this.shouldRetryWithSameOrigin(error) || !this.hasFallbackBaseUrl(fallbackBaseUrl)) throw error;
      response = await send(fallbackBaseUrl);
    }

    // Logic for retries (500s or 404s on API routes)
    if (safeRead && (this.shouldRetryWithDirectBackend(response, fallbackBaseUrl) ||
        this.shouldRetryMissingApiRoute(endpoint, response, fallbackBaseUrl))) {
      response = await send(fallbackBaseUrl);
    }

    // A bounded wait is optional: no credential mutation, retry, or fallback
    // even when a previously valid session has expired. Normal inbox GET owns
    // the existing refresh/reconciliation behavior.
    if (boundedWait) {
      assertScope();
      // Settle the bounded transport only after the complete response has
      // been consumed. Never parse or expose denial details to the caller.
      if (maxResponseBytes !== undefined) {
        if (!response.ok || !response.body) {
          await response.body?.cancel().catch(() => {});
          assertScope();
          throw new ApiError(response.status, 'Private read unavailable');
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8', { fatal: true });
        let bytes = 0;
        let body = '';
        try {
          while (true) {
            assertScope();
            const chunk = await reader.read();
            assertScope();
            if (chunk.done) break;
            bytes += chunk.value.byteLength;
            if (bytes > maxResponseBytes) throw new Error('Private response exceeds its byte bound');
            body += decoder.decode(chunk.value, { stream: true });
          }
          body += decoder.decode();
          assertScope();
          return JSON.parse(body) as T;
        } catch (error) {
          await reader.cancel().catch(() => {});
          throw error;
        } finally {
          reader.releaseLock();
        }
      }
      const text = await response.text();
      assertScope();
      if (!response.ok) throw new ApiError(response.status, 'Inbox invalidation unavailable');
      return (text ? JSON.parse(text) : undefined) as T;
    }

    // 401 Handling - Only attempt refresh if request was authenticated and refresh token is present
    if (response.status === 401) {
      if (!safeRead) {
        // Never refresh and replay an already-sent mutation. Surface the
        // unauthorized response to the caller as a terminal error below.
      } else if (skipAuth) {
        console.warn('[ApiClient] Unauthenticated request received 401');
      } else {
        const hasRefreshToken = typeof window !== 'undefined' && Boolean(localStorage.getItem('refresh_token'));
        const hasTriedRefresh = localStorage.getItem(this.TOKEN_REFRESH_ATTEMPTED_KEY) === 'true';

        if (hasRefreshToken && !hasTriedRefresh) {
          console.log('[ApiClient] 401 received, attempting token refresh');
          localStorage.setItem(this.TOKEN_REFRESH_ATTEMPTED_KEY, 'true');

          try {
            await this.refreshAccessToken();
            // Retry the original request with new token
            response = await send(preferredBaseUrl);
            if (this.shouldRetryWithDirectBackend(response, fallbackBaseUrl) ||
                this.shouldRetryMissingApiRoute(endpoint, response, fallbackBaseUrl)) {
              response = await send(fallbackBaseUrl);
            }

            // Clear the refresh attempt flag on success
            if (response.ok) {
              localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);
            }
          } catch (refreshError) {
            assertScope();
            if (this.isTransientError(refreshError)) {
              console.warn('[ApiClient] Token refresh failed due to transient/degraded state. Preserving auth state.');
              // Let it fall through to the normal error handling below, don't clear auth
              localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);
            } else {
              console.warn('[ApiClient] Token refresh failed for 401, redirecting to login');
              localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);

              this.invalidateAuthSession('refresh_failed');
              return undefined as T;
            }
          }
        } else {
          // Already tried refresh or no refresh token available
          console.warn('[ApiClient] 401 received with no refresh token or after terminal refresh attempt');
          localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);

          this.invalidateAuthSession('terminal_401');
          return undefined as T;
        }
      }
    } else {
      // Clear refresh attempt flag on non-401 responses
      localStorage.removeItem(this.TOKEN_REFRESH_ATTEMPTED_KEY);
    }

    // 500 Retry for Copilot Assist
    if (!response.ok && safeRead && this.shouldRetryAssistServerError(endpoint, response)) {
      await this.sleep(250);
      response = await send(preferredBaseUrl);
    }

    // Only reads can be replayed after an ambiguous 502. A draft CAS PUT,
    // task POST, or any other mutation may have committed before its receipt
    // was lost. Replaying it can create false 409 conflicts or duplicate work.
    if (response.status === 502 && safeRead) {
      console.log('[ApiClient] 502 Bad Gateway detected, retrying with backoff for startup timing');
      await this.sleep(2000); // Wait 2s before retry
      try {
        response = await send(preferredBaseUrl);
        if (this.shouldRetryWithDirectBackend(response, fallbackBaseUrl) ||
            this.shouldRetryMissingApiRoute(endpoint, response, fallbackBaseUrl)) {
          response = await send(fallbackBaseUrl);
        }
      } catch {
        console.warn('[ApiClient] Retry after 502 failed');
        // Continue with original 502 response for error handling
      }
    }

    assertScope();
    if (!response.ok) {
      const rawText = await response.text().catch(() => '');
      assertScope();
      let errorData: Record<string, unknown> = {};
      try {
        errorData = JSON.parse(rawText);
      } catch {
        errorData = { detail: rawText.trim() };
      }
      const fallbackMessage = `HTTP ${response.status}: ${response.statusText}`;
      const errorPayload = errorData.detail ?? errorData.message ?? errorData.error ?? rawText;

      const isDegradedMode = 
        errorData.degraded_mode === true ||
        (errorData.metadata && (errorData.metadata as Record<string, unknown>).degraded_mode === true) ||
        response.headers.get('x-degraded-mode') === 'true';

      // Handle 401 errors by redirecting to login
      if (response.status === 401 && typeof window !== 'undefined') {
        if (!isDegradedMode && safeRead) {
          console.warn('[ApiClient] Authentication failed; invalidating shared auth state');
          this.invalidateAuthSession('terminal_401');
          return undefined as T;
        } else {
          // Mutations are never replayed after a 401. An explicit human
          // action is required to reissue a request after reauthentication.
          if (!isDegradedMode) this.invalidateAuthSession('terminal_401');
          throw new ApiError(
            response.status,
            this.formatApiErrorMessage(errorData, fallbackMessage),
            errorData,
          );
        }
      }

      // Provide user-friendly message for 502 Bad Gateway (startup timing)
      const errorMessage = response.status === 502
        ? 'The backend service is starting up. Please wait a moment and try again.'
        : this.formatApiErrorMessage(errorPayload, fallbackMessage);

      throw new ApiError(
        response.status,
        errorMessage,
        errorData,
        response.status === 429
          ? this.parseRetryAfterSeconds(response.headers.get('Retry-After'))
          : null,
      );
    }

    if (response.status === 204) return undefined as T;
    if (responseKind === 'blob') {
      const blob = await response.blob();
      assertScope();
      return blob as T;
    }
    const text = await response.text();
    assertScope();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  /**
   * Get the unified provider catalog from the backend.
   * This is the single source of truth for all provider/model selection UI.
   */
  async getRuntimeProviderCatalog(): Promise<RuntimeProviderCatalogResponse> {
    return this.get('/api/runtime/providers');
  }

  /** List only backend-verified, per-user approved speech engines. */
  async getVoiceEngineCatalog(): Promise<import('./voice-capabilities').VoiceCatalog> {
    const result = await this.get<unknown>('/api/voice/engines');
    const { parseVoiceCatalog } = await import('./voice-capabilities');
    return parseVoiceCatalog(result);
  }

  /** Persist a voice choice through the existing authenticated user record. */
  async getVoiceSelection(): Promise<import('./voice-capabilities').VoiceSelectionResponse> {
    const result = await this.get<unknown>('/api/settings/voice');
    const { parseVoiceSelection } = await import('./voice-capabilities');
    return parseVoiceSelection(result);
  }

  async setVoiceSelection(
    engineId: string | null,
    voiceId: string | null,
  ): Promise<import('./voice-capabilities').VoiceSelectionResponse> {
    const result = await this.put<unknown>('/api/settings/voice', {
      engine_id: engineId,
      voice_id: voiceId,
    });
    const { parseVoiceSelection } = await import('./voice-capabilities');
    const response = parseVoiceSelection(result);
    if (
      !result || typeof result !== 'object' ||
      (result as Record<string, unknown>).status !== 'success' ||
      response.voice.engine_id !== engineId ||
      response.voice.voice_id !== voiceId
    ) {
      throw new Error('Karen did not acknowledge the requested voice preference');
    }
    return response;
  }

  /** One binary response; authorization, refresh and errors use the same client. */
  async synthesizeLocalVoice(
    engineId: string,
    voiceId: string,
    text: string,
    signal?: AbortSignal,
  ): Promise<Blob> {
    if (!/^[a-z][a-z0-9-]{0,49}$/.test(engineId) ||
        !/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(voiceId) ||
        !text.trim() || text.length > 2000) {
      throw new Error('Invalid speech request');
    }
    const output = await this.request<Blob>(
      '/api/voice/engines/' + encodeURIComponent(engineId) + '/synthesis',
      {
        method: 'POST',
        body: JSON.stringify({ text, voice_id: voiceId }),
        signal,
        headers: { 'Content-Type': 'application/json' },
      },
      false,
      'blob',
    );
    if (!(output instanceof Blob) ||
        !output.type.startsWith('audio/wav') ||
        output.size < 44 || output.size > 16 * 1024 * 1024) {
      throw new Error('Local speech engine returned no verified WAV audio');
    }
    return output;
  }

  async transcribeLocalAudio(wav: Blob, durationSeconds: number, signal?: AbortSignal): Promise<{
    text: string; engine: string; language: string | null;
  }> {
    if (wav.size <= 0 || wav.size > 16 * 1024 * 1024 ||
        !Number.isFinite(durationSeconds) || durationSeconds <= 0 || durationSeconds > 120) {
      throw new Error("Audio exceeds local transcription limits");
    }
    const response = await this.request<{ text: string; engine: string; language: string | null }>(
      "/api/voice/transcriptions", {
        method: "POST",
        body: wav,
        signal,
        headers: {
          "Content-Type": "audio/wav",
          "X-Audio-Duration-Seconds": String(durationSeconds),
        },
      },
    );
    if (!response || typeof response.text !== "string" || !response.text.trim() ||
        typeof response.engine !== "string" || !response.engine.trim()) {
      throw new Error("Local transcription returned no verified transcript");
    }
    return response;
  }

  async get<T>(endpoint: string, principalScope?: ApiPrincipalScope): Promise<T> {
    return this.request<T>(endpoint, {}, false, 'json', principalScope);
  }

  /** Global feedback feature hint, never authorization for an individual response. */
  async readResponseFeedbackCapabilities(
    principalScope: ApiPrincipalScope, signal: AbortSignal,
  ): Promise<unknown> {
    if (!this.isBrowser() || !principalScope || !signal) {
      throw new Error('Authenticated feedback capability request required');
    }
    return this.request<unknown>(
      '/api/chat/ag-ui/feedback/capabilities',
      { method: 'GET', signal }, false, 'json', principalScope, true, 4096,
    );
  }

  /** Feedback readback: explicit principal, bounded response, no automatic replay. */
  async readResponseFeedback(
    conversationId: string, assistantMessageId: string,
    principalScope: ApiPrincipalScope, signal: AbortSignal,
  ): Promise<unknown> {
    const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
    if (!this.isBrowser() || !principalScope || !signal ||
        !uuid.test(conversationId) || !uuid.test(assistantMessageId)) {
      throw new Error('Invalid response feedback request');
    }
    return this.request<unknown>(
      '/api/chat/ag-ui/feedback/' + conversationId + '/' + assistantMessageId,
      { method: 'GET', signal }, false, 'json', principalScope, true, 4096,
    );
  }

  /** Explicit private read: no refresh/retry/fallback, and fence the original principal. */
  async readHistoricalAttachmentText(
    threadId: string, messageId: string, ordinal: number,
    principalScope: ApiPrincipalScope, signal: AbortSignal,
  ): Promise<unknown> {
    const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
    if (!this.isBrowser() || !principalScope || !signal ||
        !uuid.test(threadId) || !uuid.test(messageId) ||
        !Number.isInteger(ordinal) || ordinal < 1 || ordinal > 12) {
      throw new Error('Invalid historical attachment request');
    }
    return this.request<unknown>(
      '/api/artifacts/history/' + threadId + '/' + messageId + '/' + ordinal + '/text',
      { method: 'GET', signal }, false, 'json', principalScope, true, 400 * 1024,
    );
  }

  /** Read-only discovery, fenced to the original authenticated browser session. */
  async discoverOwnerUploadDestinations(principalScope: ApiPrincipalScope, signal: AbortSignal): Promise<unknown> {
    if (!this.isBrowser() || !principalScope || !signal) throw new Error('Authenticated browser discovery required');
    return this.request<unknown>('/api/artifacts/upload/destinations', {
      method: 'GET', signal,
    }, false, 'json', principalScope, true, 4096);
  }

  async waitForInboxInvalidation(principalScope: ApiPrincipalScope, signal: AbortSignal): Promise<unknown> {
    if (!this.isBrowser() || !principalScope || !signal) throw new Error('Authenticated browser wait required');
    return this.request<unknown>('/api/communications-center/inbox/wait', {
      method: 'GET', signal,
    }, false, 'json', principalScope, true);
  }

  async getUnauthenticated<T>(endpoint: string): Promise<T> {
    return this.request<T>(endpoint, {}, true);
  }

  async post<T>(endpoint: string, data?: unknown, init: RequestInit = {}, principalScope?: ApiPrincipalScope): Promise<T> {
    return this.request<T>(endpoint, {
      ...init,
      method: 'POST',
      body: data ? JSON.stringify(data) : undefined
    }, false, 'json', principalScope);
  }

  async put<T>(endpoint: string, data?: unknown, init: RequestInit = {}, principalScope?: ApiPrincipalScope): Promise<T> {
    return this.request<T>(endpoint, {
      ...init,
      method: 'PUT',
      body: data === undefined ? undefined : JSON.stringify(data)
    }, false, 'json', principalScope);
  }

  async patch<T>(endpoint: string, data?: unknown, init: RequestInit = {}, principalScope?: ApiPrincipalScope): Promise<T> {
    return this.request<T>(endpoint, {
      ...init,
      method: 'PATCH',
      body: data ? JSON.stringify(data) : undefined,
    }, false, 'json', principalScope);
  }

  async delete<T>(endpoint: string, data?: unknown, init: RequestInit = {}, principalScope?: ApiPrincipalScope): Promise<T> {
    return this.request<T>(endpoint, {
      ...init,
      method: 'DELETE',
      body: data === undefined ? undefined : JSON.stringify(data),
    }, false, 'json', principalScope);
  }

  async postFormData<T>(endpoint: string, data: FormData): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'POST',
      body: data,
    });
  }

  async postStream(
    endpoint: string,
    data?: unknown,
    callbacks?: AssistStreamCallbacks,
    signal?: AbortSignal,
  ): Promise<void> {
    const preferredBaseUrl = this.getPreferredBaseUrl();
    const url = this.forceBrowserRelativeApiUrl(this.buildUrl(preferredBaseUrl, endpoint));

    // Streaming configuration
    // Local runtimes (ollama/local GGUF) can take a while to emit first tokens.
    const STREAMING_TIMEOUT = 300000; // 5 minutes total
    const FIRST_CONTENT_TIMEOUT = 360000; // 6 minutes for model warmup/status-only phases
    const CHUNK_TIMEOUT = 120000; // 120 seconds between content chunks once content starts
    let timeoutId: NodeJS.Timeout;
    let heartbeatId: NodeJS.Timeout;
    let lastChunkTime = Date.now();
    let lastContentChunkTime = Date.now();
    let collectedContent = '';
    let chunksReceived = 0;
    let contentChunksReceived = 0;
    let statusEventsReceived = 0;
    let lastStatusEventTime = Date.now();
    let totalBytes = 0;
    let streamAbortReason: string | null = null;
    let malformedEvents = 0;
    const streamController = new AbortController();
    let externalAbortListener: (() => void) | null = null;

    if (signal) {
      if (signal.aborted) {
        streamController.abort();
      } else {
        externalAbortListener = () => streamController.abort();
        signal.addEventListener('abort', externalAbortListener, { once: true });
      }
    }

    const abortStreamWithReason = (reason: string) => {
      if (!streamAbortReason) {
        streamAbortReason = reason;
        callbacks?.onError?.(reason);
      }
      if (!streamController.signal.aborted) {
        streamController.abort();
      }
    };

    // Initialize metrics
    const startTime = Date.now();
    const metrics: StreamingMetrics = {
      startTime,
      chunksReceived: 0,
      totalBytes: 0,
      lastChunkTime: startTime,
      connectionHealth: 'excellent',
    };

    const updateMetrics = () => {
      const now = Date.now();
      const timeSinceLastChunk = now - lastChunkTime;
      
      // Update connection health based on chunk reception
      if (timeSinceLastChunk > CHUNK_TIMEOUT * 2) {
        metrics.connectionHealth = 'critical';
      } else if (timeSinceLastChunk > CHUNK_TIMEOUT) {
        metrics.connectionHealth = 'poor';
      } else if (timeSinceLastChunk > CHUNK_TIMEOUT / 2) {
        metrics.connectionHealth = 'good';
      } else {
        metrics.connectionHealth = 'excellent';
      }
      
      metrics.lastChunkTime = now;
      callbacks?.onMetrics?.(metrics);
    };

    const setupTimeouts = () => {
      timeoutId = setTimeout(() => {
        cleanup();
        abortStreamWithReason('Stream timeout - total session exceeded limit');
      }, STREAMING_TIMEOUT);

      heartbeatId = setInterval(() => {
        const now = Date.now();

        // Warmup guard:
        // 1) If there are no status or content events for too long, abort.
        // 2) If status events are arriving, allow longer warmup and only abort on silence.
        if (contentChunksReceived === 0) {
          const warmupExceeded = now - startTime > FIRST_CONTENT_TIMEOUT;
          if (warmupExceeded && statusEventsReceived === 0) {
            cleanup();
            abortStreamWithReason('Stream warmup timeout - no stream progress received');
            return;
          }

          if (statusEventsReceived > 0 && now - lastStatusEventTime > CHUNK_TIMEOUT) {
            cleanup();
            abortStreamWithReason('Stream stalled during warmup - no status updates received');
            return;
          }
        }

        // Stall guard: once content starts, enforce no-content-chunk timeout.
        if (contentChunksReceived > 0 && now - lastContentChunkTime > CHUNK_TIMEOUT) {
          cleanup();
          abortStreamWithReason('Stream stalled - no content chunks received');
        }
      }, 1000);
    };

    const cleanup = () => {
      clearTimeout(timeoutId);
      clearInterval(heartbeatId);
      if (signal && externalAbortListener) {
        signal.removeEventListener('abort', externalAbortListener);
        externalAbortListener = null;
      }
    };

    const sendStreamRequest = async (): Promise<Response> => {
      const authHeaders = await this.getAuthHeaders();
      return fetch(url, {
        method: 'POST',
        headers: {
          ...authHeaders,
          'Accept': 'text/event-stream',
          'Cache-Control': 'no-cache',
        },
        credentials: 'include',
        body: data ? JSON.stringify(data) : undefined,
        signal: streamController.signal,
      });
    };

    let response = await sendStreamRequest();
    if (response.status === 401) {
      try {
        await this.refreshAccessToken();
        response = await sendStreamRequest();
      } catch {
        // Keep original 401 response path below.
      }
    }

    if (!response.ok) {
      cleanup();
      const rawText = await response.text().catch(() => '');
      let errorData: Record<string, unknown> = {};
      try {
        errorData = JSON.parse(rawText);
      } catch {
        errorData = { detail: rawText.trim() };
      }
      throw new ApiError(
        response.status,
        this.formatApiErrorMessage(errorData, `HTTP ${response.status}: ${response.statusText}`),
        errorData,
      );
    }

    const reader = response.body?.getReader();
    if (!reader) {
      cleanup();
      throw new ApiError(0, 'No readable stream available');
    }

    const decoder = new TextDecoder();
    let buffer = '';
    const streamCorrelationId = response.headers.get('x-correlation-id') || undefined;
    const reportIncompleteStream = (reason: string) => {
      callbacks?.onError?.(reason, {
        error_code: 'CHAT_STREAM_INCOMPLETE',
        error_type: 'IncompleteStream',
        correlation_id: streamCorrelationId,
        chunks_received: chunksReceived,
        content_chunks_received: contentChunksReceived,
        status_events_received: statusEventsReceived,
        malformed_events: malformedEvents,
      });
    };

    setupTimeouts();

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        lastChunkTime = Date.now();
        chunksReceived++;
        totalBytes += value?.length || 0;
        
        // Update metrics
        metrics.chunksReceived = chunksReceived;
        metrics.totalBytes = totalBytes;
        updateMetrics();

        buffer += decoder.decode(value, { stream: true });

        const lines = buffer.split('\n');
        buffer = lines.pop() || '';

        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed || !trimmed.startsWith('data:')) continue;

          const payload = trimmed.slice(5).trimStart();
          if (payload === '[DONE]') {
            // A DONE sentinel without a terminal complete/error/approval
            // event is a truncated stream, not a successful model answer.
            reportIncompleteStream('Stream closed before the runtime sent a completion event');
            return;
          }

          let parsed: StreamEvent;
          try {
            parsed = JSON.parse(payload);
          } catch {
            malformedEvents++;
            continue;
          }

          switch (parsed.type) {
            case 'status':
              statusEventsReceived++;
              lastStatusEventTime = Date.now();
              callbacks?.onStatus?.(parsed.content, parsed.metadata);
              break;
            case 'content':
              collectedContent += parsed.content;
              lastContentChunkTime = Date.now();
              contentChunksReceived++;
              if (collectedContent.length > 100000) {
                collectedContent = collectedContent.slice(-50000);
              }
              callbacks?.onContent?.(parsed.content);
              break;
            case 'agent_step': {
              const metadata = parsed.metadata || {};
              const eventType = String(
                metadata.event_type || metadata.type || 'agent_step_completed',
              ) as AgentStepEventType;
              callbacks?.onAgentStep?.({
                type: eventType,
                step_id: String(metadata.step_id || parsed.event_id || ''),
                action_type: typeof metadata.action_type === 'string'
                  ? metadata.action_type
                  : undefined,
                correlation_id: parsed.correlation_id,
                timestamp: parsed.timestamp,
                metadata,
              });
              break;
            }
            case 'tool': {
              const metadata = parsed.metadata || {};
              const phase = String(metadata.phase || metadata.status || '').toLowerCase();
              callbacks?.onAgentStep?.({
                type: phase === 'started'
                  ? 'tool_execution_started'
                  : 'tool_execution_completed',
                step_id: String(metadata.step_id || parsed.event_id || ''),
                action_type: typeof metadata.action_type === 'string'
                  ? metadata.action_type
                  : undefined,
                correlation_id: parsed.correlation_id,
                timestamp: parsed.timestamp,
                metadata,
              });
              break;
            }
            case 'citation': {
              const metadata = parsed.metadata || {};
              const citations = Array.isArray(metadata.citations)
                ? metadata.citations as Citation[]
                : [];
              callbacks?.onCitationBundle?.(citations);
              break;
            }
            case 'approval':
              callbacks?.onApproval?.(
                parsed.content || 'Approval required',
                parsed.metadata || {},
              );
              break;
            case 'error':
              cleanup();
              callbacks?.onError?.(parsed.content, parsed.metadata);
              return;
            case 'warning':
              callbacks?.onStatus?.(parsed.content, parsed.metadata);
              break;
            case 'complete':
              cleanup();
              callbacks?.onComplete?.(parsed.metadata, parsed.content);
              return;
          }
        }
      }
      // The stream may close on a proxy disconnect, or after a partial SSE
      // record. A clean read() EOF is not proof of successful generation.
      reportIncompleteStream(
        buffer.trim()
          ? 'Stream ended with an incomplete SSE event'
          : 'Stream ended without a runtime completion event',
      );
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError' && streamAbortReason) {
        // Timeout/stall aborts are surfaced via onError callback above.
        return;
      }
      throw error;
    } finally {
      cleanup();
      reader.releaseLock();
    }
  }

  /**
   * Check if the backend is healthy and ready to accept requests.
   * Useful for handling startup timing issues.
   */
  async healthCheck(): Promise<boolean> {
    try {
      await this.getUnauthenticated('/api/health');
      return true;
    } catch {
      return false;
    }
  }
}

export const apiClient = new ApiClient();
export default apiClient;
