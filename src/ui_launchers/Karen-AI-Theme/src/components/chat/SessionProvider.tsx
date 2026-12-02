"use client";

import { useState, useRef, useEffect, useCallback, useMemo, createContext, useContext } from "react";
import type { ReactNode } from "react";
import type { ChatMessage, ConversationResponse } from "@/lib/types";
import type { SuggestedAction } from "@/lib/agent-ui/service";
import { ApiError, apiClient } from "@/lib/api";

const createSessionId = (): string => {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  throw new Error("Secure conversation ID generation is unavailable");
};

const removeSessionState = (sessionId: string): void => {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(`karen.chat.session_state.${sessionId}`);
  } catch {
    // Server-side conversation deletion remains authoritative.
  }
};

// Session Management Types
export interface Session {
  id: string;
  title: string;
  createdAt: Date;
  updatedAt: Date;
  messageCount: number;
  isActive: boolean;
  lastMessage?: string;
  runtimeSessionId?: string;
  titleSource?: 'default' | 'generated' | 'user';
  rawUpdatedAt?: string;
  summary?: string | null;
  isArchived?: boolean;
}

interface ConversationApiResponse {
  conversations: Array<{
    id: string;
    title?: string;
    created_at: string;
    updated_at: string;
    is_active?: boolean;
    message_count?: number;
    messages?: Array<{ content: string }>;
    last_message?: string;
    session_id?: string;
    summary?: string | null;
    metadata?: {
      title_source?: string;
      title_revision?: number;
    };
  }>;
  total_count: number;
  has_more: boolean;
}

export type SessionDeletionOutcome =
  | { deleted: false; replacementCreated: null; historyRefreshed: null }
  | { deleted: true; replacementCreated: boolean | null; historyRefreshed: boolean };

interface SessionContextType {
  /** True for a server-approved, explicitly pinned conversation identity. */
  strictInitialSession: boolean;
  currentSession: Session | null;
  workspaceRunId: string | null;
  setWorkspaceRunId: (runId: string | null) => void;
  sessions: Session[];
  totalSessionCount: number;
  hasMoreSessions: boolean;
  isLoadingSessions: boolean;
  isLoadingMoreSessions: boolean;
  error: string | null;
  sessionsListError: string | null;
  createNewSession: () => Promise<void>;
  loadSession: (sessionId: string, options?: { canonicalOnly?: boolean }) => Promise<boolean>;
  refreshSessions: () => Promise<boolean>;
  loadMoreSessions: () => Promise<boolean>;
  deleteSession: (sessionId: string) => Promise<boolean | void>;
  deleteSessionWithOutcome: (sessionId: string) => Promise<SessionDeletionOutcome>;
  deleteSessions: (sessionIds: string[]) => Promise<boolean>;
  updateSessionTitle: (sessionId: string, newTitle: string) => Promise<boolean>;
  archiveSession: (sessionId: string, archived: boolean) => Promise<boolean>;
}

/**
 * Always reauthorize conversation bootstrap through the canonical API.
 * A process/module-level cache keyed only by a conversation ID could outlive
 * logout and serve one principal's transcript to another principal.
 * React Strict Mode replay is guarded within SessionProvider itself.
 */
export const fetchConversationBootstrap = (conversationId: string): Promise<ConversationResponse> =>
  apiClient.get<ConversationResponse>(`/api/conversations/${conversationId}`);

const ensureConversationSession = async (sessionId: string): Promise<ConversationResponse> =>
  apiClient.post<ConversationResponse>(`/api/conversations/ensure-session/${sessionId}`);

const fetchConversationByLegacySession = async (sessionId: string): Promise<ConversationResponse> =>
  apiClient.get<ConversationResponse>(`/api/conversations/by-session/${sessionId}`);

// Session Context
const SessionContext = createContext<SessionContextType | undefined>(undefined);
const ACTIVE_SESSION_STORAGE_KEY = 'karen.active_session_id';

// Session Management Hook
export function useSession() {
  const context = useContext(SessionContext);
  if (context === undefined) {
    throw new Error('useSession must be used within a SessionProvider');
  }
  return context;
}

// Session Provider Component
interface SessionProviderProps {
  children: ReactNode;
  initialSessionId?: string;
  /** Fail closed instead of recovering to another conversation on an explicitly scoped acceptance URL. */
  strictInitialSession?: boolean;
  /** Verified authentication identity, required to persist the active conversation pointer. */
  storagePrincipal?: { tenant_id: string; user_id: string };
}

export function SessionProvider({
  children, initialSessionId, strictInitialSession = false, storagePrincipal,
}: SessionProviderProps) {
  // Never use the old unscoped browser key as an authority. A background
  // authentication update can change the principal without unmounting the
  // browser document. Scope only the navigation pointer, not transcript data.
  const scopedActiveSessionKey = useMemo(() => {
    const tenantId = storagePrincipal?.tenant_id?.trim();
    const userId = storagePrincipal?.user_id?.trim();
    return tenantId && userId
      ? ACTIVE_SESSION_STORAGE_KEY + "." + JSON.stringify([tenantId, userId])
      : null;
  }, [storagePrincipal?.tenant_id, storagePrincipal?.user_id]);
  const [currentSession, setCurrentSession] = useState<Session | null>(null);
  const [workspaceRunId, setWorkspaceRunId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [totalSessionCount, setTotalSessionCount] = useState<number>(0);
  const [hasMoreSessions, setHasMoreSessions] = useState<boolean>(false);
  const [isLoadingSessions, setIsLoadingSessions] = useState(true);
  const [isLoadingMoreSessions, setIsLoadingMoreSessions] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionsListError, setSessionsListError] = useState<string | null>(null);
  const currentSessionRef = useRef<Session | null>(currentSession);
  const sessionsRef = useRef<Session[]>(sessions);
  const sessionListRefreshInFlightRef = useRef<Promise<ConversationApiResponse> | null>(null);
  const createNewSessionInFlightRef = useRef<Promise<void> | null>(null);
  const loadMoreInFlightRef = useRef<boolean>(false);
  const loadMoreAbortRef = useRef<AbortController | null>(null);
  const principalKeyRef = useRef<string | null>(scopedActiveSessionKey);
  const listEpochRef = useRef<number>(0);
  // Strict Mode effect replays are instance-local; a fresh provider must bootstrap normally.
  const lastInitializedBootstrapKeyRef = useRef<string | null>(null);
  // Backend-confirmed deletions must not reappear in an eventually consistent history response.
  const confirmedDeletedSessionIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (principalKeyRef.current === scopedActiveSessionKey) {
      return;
    }
    principalKeyRef.current = scopedActiveSessionKey;
    listEpochRef.current += 1;
    loadMoreAbortRef.current?.abort();
    loadMoreAbortRef.current = null;
    sessionListRefreshInFlightRef.current = null;
    createNewSessionInFlightRef.current = null;
    loadMoreInFlightRef.current = false;
    confirmedDeletedSessionIdsRef.current.clear();
    sessionsRef.current = [];
    setSessions([]);
    setTotalSessionCount(0);
    setHasMoreSessions(false);
    setIsLoadingMoreSessions(false);
    setSessionsListError(null);
  }, [scopedActiveSessionKey]);

  const persistActiveSessionId = useCallback((sessionId: string | null) => {
    if (typeof window === 'undefined' || !scopedActiveSessionKey) return;
    try {
      if (sessionId) {
        window.localStorage.setItem(scopedActiveSessionKey, sessionId);
      } else {
        window.localStorage.removeItem(scopedActiveSessionKey);
      }
    } catch {
      // Local storage is only a navigation hint; backend remains authoritative.
    }
  }, [scopedActiveSessionKey]);

  useEffect(() => {
    currentSessionRef.current = currentSession;
  }, [currentSession]);

  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  const getPersistedActiveSessionId = useCallback((): string | null => {
    if (typeof window === 'undefined') return null;
    try {
      // Legacy browser-wide pointers cannot prove an owner. Do not migrate
      // them into any account, even if a previous session happened to work.
      window.localStorage.removeItem(ACTIVE_SESSION_STORAGE_KEY);
      if (!scopedActiveSessionKey) return null;
      const stored = window.localStorage.getItem(scopedActiveSessionKey);
      return stored && stored.trim() ? stored.trim() : null;
    } catch {
      return null;
    }
  }, [scopedActiveSessionKey]);

  const getRateLimitDelayMs = useCallback((err: unknown, fallbackMs: number = 1200): number => {
    if (!(err instanceof ApiError)) return fallbackMs;

    const details = (err.details && typeof err.details === 'object')
      ? (err.details as Record<string, unknown>)
      : undefined;

    const numericRetry =
      Number(details?.retry_after_seconds) ||
      Number(details?.retry_after) ||
      Number(details?.retryAfterSeconds) ||
      Number(details?.retryAfter);

    if (Number.isFinite(numericRetry) && numericRetry > 0) {
      return Math.min(15000, Math.max(250, Math.floor(numericRetry * 1000)));
    }

    const retryMatch = /try again in\s+(\d+)\s+seconds?/i.exec(err.message || '');
    if (retryMatch) {
      return Math.min(15000, Math.max(250, parseInt(retryMatch[1], 10) * 1000));
    }

    return fallbackMs;
  }, []);

  // Generate session title from first user message
  const generateSessionTitle = (messages: ChatMessage[]): string => {
    const firstUserMessage = messages.find(msg => msg.role === 'user');
    if (firstUserMessage && firstUserMessage.content.length > 0) {
      const content = firstUserMessage.content.trim();
      return content.length > 50 ? content.substring(0, 50) + '...' : content;
    }
    return 'New Chat';
  };

  // Create a new durable session. The UI does not present a conversation
  // as created until the server has acknowledged the canonical session id.
  const createNewSession = useCallback(async () => {
    // Pinned acceptance conversations cannot mint or switch to another identity.
    // Enforce at the canonical action boundary, not just by hiding UI controls.
    if (strictInitialSession) {
      throw new Error('Strict conversation cannot create a replacement session');
    }
    if (createNewSessionInFlightRef.current) {
      return createNewSessionInFlightRef.current;
    }

    const operation = (async () => {
      setWorkspaceRunId(null);
      const sessionId = createSessionId();
      setIsLoadingSessions(true);
      if (!strictInitialSession) setError(null);

      try {
        const conversationResponse = await ensureConversationSession(sessionId);
        const conversationId = conversationResponse.id;
        const createdAt = new Date(conversationResponse.created_at || Date.now());
        const updatedAt = new Date(conversationResponse.updated_at || Date.now());
        const rawSource = (conversationResponse.metadata as Record<string, unknown> | undefined)?.title_source;
        const titleSource: Session['titleSource'] =
          rawSource === 'user' || rawSource === 'generated' || rawSource === 'default'
            ? rawSource
            : undefined;
        const newSession: Session = {
          id: conversationId,
          title: conversationResponse.title || 'New Chat',
          createdAt,
          updatedAt,
          messageCount: conversationResponse.messages?.length || 0,
          isActive: true,
          lastMessage:
            conversationResponse.messages?.[conversationResponse.messages.length - 1]?.content,
          runtimeSessionId: conversationResponse.session_id || sessionId,
          titleSource,
          rawUpdatedAt: conversationResponse.updated_at,
          summary: conversationResponse.summary ?? null,
        };

        currentSessionRef.current = newSession;
        setCurrentSession(newSession);
        const existedBefore = sessionsRef.current.some((session) => session.id === conversationId);
        const nextSessions = [
          newSession,
          ...sessionsRef.current
            .filter((session) => session.id !== conversationId)
            .map((session) => ({ ...session, isActive: false })),
        ];
        sessionsRef.current = nextSessions;
        setSessions(nextSessions);
        if (!existedBefore) {
          setTotalSessionCount((count) => Math.max(count + 1, nextSessions.length));
        }
        persistActiveSessionId(conversationId);
      } catch (err) {
        if (err instanceof ApiError && err.status === 429) {
          console.warn('New conversation creation was rate-limited; no local-only session was created.');
        } else {
          console.warn('Failed to create durable conversation:', err);
        }
        setError('Unable to create a new chat. No local-only conversation was created.');
        throw err;
      } finally {
        setIsLoadingSessions(false);
      }
    })();

    createNewSessionInFlightRef.current = operation;
    try {
      await operation;
    } finally {
      if (createNewSessionInFlightRef.current === operation) {
        createNewSessionInFlightRef.current = null;
      }
    }
  }, [persistActiveSessionId, strictInitialSession]);

  // Load a specific session
  const loadSession = useCallback(async (sessionId: string, options?: { canonicalOnly?: boolean }): Promise<boolean> => {
    // Discovery results already carry canonical IDs, not legacy session aliases.
    const canonicalOnly = options?.canonicalOnly === true || strictInitialSession;
    if (strictInitialSession && sessionId !== initialSessionId) {
      throw new Error('Strict conversation cannot load another session');
    }
    if (confirmedDeletedSessionIdsRef.current.has(sessionId)) {
      setError('This conversation was deleted. It cannot be reopened.');
      return false;
    }
    if (currentSessionRef.current?.id !== sessionId) setWorkspaceRunId(null);
    setIsLoadingSessions(true);
    setError(null);

    try {
      const MAX_ATTEMPTS = 3;
      let conversationResponse: ConversationResponse | null = null;
      let usedLegacyLookup = false;
      let lastError: unknown = null;

      for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
        try {
          conversationResponse = await fetchConversationBootstrap(sessionId);
          break;
        } catch (err) {
          if (!canonicalOnly && err instanceof ApiError && err.status === 404) {
            try {
              conversationResponse = await fetchConversationByLegacySession(sessionId);
              usedLegacyLookup = true;
              break;
            } catch (legacyErr) {
              if (!(legacyErr instanceof ApiError && legacyErr.status === 404)) {
                throw legacyErr;
              }
            }
          }

          lastError = err;
          const retryableRateLimit =
            err instanceof ApiError &&
            err.status === 429 &&
            attempt < MAX_ATTEMPTS;

          if (!retryableRateLimit) {
            throw err;
          }

          await new Promise((resolve) =>
            window.setTimeout(resolve, getRateLimitDelayMs(err, 1200)),
          );
        }
      }

      if (!conversationResponse) {
        throw (lastError ?? new Error('Failed to load session'));
      }

      const conversationId = conversationResponse.id;
      // Canonical lookup may return only its requested conversation. The
      // legacy session lookup may resolve a different canonical ID only when
      // the returned session_id proves the requested alias relationship.
      if (conversationId !== sessionId &&
          (canonicalOnly || !usedLegacyLookup || conversationResponse.session_id !== sessionId)) {
        throw new Error('Conversation identity mismatch');
      }
      // A load started before server-confirmed deletion must never resurrect
      // the conversation when its response resolves after deletion.
      if (confirmedDeletedSessionIdsRef.current.has(sessionId) ||
          confirmedDeletedSessionIdsRef.current.has(conversationId)) {
        setError('This conversation was deleted. It cannot be reopened.');
        return false;
      }
      if (strictInitialSession && conversationId !== sessionId) {
        throw new Error('Strict conversation identity mismatch');
      }
      const rawSource = (conversationResponse.metadata as Record<string, unknown> | undefined)?.title_source;
      const titleSource: Session['titleSource'] =
        rawSource === 'user' || rawSource === 'generated' || rawSource === 'default'
          ? rawSource
          : undefined;
      const session: Session = {
        id: conversationId,
        title: conversationResponse.title || generateSessionTitle(conversationResponse.messages?.map(m => ({
          ...m,
          role: m.role as 'user' | 'assistant',
          timestamp: new Date(m.timestamp),
          actions: m.actions?.map(a => a as SuggestedAction)
        })) || []),
        createdAt: new Date(conversationResponse.created_at || Date.now()),
        updatedAt: new Date(conversationResponse.updated_at || Date.now()),
        messageCount: conversationResponse.messages?.length || 0,
        isActive: true,
        lastMessage: conversationResponse.messages?.[conversationResponse.messages.length - 1]?.content,
        runtimeSessionId: conversationResponse.session_id || sessionId,
        titleSource,
        rawUpdatedAt: conversationResponse.updated_at,
        summary: conversationResponse.summary ?? null,
        isArchived: conversationResponse.is_active === false,
      };

      currentSessionRef.current = session;
      setCurrentSession(session);
      persistActiveSessionId(conversationId);

      setSessions(prev => prev.map(s => ({
        ...s,
        isActive: s.id === conversationId
      })));
      return true;
    } catch (err) {
      if (strictInitialSession) {
        // An acceptance URL must never create a different conversation or
        // project an unverified ID into a locally fabricated chat session.
        currentSessionRef.current = null;
        setCurrentSession(null);
        setError('The requested conversation could not be verified. No replacement conversation was created.');
        return false;
      }
      if (err instanceof ApiError && err.status === 429) {
        setError('Session service is temporarily rate limited. Your last verified conversation is unchanged.');
        console.warn('Session load was rate-limited; preserving the requested conversation.');
        return false;
      }

      if (err instanceof ApiError && err.status === 404) {
        console.warn('Requested conversation was not found on server; no replacement was created.');
        setError('Saved conversation was not found. No replacement was created. Choose an existing conversation or start a new one.');
        return false;
      }

      console.warn('Session load failed transiently; retaining the last verified conversation.', err);
      setError('Session service is temporarily unavailable. Your last verified conversation is unchanged.');
      return false;
    } finally {
      setIsLoadingSessions(false);
    }
  }, [
    getRateLimitDelayMs,
    persistActiveSessionId,
    strictInitialSession,
    initialSessionId,
  ]);

  const mapApiConversation = useCallback((
    session: ConversationApiResponse['conversations'][number],
  ): Session => {
    const rawSource = session.metadata?.title_source;
    const titleSource: Session['titleSource'] =
      rawSource === 'user' || rawSource === 'generated' || rawSource === 'default'
        ? rawSource
        : undefined;
    return {
      id: session.id,
      title: session.title || 'Untitled Chat',
      createdAt: new Date(session.created_at),
      updatedAt: new Date(session.updated_at),
      messageCount: session.message_count || 0,
      isActive: currentSessionRef.current?.id === session.id,
      lastMessage: session.messages && session.messages.length > 0
        ? session.messages[session.messages.length - 1].content
        : session.last_message,
      runtimeSessionId: session.session_id || session.id,
      titleSource,
      rawUpdatedAt: session.updated_at,
      summary: session.summary ?? null,
      isArchived: session.is_active === false,
    };
  }, []);

  // Refresh sessions list
  const refreshSessions = useCallback(async (): Promise<boolean> => {
    setIsLoadingSessions(true);
    setError(null);
    setSessionsListError(null);
    loadMoreAbortRef.current?.abort();
    loadMoreAbortRef.current = null;
    loadMoreInFlightRef.current = false;
    setIsLoadingMoreSessions(false);
    const requestEpoch = ++listEpochRef.current;
    const requestPrincipal = principalKeyRef.current;

    try {
      let request = sessionListRefreshInFlightRef.current;

      if (!request) {
        request = (async (): Promise<ConversationApiResponse> => {
          const MAX_ATTEMPTS = 3;
          let lastError: unknown = null;

          for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
            try {
              return await apiClient.get<ConversationApiResponse>('/api/conversations');
            } catch (err) {
              lastError = err;
              const retryableRateLimit =
                err instanceof ApiError &&
                err.status === 429 &&
                attempt < MAX_ATTEMPTS;

              if (!retryableRateLimit) {
                throw err;
              }

              await new Promise((resolve) =>
                window.setTimeout(resolve, getRateLimitDelayMs(err, 1200)),
              );
            }
          }

          throw (lastError ?? new Error('Failed to fetch sessions'));
        })();

        sessionListRefreshInFlightRef.current = request;
      }

      const response = await request;
      if (requestEpoch !== listEpochRef.current || requestPrincipal !== principalKeyRef.current) {
        return false;
      }

      const seen = new Set<string>();
      const sessionsData: Session[] = [];
      for (const raw of response.conversations || []) {
        if (confirmedDeletedSessionIdsRef.current.has(raw.id) || seen.has(raw.id)) {
          continue;
        }
        seen.add(raw.id);
        sessionsData.push(mapApiConversation(raw));
      }

      sessionsRef.current = sessionsData;
      setSessions(sessionsData);
      setHasMoreSessions(Boolean(response.has_more));
      setTotalSessionCount(
        typeof response.total_count === 'number' ? response.total_count : sessionsData.length,
      );
      setSessionsListError(null);

      const active = currentSessionRef.current;
      if (active) {
        const match = sessionsData.find((item) => item.id === active.id);
        if (
          match &&
          (match.title !== active.title ||
            match.titleSource !== active.titleSource ||
            match.messageCount !== active.messageCount ||
            match.rawUpdatedAt !== active.rawUpdatedAt ||
            (match.summary ?? null) !== (active.summary ?? null) ||
            Boolean(match.isArchived) !== Boolean(active.isArchived))
        ) {
          const updatedCurrent: Session = {
            ...active,
            title: match.title,
            titleSource: match.titleSource,
            rawUpdatedAt: match.rawUpdatedAt,
            updatedAt: match.updatedAt,
            messageCount: Math.max(active.messageCount, match.messageCount),
            summary: match.summary ?? active.summary ?? null,
            isArchived: match.isArchived ?? active.isArchived,
          };
          currentSessionRef.current = updatedCurrent;
          setCurrentSession(updatedCurrent);
        }
      }
      return true;
    } catch (err) {
      if (requestEpoch !== listEpochRef.current || requestPrincipal !== principalKeyRef.current) {
        return false;
      }
      if (err instanceof ApiError && err.status === 429) {
        if (!strictInitialSession) setError('Session list is temporarily rate limited. Your current chat remains available.');
        setSessionsListError('Conversation history is temporarily rate limited. Try again.');
        console.warn('Session list refresh was rate-limited; preserving existing session state.');
      } else {
        console.error('Failed to load sessions:', err);
        if (!strictInitialSession) setError('Failed to load sessions list. Some features may be limited.');
        setSessionsListError('Unable to load conversation history. Try again.');
      }
      return false;
    } finally {
      sessionListRefreshInFlightRef.current = null;
      setIsLoadingSessions(false);
    }
  }, [getRateLimitDelayMs, mapApiConversation, strictInitialSession]);

  const loadMoreSessions = useCallback(async (): Promise<boolean> => {
    if (loadMoreInFlightRef.current || !hasMoreSessions) {
      return false;
    }
    const existingList = sessionsRef.current;
    if (existingList.length === 0) {
      return false;
    }
    const last = existingList[existingList.length - 1];
    const cursorUpdatedAt =
      last.rawUpdatedAt ||
      (last.updatedAt instanceof Date && !Number.isNaN(last.updatedAt.getTime())
        ? last.updatedAt.toISOString()
        : '');
    if (!cursorUpdatedAt || !last.id) {
      return false;
    }

    const controller = new AbortController();
    loadMoreAbortRef.current?.abort();
    loadMoreAbortRef.current = controller;
    loadMoreInFlightRef.current = true;
    setIsLoadingMoreSessions(true);
    setSessionsListError(null);
    const requestEpoch = listEpochRef.current;
    const requestPrincipal = principalKeyRef.current;

    try {
      const params = new URLSearchParams({
        limit: '50',
        before_updated_at: cursorUpdatedAt,
        before_conversation_id: last.id,
      });
      const response = await apiClient.get<ConversationApiResponse>(
        `/api/conversations?${params.toString()}`,
      );
      if (
        controller.signal.aborted ||
        requestEpoch !== listEpochRef.current ||
        requestPrincipal !== principalKeyRef.current
      ) {
        return false;
      }

      const existingIds = new Set(sessionsRef.current.map((s) => s.id));
      const appended: Session[] = [];
      for (const raw of response.conversations || []) {
        if (confirmedDeletedSessionIdsRef.current.has(raw.id) || existingIds.has(raw.id)) {
          continue;
        }
        existingIds.add(raw.id);
        appended.push(mapApiConversation(raw));
      }

      const merged = [...sessionsRef.current, ...appended];
      sessionsRef.current = merged;
      setSessions(merged);
      setHasMoreSessions(Boolean(response.has_more));
      if (typeof response.total_count === 'number') {
        setTotalSessionCount(response.total_count);
      }
      setSessionsListError(null);
      return true;
    } catch (err) {
      if (
        controller.signal.aborted ||
        requestEpoch !== listEpochRef.current ||
        requestPrincipal !== principalKeyRef.current
      ) {
        return false;
      }
      console.error('Failed to load more sessions:', err);
      setSessionsListError('Unable to load more conversations. Try again.');
      return false;
    } finally {
      if (loadMoreAbortRef.current === controller) {
        loadMoreAbortRef.current = null;
      }
      loadMoreInFlightRef.current = false;
      setIsLoadingMoreSessions(false);
    }
  }, [hasMoreSessions, mapApiConversation]);

  // Sync isActive state whenever currentSession ID changes
  useEffect(() => {
    setSessions(prev => prev.map(s => ({
      ...s,
      isActive: s.id === currentSession?.id
    })));
    // Do not clear persisted session id when currentSession is temporarily null
    // during provider mount/unmount cycles (menu switches, refresh bootstrapping).
    if (currentSession?.id) {
      persistActiveSessionId(currentSession.id);
    }
  }, [currentSession?.id, persistActiveSessionId]);

  // Keep server-side activity fresh without rotating durable conversations.
  // Conversation lifetime/retention is owned by the backend policy layer, not the UI.
  useEffect(() => {
    const activeRuntimeSessionId = currentSession?.runtimeSessionId;
    if (!activeRuntimeSessionId) {
      return;
    }

    const RENEWAL_INTERVAL = 5 * 60 * 1000; // 5 minutes

    const renewSession = async () => {
      try {
        await apiClient.post(`/api/conversations/update-session-activity/${activeRuntimeSessionId}`);
      } catch (err) {
        // Heartbeat failures are transient during backend startup or brief outages.
        // Keep the current session intact and let the next interval retry naturally.
        console.warn('Session activity update skipped:', err);
      }
    };

    const renewalId = window.setInterval(renewSession, RENEWAL_INTERVAL);

    return () => {
      window.clearInterval(renewalId);
    };
  }, [currentSession?.runtimeSessionId]);

  // One canonical delete implementation; the legacy boolean action remains an adapter.
  const deleteSessionWithOutcome = useCallback(async (sessionId: string): Promise<SessionDeletionOutcome> => {
    if (strictInitialSession) {
      throw new Error('Strict conversation cannot delete sessions');
    }

    try {
      await apiClient.delete(`/api/conversations/${sessionId}`);
    } catch (err) {
      console.error('Failed to delete session:', err);
      setError('Failed to delete session. Please try again.');
      return { deleted: false, replacementCreated: null, historyRefreshed: null };
    }

    // The server has acknowledged deletion. Later errors cannot reverse that fact.
    confirmedDeletedSessionIdsRef.current.add(sessionId);
    removeSessionState(sessionId);
    const filtered = sessionsRef.current.filter(s => s.id !== sessionId);
    sessionsRef.current = filtered;
    setSessions(filtered);
    setTotalSessionCount((count) => Math.max(0, count - 1));
    const wasActive = currentSessionRef.current?.id === sessionId;
    let replacementCreated: boolean | null = null;

    if (wasActive) {
      currentSessionRef.current = null;
      setCurrentSession(null);
      persistActiveSessionId(null);
      try {
        await createNewSession();
        replacementCreated = true;
      } catch {
        replacementCreated = false;
      }
    }

    const historyRefreshed = await refreshSessions();
    if (replacementCreated === false) {
      setError('Conversation deleted, but a new conversation could not be created. Start a new conversation to continue.');
    } else if (!historyRefreshed) {
      setError('Conversation deleted, but conversation history could not be refreshed yet.');
    }

    return { deleted: true, replacementCreated, historyRefreshed };
  }, [createNewSession, persistActiveSessionId, refreshSessions, strictInitialSession]);

  // Compatibility action for existing consumers: true means server-side deletion,
  // not that optional replacement and refresh operations succeeded.
  const deleteSession = useCallback(async (sessionId: string): Promise<boolean> => {
    const result = await deleteSessionWithOutcome(sessionId);
    return result.deleted;
  }, [deleteSessionWithOutcome]);

  // Delete multiple sessions
  const deleteSessions = useCallback(async (sessionIds: string[]) => {
    if (strictInitialSession) {
      throw new Error('Strict conversation cannot delete sessions');
    }
    if (sessionIds.length === 0) return true;
    
    try {
      const deletedIds = new Set<string>();
      const failedIds: string[] = [];
      const retryableStatuses = new Set([429, 502, 503, 504]);

      for (const sessionId of sessionIds) {
        let attempts = 0;

        while (attempts < 2) {
          attempts += 1;
          try {
            await apiClient.delete(`/api/conversations/${sessionId}`);
            deletedIds.add(sessionId);
            break;
          } catch (err) {
            if (err instanceof ApiError && err.status === 404) {
              deletedIds.add(sessionId);
              break;
            }

            const shouldRetry =
              err instanceof ApiError &&
              retryableStatuses.has(err.status) &&
              attempts < 2;

            if (shouldRetry) {
              const delayMs =
                err instanceof ApiError && err.status === 429
                  ? getRateLimitDelayMs(err, 900)
                  : 350;
              await new Promise((resolve) => window.setTimeout(resolve, delayMs));
              continue;
            }

            failedIds.push(sessionId);
            break;
          }
        }
      }

      if (deletedIds.size > 0) {
        deletedIds.forEach((sessionId) => {
          confirmedDeletedSessionIdsRef.current.add(sessionId);
          removeSessionState(sessionId);
        });
        setSessions(prev => prev.filter(s => !deletedIds.has(s.id)));
      }

      let replacementFailed = false;
      if (currentSession && deletedIds.has(currentSession.id)) {
        setCurrentSession(null);
        persistActiveSessionId(null);
        try {
          await createNewSession();
        } catch {
          replacementFailed = true;
        }
      }

      if (deletedIds.size > 0) {
        await refreshSessions();
      }

      if (failedIds.length > 0) {
        setError(`Failed to delete ${failedIds.length} session${failedIds.length === 1 ? '' : 's'}. Please try again.`);
        return false;
      }

      if (replacementFailed) {
        setError('Chats were deleted, but a replacement chat could not be created yet.');
      }
      return true;
    } catch (err) {
      console.error('Failed to delete sessions:', err);
      setError('Failed to delete some sessions. Please try again.');
      return false;
    }
  }, [currentSession, createNewSession, getRateLimitDelayMs, persistActiveSessionId, refreshSessions, strictInitialSession]);

  // Update a session title
  const updateSessionTitle = useCallback(async (sessionId: string, newTitle: string) => {
    if (strictInitialSession) {
      throw new Error('Strict conversation cannot rename sessions');
    }
    try {
      await apiClient.put(`/api/conversations/${sessionId}`, { title: newTitle });
      
      // Update sessions list
      const nextSessions = sessionsRef.current.map(s =>
        s.id === sessionId ? { ...s, title: newTitle, titleSource: 'user' as const } : s,
      );
      sessionsRef.current = nextSessions;
      setSessions(nextSessions);
      
      // If updated session is current, update it too
      if (currentSessionRef.current?.id === sessionId) {
        setCurrentSession(prev => prev ? { ...prev, title: newTitle, titleSource: 'user' } : null);
      }
      return true;
    } catch (err) {
      console.error('Failed to update session title:', err);
      setError('Failed to rename session. Please try again.');
      return false;
    }
  }, [strictInitialSession]);

  // Archive or restore a session
  const archiveSession = useCallback(async (sessionId: string, archived: boolean) => {
    if (strictInitialSession) {
      throw new Error('Strict conversation cannot change archive state');
    }
    try {
      await apiClient.put(`/api/conversations/${sessionId}`, { is_active: !archived });
      const nextSessions = sessionsRef.current.map(s =>
        s.id === sessionId ? { ...s, isArchived: archived } : s,
      );
      sessionsRef.current = nextSessions;
      setSessions(nextSessions);
      if (currentSessionRef.current?.id === sessionId) {
        const updatedCurrent: Session = { ...currentSessionRef.current, isArchived: archived };
        currentSessionRef.current = updatedCurrent;
        setCurrentSession(updatedCurrent);
      }
      return true;
    } catch (err) {
      console.error('Failed to update conversation archive state:', err);
      setError('Failed to update archive state. Please try again.');
      return false;
    }
  }, [strictInitialSession]);

  // Initialize sessions on mount
  useEffect(() => {
    const bootstrapKey = JSON.stringify([strictInitialSession, initialSessionId ?? null, scopedActiveSessionKey]);
    if (lastInitializedBootstrapKeyRef.current === bootstrapKey) {
      return;
    }
    lastInitializedBootstrapKeyRef.current = bootstrapKey;

    const initializeSessions = async () => {
      setIsLoadingSessions(true);
      if (strictInitialSession && !initialSessionId) {
        setCurrentSession(null);
        setError('Strict conversation requires an explicit verified session ID.');
        setIsLoadingSessions(false);
        return;
      }
      try {
        const preferredSessionId = initialSessionId || getPersistedActiveSessionId();
        if (preferredSessionId) {
          const verified = await loadSession(preferredSessionId);
          await refreshSessions();
          if (!verified) {
            // Refreshing the title list must not erase an unverified conversation warning.
            setError(
              strictInitialSession
                ? 'The requested conversation could not be verified. No replacement conversation was created.'
                : 'The previous conversation could not be verified. Choose another conversation or create a new one.',
            );
          }
        } else {
          await refreshSessions();
          const existingFirst = sessionsRef.current[0];
          const reused = existingFirst
            ? await loadSession(existingFirst.id, { canonicalOnly: true })
            : false;
          if (!reused) {
            await createNewSession();
            await refreshSessions();
          }
        }
      } catch (err) {
        console.warn('Session initialization could not establish a durable conversation:', err);
      } finally {
        setIsLoadingSessions(false);
      }
    };
    
    initializeSessions();
    // Only initialize once on mount or when initialSessionId explicitly changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSessionId, getPersistedActiveSessionId, strictInitialSession, scopedActiveSessionKey]);

  return (
    <SessionContext.Provider value={{
      strictInitialSession,
      currentSession,
      workspaceRunId,
      setWorkspaceRunId,
      sessions,
      totalSessionCount,
      hasMoreSessions,
      isLoadingSessions,
      isLoadingMoreSessions,
      error,
      sessionsListError,
      createNewSession,
      loadSession,
      refreshSessions,
      loadMoreSessions,
      deleteSession,
      deleteSessionWithOutcome,
      deleteSessions,
      updateSessionTitle,
      archiveSession,
    }}>
      {children}
    </SessionContext.Provider>
  );
}

